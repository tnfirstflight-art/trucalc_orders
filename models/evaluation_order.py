import math
import re

from odoo import api, fields, models, tools, _
from odoo.exceptions import AccessError, ValidationError
from markupsafe import Markup, escape

from .decline_policy import (
    ORDER_DECLINE_CATEGORY_SELECTION,
    TERMINAL_ORDER_STATUSES,
)
from .vendor_fee import SERVICE_SELECTION
from ..utils.phone import format_phone, normalize_phone, phone_parts


INTERNAL_ORDER_GROUPS = (
    "trucalc_orders.group_trucalc_admin,"
    "trucalc_orders.group_trucalc_operations"
)
REVIEW_ORDER_GROUPS = (
    f"{INTERNAL_ORDER_GROUPS},trucalc_orders.group_trucalc_reviewer"
)


BANK_REQUEST_FIELDS = frozenset({
    "borrower", "property_address", "city", "zip_code", "loan_number",
    "loan_purpose",
    "service_type", "property_type", "due_date", "inspection_contact_name",
    "inspection_contact_phone", "inspection_contact_email", "notes",
    "service_area_id", "service_state_id", "service_county",
})
BANK_ORDER_CREATE_FIELDS = BANK_REQUEST_FIELDS - {
    "service_state_id", "service_county",
}
BANK_PILOT_PROPERTY_TYPE = "single_family"
LOAN_PURPOSE_SELECTION = [
    ("new_loan", "New Loan"),
    ("refinance", "Refinance"),
    ("purchase", "Purchase"),
    ("other", "Other"),
]
CURRENT_FEE_FIELDS = frozenset({
    "current_agreed_fee", "current_fee_change_request_id",
    "fee_workflow_revision", "fee_change_request_ids",
})
FEE_SNAPSHOT_FIELDS = frozenset({
    "agreed_fee", "fee_source", "negotiated_fee_id", "fee_locked_at",
    "fee_currency_id", "original_service_area_id",
})



class EvaluationOrder(models.Model):
    _name = "trucalc.order"
    _description = "TruCalc Order"
    _inherit = ["mail.thread", "mail.activity.mixin"]

    bank_invoice_ids = fields.One2many(
        "trucalc.bank.invoice", "order_id", readonly=True, copy=False,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )

    def _mail_get_operation_for_mail_message_operation(self, message_operation):
        operations = super()._mail_get_operation_for_mail_message_operation(
            message_operation
        )
        if message_operation == "create" and self.env.user._trucalc_has_bank_role():
            operations.update(dict.fromkeys(self, None))
        elif message_operation == "create" and self.env.user.has_group(
            "trucalc_orders.group_trucalc_reviewer"
        ):
            reviewer_readonly = (
                self._filtered_access("read") - self._filtered_access("write")
            )
            operations.update(dict.fromkeys(reviewer_readonly, "read"))
        return operations

    order_number = fields.Char(
        string="Order Number",
        required=True,
        copy=False,
        readonly=True,
        default="New",
    )

    borrower = fields.Char(
        string="Borrower",
        tracking=True,
    )

    property_address = fields.Char(
        string="Property Address",
        tracking=True,
    )

    property_address_summary = fields.Char(
        string="Property Address Summary",
        compute="_compute_property_address_summary",
        readonly=True,
    )

    city = fields.Char(
        string="City",
    )

    state = fields.Char(
        string="State",
    )

    zip_code = fields.Char(
        string="ZIP",
    )

    county = fields.Char(
        string="County",
        tracking=True,
    )

    @api.depends("property_address", "city", "state", "zip_code")
    def _compute_property_address_summary(self):
        for order in self:
            locality = " ".join(filter(None, (order.state, order.zip_code)))
            order.property_address_summary = ", ".join(filter(None, (
                order.property_address, order.city, locality,
            )))

    service_area_id = fields.Many2one(
        "trucalc.service.area",
        string="Service Area",
        copy=False,
        index=True,
        ondelete="restrict",
    )
    original_service_area_id = fields.Many2one(
        "trucalc.service.area",
        string="Original Service Area",
        readonly=True,
        copy=False,
        index=True,
        ondelete="restrict",
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
        help="Service Area that produced the original locked Bank fee.",
    )
    pricing_state_id = fields.Many2one(
        "res.country.state", string="Pricing State", copy=False,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    pricing_county_area_id = fields.Many2one(
        "trucalc.service.area", string="Pricing County", copy=False,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    available_pricing_state_ids = fields.Many2many(
        "res.country.state", compute="_compute_pricing_selector_options",
        compute_sudo=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    available_pricing_county_area_ids = fields.Many2many(
        "trucalc.service.area", compute="_compute_pricing_selector_options",
        compute_sudo=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    available_pricing_service_area_ids = fields.Many2many(
        "trucalc.service.area", compute="_compute_pricing_selector_options",
        compute_sudo=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    available_internal_bank_ids = fields.Many2many(
        "res.company", compute="_compute_available_internal_banks",
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    is_internal_draft = fields.Boolean(
        compute="_compute_is_internal_draft", compute_sudo=True,
    )

    company_id = fields.Many2one(
        "res.company",
        string="Company",
        default=lambda self: self.env.company,
        tracking=True,
    )
    currency_id = fields.Many2one(
        "res.currency", related="company_id.currency_id", readonly=True,
    )
    agreed_fee = fields.Monetary(
        string="Agreed Fee", currency_field="fee_currency_id", readonly=True,
        copy=False, tracking=True,
    )
    fee_source = fields.Selection(
        [("base", "Base"), ("negotiated", "Negotiated")],
        string="Fee Source", readonly=True, copy=False, tracking=True,
        groups=INTERNAL_ORDER_GROUPS,
    )
    negotiated_fee_id = fields.Many2one(
        "trucalc.negotiated.fee", string="Negotiated Fee Source",
        readonly=True, copy=False, ondelete="restrict",
        groups=INTERNAL_ORDER_GROUPS,
    )
    fee_locked_at = fields.Datetime(
        string="Fee Locked At", readonly=True, copy=False,
    )
    fee_currency_id = fields.Many2one(
        "res.currency", string="Fee Currency", readonly=True, copy=False,
        ondelete="restrict",
    )

    current_agreed_fee = fields.Monetary(
        string="Current Fee", currency_field="fee_currency_id", readonly=True, copy=False,
    )
    current_fee_change_request_id = fields.Many2one(
        "trucalc.fee.change.request", readonly=True, copy=False, ondelete="restrict",
        groups=INTERNAL_ORDER_GROUPS,
    )
    fee_workflow_revision = fields.Integer(
        readonly=True, copy=False, default=0, groups=INTERNAL_ORDER_GROUPS,
    )
    fee_change_request_ids = fields.One2many(
        "trucalc.fee.change.request", "order_id", readonly=True, copy=False,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    fee_change_pending = fields.Boolean(
        compute="_compute_fee_change_controls", groups=INTERNAL_ORDER_GROUPS,
    )
    can_request_fee_change = fields.Boolean(
        compute="_compute_fee_change_controls", groups=INTERNAL_ORDER_GROUPS,
    )
    can_correct_property_location = fields.Boolean(
        compute="_compute_location_correction_control",
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    location_correction_request_ids = fields.One2many(
        "trucalc.location.correction.request", "order_id", readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    current_location_correction_request_id = fields.Many2one(
        "trucalc.location.correction.request",
        compute="_compute_location_correction_request_state",
        compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    location_correction_pending = fields.Boolean(
        compute="_compute_location_correction_request_state",
        compute_sudo=True, readonly=True,
    )
    location_correction_blocked = fields.Boolean(
        compute="_compute_location_correction_request_state",
        compute_sudo=True, readonly=True,
    )
    internal_fee_change_outcome = fields.Selection(
        [("approved", "Fee Change Approved"),
         ("declined", "Fee Change Declined")],
        compute="_compute_internal_fee_change_outcome",
        compute_sudo=True, readonly=True,
        groups=(
            "trucalc_orders.group_trucalc_admin,"
            "trucalc_orders.group_trucalc_operations,"
            "trucalc_orders.group_trucalc_reviewer"
        ),
    )

    @api.depends("status", "location_correction_request_ids.state")
    def _compute_location_correction_request_state(self):
        for order in self:
            latest = order.location_correction_request_ids.sorted(
                key=lambda item: item.id, reverse=True,
            )[:1]
            order.current_location_correction_request_id = latest
            order.location_correction_pending = bool(
                latest and latest.state == "pending"
            )
            order.location_correction_blocked = bool(
                order.status != "cancelled"
                and latest
                and latest.state in ("pending", "declined")
            )

    @api.depends(
        "status", "current_fee_change_request_id",
        "current_fee_change_request_id.state", "fee_change_request_ids.state",
        "location_correction_request_ids.state",
    )
    def _compute_internal_fee_change_outcome(self):
        for order in self:
            order.internal_fee_change_outcome = False
            corrections = order.location_correction_request_ids
            if (
                order.location_correction_blocked
                and any(item.state == "declined" for item in corrections)
            ):
                order.internal_fee_change_outcome = "declined"
                continue
            latest_fee = order.fee_change_request_ids.sorted(
                key=lambda item: item.id, reverse=True,
            )[:1]
            current = order.current_fee_change_request_id
            if (
                order.status == "accepted"
                and current
                and current.state == "approved"
                and latest_fee == current
            ):
                order.internal_fee_change_outcome = "approved"

    @api.depends(
        "status", "fee_locked_at", "original_service_area_id", "bidding_round",
        "assigned_vendor_id", "vendor_fee", "vendor_delivery_date",
        "vendor_engaged_at", "invitation_ids", "bid_ids",
        "vendor_authorization_ids", "engagement_ids", "lifecycle_event_ids",
        "fee_change_request_ids.state", "location_correction_request_ids.state",
    )
    @api.depends_context("uid")
    def _compute_location_correction_control(self):
        for order in self:
            order.can_correct_property_location = False
            if not order.id:
                continue
            try:
                order.with_user(self.env.user)._require_location_correction_actor()
                order._validate_location_correction_eligibility()
                order.can_correct_property_location = True
            except (AccessError, ValidationError):
                pass

    @api.depends("status", "fee_locked_at", "fee_workflow_revision")
    @api.depends_context("uid")
    def _compute_fee_change_controls(self):
        Request = self.env["trucalc.fee.change.request"]
        for order in self:
            order.fee_change_pending = bool(Request.sudo().search_count([
                ("order_id", "=", order.id), ("state", "=", "pending"),
            ])) if order.id else False
            order.can_request_fee_change = False
            if order.id and order.fee_locked_at and not order.fee_change_pending:
                try:
                    order._require_fee_request_actor()
                    order._validate_fee_change_eligibility()
                    order.can_request_fee_change = True
                except (AccessError, ValidationError):
                    pass

    @api.private
    def _require_fee_request_actor(self):
        self.ensure_one()
        actor = self.env.user
        self.with_user(actor).check_access("read")
        if (not actor.active or actor.share or actor._trucalc_has_external_role()
                or not (actor.has_group("trucalc_orders.group_trucalc_admin")
                        or actor.has_group("trucalc_orders.group_trucalc_operations"))
                or self.sudo().company_id not in actor.company_ids):
            raise AccessError(_("Fee requests require authorized TruCalc Administrator or Operations access."))
        return actor

    @api.private
    def _validate_fee_change_eligibility(self):
        self.ensure_one()
        if self.status not in (
            "accepted", "bid_requested", "assigned", "engaged", "report_received",
            "reviewer_assigned", "under_review",
        ):
            raise ValidationError(_("Fee changes require an Accepted, active Order before completion."))
        return self._get_current_effective_fee()

    @api.private
    def _get_current_effective_fee(self):
        """4E.2 callers must authorize, lock the Order, then snapshot this contract."""
        self.ensure_one()
        order = self.sudo()
        # Monetary ORM values coerce SQL NULL to zero: inspect presence explicitly.
        order.flush_recordset(["agreed_fee", "current_agreed_fee"])
        self.env.cr.execute(
            "SELECT agreed_fee, current_agreed_fee FROM trucalc_order WHERE id = %s",
            (order.id,),
        )
        amounts = self.env.cr.fetchone()
        if (not amounts or any(value is None for value in amounts)
                or not order.fee_locked_at or not order.company_id
                or not order.fee_currency_id or not order.service_area_id
                or not order.original_service_area_id
                or order.fee_source not in ("base", "negotiated")
                or bool(order.negotiated_fee_id) != (order.fee_source == "negotiated")):
            raise ValidationError(_("This Order has no complete original fee agreement."))
        if any(not math.isfinite(value) or value < 0 for value in amounts):
            raise ValidationError(_("The Order fee state is inconsistent."))
        approved = order.current_fee_change_request_id
        if approved and (approved.state != "approved" or approved.order_id != order
                         or approved.company_id != order.company_id
                         or approved.currency_id != order.fee_currency_id):
            raise ValidationError(_("The current approved fee provenance is inconsistent."))
        latest = self.env["trucalc.fee.change.request"].sudo().search([
            ("order_id", "=", order.id), ("state", "=", "approved"),
        ], order="id desc", limit=1)
        if approved != latest:
            raise ValidationError(_("The current fee does not reference the latest approval."))
        expected = approved.proposed_fee if approved else order.agreed_fee
        if order.current_agreed_fee != expected:
            raise ValidationError(_("The current fee does not match its agreement."))
        pending = self.env["trucalc.fee.change.request"].sudo().search_count([
            ("order_id", "=", order.id), ("state", "=", "pending"),
        ])
        return {
            "order_id": order.id, "company_id": order.company_id.id,
            "amount": order.current_agreed_fee, "currency_id": order.fee_currency_id.id,
            "original_agreed_fee": order.agreed_fee,
            "current_fee_change_request_id": approved.id or False,
            "fee_workflow_revision": order.fee_workflow_revision,
            "has_pending_request": bool(pending), "fee_locked_at": order.fee_locked_at,
            "fee_source": order.fee_source, "service_area_id": order.service_area_id.id,
            "original_service_area_id": order.original_service_area_id.id,
            "negotiated_fee_id": order.negotiated_fee_id.id or False,
        }

    def action_open_fee_change_wizard(self):
        self._require_fee_request_actor()
        self._validate_fee_change_eligibility()
        if self.fee_change_pending:
            raise ValidationError(_("A fee request is already pending."))
        return {
            "type": "ir.actions.act_window", "name": _("Request Fee Change"),
            "res_model": "trucalc.fee.change.request.wizard", "view_mode": "form",
            "target": "new", "context": {"default_order_id": self.id},
        }

    def action_request_fee_change(self, proposed_fee, reason):
        self._require_fee_request_actor()
        return self.env["trucalc.fee.change.request"]._request(self, proposed_fee, reason).id

    @api.private
    def _require_location_correction_actor(self):
        self.ensure_one()
        actor = self.env.user
        self.with_user(actor).check_access("read")
        if (
            not actor.active
            or actor.share
            or actor._trucalc_has_external_role()
            or not (
                actor.has_group("trucalc_orders.group_trucalc_admin")
                or actor.has_group("trucalc_orders.group_trucalc_operations")
            )
            or self.sudo().company_id not in actor.company_ids
        ):
            raise AccessError(_(
                "Property location correction requires authorized TruCalc "
                "Administrator or Operations access."
            ))
        return actor

    @api.model
    @api.private
    def _resolve_service_area(self, state, county, service_type):
        state = state.sudo().exists()
        if len(state) != 1 or state._name != "res.country.state":
            raise ValidationError(_("Select a valid corrected State."))
        county, normalized = self.env["trucalc.service.area"]._normalize_county(
            county
        )
        if service_type not in dict(SERVICE_SELECTION):
            raise ValidationError(_("The existing Service Type is invalid."))
        areas = self.env["trucalc.service.area"].sudo().with_context(
            active_test=False
        ).search([
            ("state_id", "=", state.id),
            ("county_normalized", "=", normalized),
            ("service_type", "=", service_type),
            ("active", "=", True),
        ], limit=2)
        if not areas:
            raise ValidationError(_(
                "No active Service Area matches the corrected State, County, "
                "and existing Service Type."
            ))
        if len(areas) != 1:
            raise ValidationError(_(
                "Service Area resolution is ambiguous for the corrected location."
            ))
        return areas, county

    @api.private
    def _resolve_location_correction_pricing(
        self, corrected_state, corrected_county, lock=False,
    ):
        """Resolve and classify one correction from authoritative server data."""
        self.ensure_one()
        order = self.sudo()
        area, county = order._resolve_service_area(
            corrected_state, corrected_county, order.service_type,
        )
        resolver = (
            order._resolve_and_lock_bank_fee if lock
            else order._resolve_bank_fee
        )
        pricing = resolver(order.company_id, area)
        current = order._get_current_effective_fee()
        currency = order.fee_currency_id
        if pricing["fee_currency_id"] != currency.id:
            raise ValidationError(_(
                "The corrected pricing currency does not match the current agreement."
            ))
        comparison = currency.compare_amounts(
            pricing["agreed_fee"], current["amount"],
        )
        return {
            "area": area,
            "county": county,
            "pricing": pricing,
            "current": current,
            "comparison": comparison,
            "direction": (
                "same" if comparison == 0
                else "higher" if comparison > 0
                else "lower"
            ),
            "difference": currency.round(
                pricing["agreed_fee"] - current["amount"]
            ),
        }

    @api.private
    def _validate_location_correction_eligibility(
        self, allowed_pending_fee_request=False,
    ):
        self.ensure_one()
        order = self.sudo()
        if order.status not in ("new", "accepted") or not order.fee_locked_at:
            raise ValidationError(_(
                "Property location correction is available only on a pricing-locked "
                "New or Accepted Order before Vendor solicitation."
            ))
        if not order.original_service_area_id:
            raise ValidationError(_(
                "The Order has no original Service Area provenance."
            ))
        area = order.service_area_id
        if (
            not area
            or not order.service_type
            or area.service_type != order.service_type
            or order.state != (area.state_id.code or area.state_id.name)
            or order.county != area.county
            # Legacy pricing-locked Orders can predate the selector provenance
            # fields.  Absence is safe because the locked Service Area still
            # supplies State, County, and Service Type; a conflicting selector
            # value is not safe and remains blocked.
            or (
                order.pricing_state_id
                and order.pricing_state_id != area.state_id
            )
            or (
                order.pricing_county_area_id
                and order.pricing_county_area_id.county_normalized
                != area.county_normalized
            )
        ):
            raise ValidationError(_(
                "The current State, County, Service Area, or selector provenance "
                "is inconsistent."
            ))
        if (
            order.bidding_round
            or order.assigned_vendor_id
            or order.vendor_fee
            or order.vendor_delivery_date
            or order.vendor_engaged_at
            or order.invitation_ids
            or order.bid_ids
            or order.vendor_authorization_ids
            or order.engagement_ids
            or self.env["trucalc.vendor.deliverable"].sudo().search_count([
                ("order_id", "=", order.id),
            ])
            or self.env["trucalc.order.lifecycle.event"].sudo().search_count([
                ("order_id", "=", order.id),
                ("event_type", "=", "order_completed"),
            ])
        ):
            raise ValidationError(_(
                "Property location correction is blocked after Vendor solicitation "
                "or downstream fulfillment evidence exists."
            ))
        pending = self.env["trucalc.fee.change.request"].sudo().search([
            ("order_id", "=", order.id), ("state", "=", "pending"),
        ])
        allowed = allowed_pending_fee_request.sudo().exists() \
            if allowed_pending_fee_request else pending.browse()
        if pending and pending != allowed:
            raise ValidationError(_(
                "A pending Fee Change request must be resolved before correcting "
                "the property location."
            ))
        return order._get_current_effective_fee()

    def action_open_location_correction_wizard(self):
        self.ensure_one()
        self._require_location_correction_actor()
        self._validate_location_correction_eligibility()
        return {
            "type": "ir.actions.act_window",
            "name": _("Correct Service Area / Property Location"),
            "res_model": "trucalc.location.correction.wizard",
            "view_mode": "form",
            "view_id": self.env.ref(
                "trucalc_orders.view_trucalc_location_correction_wizard_form"
            ).id,
            "target": "new",
            "context": {"default_order_id": self.id},
        }

    @api.private
    def _apply_same_fee_location_correction(
        self, corrected_state, corrected_county, reason,
        expected_service_area_id,
    ):
        self.ensure_one()
        actor = self._require_location_correction_actor()
        reason = reason.strip() if isinstance(reason, str) else ""
        if not reason or len(reason) > 5000:
            raise ValidationError(_(
                "A correction reason of 1 to 5000 characters is required."
            ))
        with self.env.cr.savepoint():
            order = self.sudo()
            order._lock_for_bid_lifecycle()
            order.invalidate_recordset()
            order.with_user(actor)._require_location_correction_actor()
            current = order._validate_location_correction_eligibility()
            if order.service_area_id.id != expected_service_area_id:
                raise ValidationError(_(
                    "The Order location changed after this correction was opened. "
                    "Close the wizard and try again."
                ))
            resolution = order._resolve_location_correction_pricing(
                corrected_state, corrected_county, lock=True,
            )
            area = resolution["area"]
            county = resolution["county"]
            if area == order.service_area_id:
                raise ValidationError(_(
                    "Corrected State or County must differ from the current location."
                ))
            pricing = resolution["pricing"]
            currency = order.fee_currency_id
            comparison = resolution["comparison"]
            if comparison > 0:
                raise ValidationError(_(
                    "This correction increases the schedule fee and requires the "
                    "later controlled fee-approval workflow. No changes were applied."
                ))
            if comparison < 0:
                raise ValidationError(_(
                    "Lower-fee property location correction is not supported in "
                    "Location Correction A. No changes were applied."
                ))
            old_area = order.service_area_id
            snapshot = {
                "old_state_id": old_area.state_id.id,
                "old_state": order.state,
                "old_county": order.county,
                "old_service_area_id": old_area.id,
                "new_state_id": area.state_id.id,
                "new_state": area.state_id.code or area.state_id.name,
                "new_county": county,
                "new_service_area_id": area.id,
                "service_type": order.service_type,
                "original_service_area_id": order.original_service_area_id.id,
                "current_fee": current["amount"],
                "corrected_schedule_fee": pricing["agreed_fee"],
                "correction_fee_source": pricing["fee_source"],
                "correction_negotiated_fee_id": pricing["negotiated_fee_id"],
                "correction_currency_id": pricing["fee_currency_id"],
                "correction_reason": reason,
            }
            correction_request = False
            if order.location_correction_blocked:
                correction_request = self.env[
                    "trucalc.location.correction.request"
                ]._record_same_fee_resolution(
                    order, actor, area, county, current, pricing, reason,
                )
            order._controlled_location_correction_write({
                "state": snapshot["new_state"],
                "county": area.county,
                "service_area_id": area.id,
                "pricing_state_id": area.state_id.id,
                "pricing_county_area_id": area.id,
            })
            self.env["trucalc.order.lifecycle.event"]._log_location_correction(
                order, actor, snapshot, correction_request=correction_request,
            )
        return True

    @api.private
    def _stage_higher_fee_location_correction(
        self, corrected_state, corrected_county, reason,
        expected_service_area_id,
    ):
        self.ensure_one()
        actor = self._require_location_correction_actor()
        reason = reason.strip() if isinstance(reason, str) else ""
        if not reason or len(reason) > 5000:
            raise ValidationError(_(
                "A correction reason of 1 to 5000 characters is required."
            ))
        with self.env.cr.savepoint():
            order = self.sudo()
            order._lock_for_bid_lifecycle()
            order.invalidate_recordset()
            order.with_user(actor)._require_location_correction_actor()
            current = order._validate_location_correction_eligibility()
            if order.status == "new":
                raise ValidationError(_(
                    "Accept this Order before submitting a higher-fee location correction."
                ))
            if order.status != "accepted":
                raise ValidationError(_(
                    "Higher-fee location correction requires an Accepted Order."
                ))
            if order.service_area_id.id != expected_service_area_id:
                raise ValidationError(_(
                    "The Order location changed after this correction was opened. "
                    "Close the wizard and try again."
                ))
            resolution = order._resolve_location_correction_pricing(
                corrected_state, corrected_county, lock=True,
            )
            area = resolution["area"]
            county = resolution["county"]
            if area == order.service_area_id:
                raise ValidationError(_(
                    "Corrected State or County must differ from the current location."
                ))
            pricing = resolution["pricing"]
            comparison = resolution["comparison"]
            if comparison <= 0:
                message = (
                    "Use the immediate same-fee correction action."
                    if comparison == 0 else
                    "Lower-fee property location correction is not supported."
                )
                raise ValidationError(_(message))
            return self.env[
                "trucalc.location.correction.request"
            ]._stage(order, actor, area, county, current, pricing, reason)

    @api.private
    def _require_location_correction_resolved(self):
        self.ensure_one()
        latest = self.env[
            "trucalc.location.correction.request"
        ].sudo().search([("order_id", "=", self.id)], order="id desc", limit=1)
        if latest and latest.state in ("pending", "declined"):
            raise ValidationError(_(
                "Vendor processing is blocked by an unresolved property location "
                "correction. Submit another correction or cancel the Order."
            ))
        return True

    requestor_company_id = fields.Many2one(
        "res.company",
        string="Requestor Company",
        default=lambda self: self.env.company,
        readonly=True,
    )

    requestor_id = fields.Many2one(
        "res.users",
        string="Requestor",
        default=lambda self: self.env.user,
        readonly=True,
        tracking=True,
    )

    bank_profile_name = fields.Char(
        string="Bank Name", compute="_compute_order_context_profiles",
        compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    bank_profile_state = fields.Char(
        string="Status", compute="_compute_order_context_profiles",
        compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    bank_profile_email = fields.Char(
        string="Email", compute="_compute_order_context_profiles",
        compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    bank_profile_phone = fields.Char(
        string="Phone", compute="_compute_order_context_profiles",
        compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    requestor_profile_name = fields.Char(
        string="Name", compute="_compute_order_context_profiles",
        compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    requestor_profile_bank = fields.Char(
        string="Bank", compute="_compute_order_context_profiles",
        compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    requestor_profile_email = fields.Char(
        string="Email", compute="_compute_order_context_profiles",
        compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    requestor_profile_phone = fields.Char(
        string="Phone", compute="_compute_order_context_profiles",
        compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    vendor_profile_name = fields.Char(
        string="Name", compute="_compute_order_context_profiles",
        compute_sudo=True, readonly=True, groups=REVIEW_ORDER_GROUPS,
    )
    vendor_profile_email = fields.Char(
        string="Email", compute="_compute_order_context_profiles",
        compute_sudo=True, readonly=True, groups=REVIEW_ORDER_GROUPS,
    )
    vendor_profile_phone = fields.Char(
        string="Phone", compute="_compute_order_context_profiles",
        compute_sudo=True, readonly=True, groups=REVIEW_ORDER_GROUPS,
    )

    loan_number = fields.Char(
        string="Loan Number",
        tracking=True,
    )

    loan_purpose = fields.Selection(
        LOAN_PURPOSE_SELECTION,
        string="Loan Purpose",
        tracking=True,
    )

    service_type = fields.Selection(
        SERVICE_SELECTION,
        string="Service Type",
        tracking=True,
    )

    @api.depends("pricing_state_id", "pricing_county_area_id")
    def _compute_pricing_selector_options(self):
        Area = self.env["trucalc.service.area"].sudo()
        active_areas = Area.search([("active", "=", True)])
        states = active_areas.mapped("state_id")
        for order in self:
            state_areas = active_areas.filtered(
                lambda area: area.state_id == order.pricing_state_id
            )
            county_representatives = Area.browse()
            seen = set()
            for area in state_areas.sorted(
                key=lambda item: (item.county_normalized, item.id)
            ):
                if area.county_normalized not in seen:
                    county_representatives |= area
                    seen.add(area.county_normalized)
            service_areas = state_areas.filtered(
                lambda area: order.pricing_county_area_id
                and area.county_normalized
                == order.pricing_county_area_id.county_normalized
            )
            order.available_pricing_state_ids = states
            order.available_pricing_county_area_ids = county_representatives
            order.available_pricing_service_area_ids = service_areas

    @api.depends("requestor_company_id", "status", "requestor_id")
    def _compute_available_internal_banks(self):
        for order in self:
            # This selector exists only for internal draft intake.  Evaluating it
            # on a saved reviewer Order needlessly traversed companies outside
            # the reviewer's company rules and prevented the form from opening.
            if order.id and not order.is_internal_draft:
                order.available_internal_bank_ids = False
                continue
            allowed = self.env.user.company_ids.filtered(
                lambda company: (
                    company.trucalc_is_bank and company.trucalc_bank_active
                )
            )
            requestor_company_id = order.requestor_company_id.id
            order.available_internal_bank_ids = allowed.filtered(
                lambda company: company.id != requestor_company_id
            )

    @api.depends(
        "company_id", "company_id.name", "company_id.trucalc_bank_active",
        "company_id.email", "company_id.phone", "requestor_id",
        "requestor_id.name", "requestor_id.email", "requestor_id.phone",
        "requestor_company_id", "requestor_company_id.name",
        "assigned_vendor_id", "assigned_vendor_id.name",
        "assigned_vendor_id.email", "assigned_vendor_id.phone",
    )
    def _compute_order_context_profiles(self):
        """Expose only the two identities already authoritative on this Order."""
        for order in self:
            bank = order.company_id
            requestor = order.requestor_id
            requestor_bank = order.requestor_company_id or bank
            order.bank_profile_name = bank.name or False
            order.bank_profile_state = (
                _("Active") if bank.trucalc_bank_active else _("Inactive")
            ) if bank else False
            order.bank_profile_email = bank.email or False
            order.bank_profile_phone = format_phone(bank.phone)
            order.requestor_profile_name = requestor.name or False
            order.requestor_profile_bank = requestor_bank.name or False
            order.requestor_profile_email = requestor.email or False
            order.requestor_profile_phone = format_phone(requestor.phone)
            vendor = order.assigned_vendor_id
            order.vendor_profile_name = vendor.name or False
            order.vendor_profile_email = vendor.email or False
            order.vendor_profile_phone = format_phone(vendor.phone)

    def _order_context_profile_action(self, xmlid, title):
        self.ensure_one()
        if not any(self.env.user.has_group(group) for group in (
            "trucalc_orders.group_trucalc_admin",
            "trucalc_orders.group_trucalc_operations",
            "trucalc_orders.group_trucalc_reviewer",
        )):
            raise AccessError(_("You cannot view this Order profile."))
        self.check_access("read")
        view = self.env.ref(xmlid)
        return {
            "type": "ir.actions.act_window",
            "name": title,
            "res_model": self._name,
            "view_mode": "form",
            "views": [(view.id, "form")],
            "view_id": view.id,
            "res_id": self.id,
            "target": "new",
            "context": {"create": False},
        }

    def action_open_bank_profile(self):
        return self._order_context_profile_action(
            "trucalc_orders.view_trucalc_order_bank_profile_form",
            _("Bank Details"),
        )

    def action_open_requestor_profile(self):
        return self._order_context_profile_action(
            "trucalc_orders.view_trucalc_order_requestor_profile_form",
            _("Requestor Details"),
        )

    def action_open_vendor_profile(self):
        self.ensure_one()
        if not self.assigned_vendor_id:
            raise AccessError(_("This Order has no engaged Vendor profile."))
        return self._order_context_profile_action(
            "trucalc_orders.view_trucalc_order_vendor_profile_form",
            _("Vendor Profile"),
        )

    @api.depends("status", "requestor_id")
    def _compute_is_internal_draft(self):
        for order in self:
            order.is_internal_draft = bool(
                order.status == "draft"
                and order.requestor_id
                and not order.requestor_id.sudo().share
            )

    @api.onchange("pricing_state_id")
    def _onchange_pricing_state(self):
        for order in self:
            order.pricing_county_area_id = False
            order.service_area_id = False
            order.service_type = False
            order.state = False
            order.county = False

    @api.onchange("pricing_county_area_id")
    def _onchange_pricing_county(self):
        for order in self:
            order.service_area_id = False
            order.service_type = False
            order.state = (
                order.pricing_state_id.code or order.pricing_state_id.name
                if order.pricing_state_id else False
            )
            order.county = (
                order.pricing_county_area_id.county
                if order.pricing_county_area_id else False
            )

    @api.onchange("service_area_id")
    def _onchange_service_area(self):
        for order in self:
            if order.service_area_id and not order.fee_locked_at:
                area = order.service_area_id
                if order.pricing_state_id != area.state_id:
                    order.pricing_state_id = area.state_id
                if (
                    not order.pricing_county_area_id
                    or order.pricing_county_area_id.county_normalized
                    != area.county_normalized
                ):
                    order.pricing_county_area_id = area
                order.service_type = area.service_type
                order.state = (
                    area.state_id.code
                    or area.state_id.name
                )
                order.county = area.county

    property_type = fields.Selection(
        [
            ("single_family", "Single Family"),
            ("duplex", "Duplex"),
            ("triplex", "Triplex"),
            ("quadplex", "Fourplex"),
            ("condo", "Condominium"),
            ("land", "Land"),
            ("commercial", "Commercial"),
        ],
        string="Property Type",
        tracking=True,
    )

    loan_amount = fields.Float(
        string="Loan Amount",
    )

    inspection_contact_name = fields.Char(
        string="Inspection Contact Person", copy=False, tracking=True,
    )

    inspection_contact_phone = fields.Char(
        string="Inspection Contact Phone", copy=False, tracking=True,
    )

    inspection_contact_phone_display = fields.Char(
        string="Inspection Contact Phone",
        compute="_compute_inspection_contact_phone_display",
        inverse="_inverse_inspection_contact_phone_display",
    )

    inspection_contact_email = fields.Char(
        string="Inspection Contact Email", copy=False, tracking=True,
    )

    assigned_vendor_id = fields.Many2one(
        "trucalc.vendor",
        string="Assigned Vendor",
        tracking=True,
        groups=REVIEW_ORDER_GROUPS,
    )

    vendor_fee = fields.Float(
        string="Vendor Fee",
        tracking=True,
        groups=INTERNAL_ORDER_GROUPS,
    )

    trucalc_fee = fields.Monetary(
        string="TruCalc Fee",
        currency_field="fee_currency_id",
        compute="_compute_trucalc_fee",
        readonly=True,
        help="Current client fee less the current Vendor fee.",
        groups=INTERNAL_ORDER_GROUPS,
    )

    @api.depends("current_agreed_fee", "vendor_fee")
    def _compute_trucalc_fee(self):
        for order in self:
            order.trucalc_fee = (
                (order.current_agreed_fee or 0.0) - (order.vendor_fee or 0.0)
            )

    bidding_round = fields.Integer(
        string="Bidding Round",
        default=0,
        groups=INTERNAL_ORDER_GROUPS,
    )
    bid_response_deadline = fields.Datetime(
        string="Current Bidding Deadline", readonly=True, copy=False,
        groups=INTERNAL_ORDER_GROUPS,
    )
    no_bids_received = fields.Boolean(
        compute="_compute_no_bids_received", groups=INTERNAL_ORDER_GROUPS,
    )

    order_date = fields.Date(
        string="Order Date",
        readonly=True,
        copy=False,
    )

    order_date_display = fields.Char(
        string="Order Date Display",
        compute="_compute_order_date_display",
        readonly=True,
    )

    due_date = fields.Date(
        string="Client Due Date",
        tracking=True,
    )

    vendor_delivery_date = fields.Date(
        string="Vendor Delivery Date",
        readonly=True,
        copy=False,
        tracking=True,
        groups=INTERNAL_ORDER_GROUPS,
    )

    vendor_engaged_at = fields.Datetime(
        string="Vendor Engaged Date",
        readonly=True,
        copy=False,
        tracking=True,
        help="Date and time an authorized TruCalc user confirmed Vendor engagement.",
        groups=INTERNAL_ORDER_GROUPS,
    )

    engagement_ids = fields.One2many(
        "trucalc.vendor.engagement", "order_id", string="Vendor Engagements",
        readonly=True, groups=INTERNAL_ORDER_GROUPS,
    )
    current_engagement_id = fields.Many2one(
        "trucalc.vendor.engagement", compute="_compute_current_engagement",
        compute_sudo=True, readonly=True, search="_search_current_engagement",
        groups=INTERNAL_ORDER_GROUPS,
    )
    engagement_response_state = fields.Selection(
        related="current_engagement_id.response_state", readonly=True,
        string="Engagement Response",
        groups=INTERNAL_ORDER_GROUPS,
    )
    engagement_requested_delivery_date = fields.Date(
        related="current_engagement_id.pending_request_event_id.requested_delivery_date",
        readonly=True, string="Requested Delivery Date",
        groups=INTERNAL_ORDER_GROUPS,
    )
    engagement_request_reason = fields.Text(
        related="current_engagement_id.pending_request_event_id.reason",
        readonly=True, string="Delivery Change Reason / Comments",
        groups=INTERNAL_ORDER_GROUPS,
    )
    engagement_decline_reason = fields.Text(
        related="current_engagement_id.decline_reason", readonly=True,
        string="Engagement Decline Reason",
        groups=INTERNAL_ORDER_GROUPS,
    )
    engagement_action_required = fields.Boolean(
        compute="_compute_engagement_action_required",
        search="_search_engagement_action_required",
        compute_sudo=True,
        readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    engagement_action_required_label = fields.Char(
        compute="_compute_engagement_action_required",
        compute_sudo=True,
        readonly=True,
        string="Operational Attention",
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    engagement_action_required_reason = fields.Selection(
        [
            ("delivery_change_requested", "Delivery Change Requested"),
            ("declined", "Vendor Declined"),
        ],
        compute="_compute_engagement_action_required",
        compute_sudo=True,
        readonly=True,
        string="Reason",
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    current_round_has_solicitation = fields.Boolean(
        compute="_compute_current_round_solicitation_controls",
        compute_sudo=True,
        readonly=True,
        groups=INTERNAL_ORDER_GROUPS,
    )
    can_request_vendor_bids = fields.Boolean(
        compute="_compute_current_round_solicitation_controls",
        compute_sudo=True,
        readonly=True,
        groups=INTERNAL_ORDER_GROUPS,
    )

    status = fields.Selection(
        [
            ("draft", "Draft"),
            ("new", "New"),
            ("accepted", "Accepted"),
            ("bid_requested", "Bid Requested"),
            ("assigned", "Assigned"),
            ("engaged", "Engaged"),
            ("report_received", "Report Received"),
            ("reviewer_assigned", "Reviewer Assigned"),
            ("under_review", "Under Review"),
            ("completed", "Completed"),
            ("cancelled", "Cancelled"),
            ("declined", "Declined"),
        ],
        string="Status",
        default="new",
        tracking=True,
    )

    @api.depends("engagement_ids.active")
    def _compute_current_engagement(self):
        for order in self:
            order.current_engagement_id = order.engagement_ids.filtered("active")[:1]

    def _search_current_engagement(self, operator, value):
        return [
            ("engagement_ids.active", "=", True),
            ("engagement_ids", operator, value),
        ]

    @api.depends("current_engagement_id.response_state")
    def _compute_engagement_action_required(self):
        reasons = {
            "delivery_change_requested": "delivery_change_requested",
            "declined": "declined",
        }
        for order in self:
            reason = reasons.get(order.current_engagement_id.response_state)
            order.engagement_action_required = bool(reason)
            order.engagement_action_required_label = (
                _("Action Required") if reason else False
            )
            order.engagement_action_required_reason = reason

    def _search_engagement_action_required(self, operator, value):
        if operator not in ("=", "!=") or not isinstance(value, bool):
            raise ValidationError(_("Action Required supports only Boolean searches."))
        qualifying = self.env["trucalc.vendor.engagement"].sudo().search([
            ("active", "=", True),
            ("response_state", "in", ("delivery_change_requested", "declined")),
            ("company_id", "in", self.env.companies.ids),
        ]).mapped("order_id").ids
        wants_qualifying = (operator == "=" and value) or (
            operator == "!=" and not value
        )
        return [("id", "in" if wants_qualifying else "not in", qualifying)]

    @api.depends(
        "status", "bidding_round", "invitation_ids.round_number",
        "bid_ids.round_number", "vendor_authorization_ids.round_number",
        "vendor_authorization_ids.source", "location_correction_request_ids.state",
    )
    def _compute_current_round_solicitation_controls(self):
        for order in self:
            invitations, authorizations, bids = order._current_round_solicitation_facts()
            order.current_round_has_solicitation = bool(invitations)
            order.can_request_vendor_bids = bool(
                order.id
                and not order.location_correction_blocked
                and (
                    (order.status == "accepted" and order.bidding_round == 0)
                    or (
                        order.status == "bid_requested"
                        and order.bidding_round > 0
                        and not invitations
                        and not authorizations
                        and not bids
                    )
                )
            )

    notes = fields.Text(
        string="Notes",
    )

    decline_reason = fields.Text(
        string="Reason for Decline",
        readonly=True,
        copy=False,
    )
    decline_category = fields.Selection(
        ORDER_DECLINE_CATEGORY_SELECTION,
        string="Decline Category",
        readonly=True,
        copy=False,
    )
    declined_at = fields.Datetime(
        readonly=True, copy=False, groups=INTERNAL_ORDER_GROUPS,
    )
    declined_by_id = fields.Many2one(
        "res.users", string="Declined By", readonly=True, copy=False,
        ondelete="restrict", groups=INTERNAL_ORDER_GROUPS,
    )
    vendor_notification_note = fields.Text(
        string="Manual Vendor Communication",
        readonly=True,
        copy=False,
        groups=(
            "trucalc_orders.group_trucalc_admin,"
            "trucalc_orders.group_trucalc_operations"
        ),
    )

    reviewer_id = fields.Many2one(
        "trucalc.vendor",
        string="Commercial Reviewer",
        tracking=True,
        domain="[('active', '=', True), ('fee_schedule_ids.service_type', '=', 'review')]",
        groups=REVIEW_ORDER_GROUPS,
    )

    reviewer_user_id = fields.Many2one(
        "res.users",
        string="Reviewer",
        tracking=True,
        domain="[('active', '=', True), ('share', '=', False)]",
        groups=REVIEW_ORDER_GROUPS,
    )
    review_due_date = fields.Date(
        string="Review Due Date",
        copy=False,
        tracking=True,
        groups=REVIEW_ORDER_GROUPS,
    )
    completed_at = fields.Datetime(
        string="Date Completed",
        readonly=True,
        copy=False,
        index=True,
        groups=REVIEW_ORDER_GROUPS,
        help="Authoritative timestamp of the successful Order completion event.",
    )
    reviewer_assigned_at = fields.Datetime(
        string="Date Assigned",
        compute="_compute_reviewer_assigned_at",
        compute_sudo=True,
        readonly=True,
        groups=REVIEW_ORDER_GROUPS,
    )
    review_action = fields.Selection(
        [
            ("accepted", "Accepted"),
            ("accepted_revised", "Accepted as Revised"),
        ],
        string="Review Action",
        compute="_compute_vendor_deliverables",
        compute_sudo=True,
        readonly=True,
        groups=REVIEW_ORDER_GROUPS,
    )
    valuation_approved = fields.Boolean(
        compute="_compute_vendor_deliverables", compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    valuation_approved_at = fields.Datetime(
        compute="_compute_vendor_deliverables", compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )

    review_fee = fields.Float(
        string="Review Fee",
        tracking=True,
        groups=INTERNAL_ORDER_GROUPS,
    )

    fee_override = fields.Boolean(
        string="Fee Override",
        default=False,
        tracking=True,
        groups=INTERNAL_ORDER_GROUPS,
    )

    document_ids = fields.One2many(
        "trucalc.document",
        "order_id",
        string="Documents",
        groups=REVIEW_ORDER_GROUPS,
    )

    lifecycle_event_ids = fields.One2many(
        "trucalc.order.lifecycle.event", "order_id",
        string="Lifecycle Events", readonly=True, copy=False,
        groups=REVIEW_ORDER_GROUPS,
    )

    current_valuation_id = fields.Many2one(
        "trucalc.vendor.deliverable", compute="_compute_vendor_deliverables",
        compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    vendor_invoice_id = fields.Many2one(
        "trucalc.vendor.deliverable", compute="_compute_vendor_deliverables",
        compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    valuation_filename_link = fields.Html(
        compute="_compute_vendor_deliverables", compute_sudo=True, sanitize=False,
        readonly=True, string="Valuation",
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    vendor_invoice_filename_link = fields.Html(
        compute="_compute_vendor_deliverables", compute_sudo=True, sanitize=False,
        readonly=True, string="Vendor Invoice",
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    previous_valuation_count = fields.Integer(
        compute="_compute_vendor_deliverables", compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    valuation_submitted_at = fields.Datetime(
        compute="_compute_vendor_deliverables", compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    valuation_deliverable_status = fields.Selection(
        [("submitted", "Submitted")], compute="_compute_vendor_deliverables",
        compute_sudo=True, readonly=True, string="Valuation Status",
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    valuation_version = fields.Integer(
        compute="_compute_vendor_deliverables", compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    valuation_revision_requested = fields.Boolean(
        compute="_compute_vendor_deliverables", compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    valuation_revision_instructions = fields.Text(
        compute="_compute_vendor_deliverables", compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations,trucalc_orders.group_trucalc_reviewer",
    )
    vendor_invoice_submitted_at = fields.Datetime(
        compute="_compute_vendor_deliverables", compute_sudo=True, readonly=True,
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    vendor_invoice_deliverable_status = fields.Selection(
        [("submitted", "Submitted")], compute="_compute_vendor_deliverables",
        compute_sudo=True, readonly=True, string="Vendor Invoice Status",
        groups="trucalc_orders.group_trucalc_admin,trucalc_orders.group_trucalc_operations",
    )
    bank_invoice_filename_link = fields.Html(
        compute="_compute_bank_invoice_presentation", compute_sudo=True,
        sanitize=False, readonly=True, string="Bank Invoice",
        groups=INTERNAL_ORDER_GROUPS,
    )
    bank_invoice_issued_at = fields.Datetime(
        compute="_compute_bank_invoice_presentation", compute_sudo=True,
        readonly=True, string="Date Issued", groups=INTERNAL_ORDER_GROUPS,
    )
    bank_invoice_status = fields.Selection(
        [("issued", "Issued"), ("paid", "Paid"), ("void", "Void")],
        compute="_compute_bank_invoice_presentation", compute_sudo=True,
        readonly=True, string="Bank Invoice Status", groups=INTERNAL_ORDER_GROUPS,
    )

    @api.depends(
        "bank_invoice_ids", "bank_invoice_ids.invoice_number",
        "bank_invoice_ids.pdf_filename", "bank_invoice_ids.issued_at",
        "bank_invoice_ids.status",
    )
    def _compute_bank_invoice_presentation(self):
        for order in self:
            invoice = order.bank_invoice_ids[:1]
            order.bank_invoice_filename_link = (
                Markup('<a href="/trucalc/bank-invoices/%s/download">%s</a>')
                % (invoice.id, escape(invoice.pdf_filename or invoice.invoice_number))
                if invoice else False
            )
            order.bank_invoice_issued_at = invoice.issued_at if invoice else False
            order.bank_invoice_status = invoice.status if invoice else False

    @api.depends(
        "reviewer_user_id", "lifecycle_event_ids.event_type",
        "lifecycle_event_ids.event_at", "lifecycle_event_ids.reviewer_user_id",
    )
    def _compute_reviewer_assigned_at(self):
        Event = self.env["trucalc.order.lifecycle.event"].sudo()
        assigned_by_order = {}
        if self.ids:
            events = Event.search([
                ("order_id", "in", self.ids),
                ("event_type", "in", ("reviewer_assigned", "reviewer_reassigned")),
            ], order="event_at desc, id desc")
            for event in events:
                assigned_by_order.setdefault(event.order_id.id, event)
        for order in self:
            event = assigned_by_order.get(order.id)
            order.reviewer_assigned_at = (
                event.event_at
                if event and event.reviewer_user_id == order.reviewer_user_id
                else False
            )

    def _compute_vendor_deliverables(self):
        Deliverable = self.env["trucalc.vendor.deliverable"].sudo()
        grouped = {}
        if self.ids:
            for deliverable in Deliverable.search([
                ("order_id", "in", self.ids),
            ], order="version desc, id desc"):
                grouped.setdefault(deliverable.order_id.id, []).append(deliverable)
        for order in self:
            deliverables = grouped.get(order.id, [])
            valuation = next((item for item in deliverables if (
                item.artifact_type == "valuation" and item.is_current
            )), Deliverable.browse())
            invoice = next((item for item in deliverables if (
                item.artifact_type == "vendor_invoice"
            )), Deliverable.browse())
            order.current_valuation_id = valuation
            order.vendor_invoice_id = invoice
            order.valuation_filename_link = valuation.filename_link if valuation else False
            order.vendor_invoice_filename_link = invoice.filename_link if invoice else False
            order.previous_valuation_count = len([
                item for item in deliverables
                if item.artifact_type == "valuation" and not item.is_current
            ])
            order.valuation_submitted_at = valuation.submitted_at if valuation else False
            order.valuation_deliverable_status = valuation.status if valuation else False
            revision_request = self.env[
                "trucalc.order.lifecycle.event"
            ]._open_valuation_revision_request(valuation) if valuation else self.env[
                "trucalc.order.lifecycle.event"
            ].browse()
            order.valuation_version = valuation.version if valuation else 0
            order.valuation_revision_requested = bool(revision_request)
            order.valuation_revision_instructions = (
                revision_request.vendor_revision_instructions
                if revision_request else False
            )
            approval = self.env[
                "trucalc.order.lifecycle.event"
            ]._valuation_approval(valuation) if valuation else self.env[
                "trucalc.order.lifecycle.event"
            ].browse()
            order.valuation_approved = bool(approval)
            order.valuation_approved_at = approval.event_at if approval else False
            order.review_action = (
                "accepted_revised" if approval and valuation.version > 1
                else "accepted" if approval else False
            )
            order.vendor_invoice_submitted_at = invoice.submitted_at if invoice else False
            order.vendor_invoice_deliverable_status = invoice.status if invoice else False

    invitation_ids = fields.One2many(
        "trucalc.bid.invitation",
        "order_id",
        string="Bid Invitations",
        groups=INTERNAL_ORDER_GROUPS,
    )
    declined_invitation_ids = fields.Many2many(
        "trucalc.bid.invitation",
        compute="_compute_declined_invitation_ids",
        string="Declined Bid Responses",
        readonly=True,
        groups=INTERNAL_ORDER_GROUPS,
    )

    @api.depends("invitation_ids.state")
    def _compute_declined_invitation_ids(self):
        for order in self:
            order.declined_invitation_ids = order.invitation_ids.filtered(
                lambda invitation: invitation.state == "declined"
            )

    bid_ids = fields.One2many(
        "trucalc.bid",
        "order_id",
        string="Bids",
        groups=INTERNAL_ORDER_GROUPS,
    )

    vendor_authorization_ids = fields.One2many(
        "trucalc.order.vendor.authorization", "order_id",
        string="Vendor Order Authorizations", readonly=True, copy=False,
        groups=INTERNAL_ORDER_GROUPS,
    )

    @api.depends("order_date")
    def _compute_order_date_display(self):
        for order in self:
            order_date = fields.Date.to_date(order.order_date)
            if not order_date and not order._origin:
                order_date = fields.Date.context_today(order)
            order.order_date_display = (
                order_date.strftime("%m/%d/%Y") if order_date else False
            )

    @api.depends("inspection_contact_phone")
    def _compute_inspection_contact_phone_display(self):
        for order in self:
            order.inspection_contact_phone_display = (
                self._format_inspection_contact_phone(
                    order.inspection_contact_phone
                )
            )

    def _inverse_inspection_contact_phone_display(self):
        for order in self:
            order.inspection_contact_phone = (
                self._normalize_inspection_contact_phone(
                    order.inspection_contact_phone_display
                )
            )

    @api.model
    def _inspection_contact_phone_parts(self, value):
        return phone_parts(value)

    @api.model
    def _format_inspection_contact_phone(self, value):
        return format_phone(value)

    @api.model
    def _normalize_inspection_contact_phone(self, value, required=False):
        try:
            return normalize_phone(value, required=required)
        except ValueError as error:
            if str(error) == "required":
                raise ValidationError(_("Inspection Contact Phone is required.")) from error
            if str(error) == "too_long":
                raise ValidationError(_(
                    "Inspection Contact Phone may not exceed 64 characters."
                )) from error
            raise ValidationError(_("Enter a usable Inspection Contact Phone.")) from error

    @api.model_create_multi
    def create(self, vals_list):
        user = self.env.user
        bank_company = False
        if user._trucalc_has_bank_role():
            bank_company = user._trucalc_bank_identity()
        internal_draft = bool(
            self.env.context.get("trucalc_internal_draft_intake")
            and not user._trucalc_has_external_role()
            and (
                user.has_group("trucalc_orders.group_trucalc_admin")
                or user.has_group("trucalc_orders.group_trucalc_operations")
            )
        )
        authoritative_order_date = fields.Date.context_today(self)
        for vals in vals_list:
            if (FEE_SNAPSHOT_FIELDS | CURRENT_FEE_FIELDS).intersection(vals):
                raise AccessError(_("Order fee snapshots are server-controlled."))
            if "vendor_authorization_ids" in vals:
                raise AccessError(_("Vendor Order authorization is server-maintained."))
            if "order_date" in vals:
                raise AccessError(_("Order Date is system-controlled."))
            if bank_company:
                forbidden = set(vals) - BANK_ORDER_CREATE_FIELDS - {
                    "company_id", "requestor_company_id", "requestor_id",
                }
                if forbidden or vals.get("loan_amount"):
                    raise AccessError(_("The Bank request contains unauthorized Order fields."))
                service_area = self.env["trucalc.service.area"].sudo().browse(
                    vals.get("service_area_id")
                ).exists()
                if (
                    len(service_area) != 1 or not service_area.active
                    or service_area.service_type != vals.get("service_type")
                ):
                    raise AccessError(_("The selected Service Area is not authorized."))
                vals.update({
                    "state": service_area.state_id.code or service_area.state_id.name,
                    "county": service_area.county,
                    "service_area_id": service_area.id,
                })
            if not internal_draft:
                if not vals.get("borrower"):
                    raise ValidationError(_("Borrower is required."))
                if not vals.get("property_address"):
                    raise ValidationError(_("Property Address is required."))
                if not vals.get("due_date"):
                    raise ValidationError(_("Client Due Date is required."))
            vals["order_date"] = False if internal_draft else authoritative_order_date
            if internal_draft:
                company = self.env["res.company"].browse(
                    vals.get("company_id")
                ).exists()
                if company and (
                    not company.trucalc_is_bank
                    or not company.trucalc_bank_active
                    or company == self.env.ref("base.main_company")
                    or company not in user.company_ids
                ):
                    raise ValidationError(_(
                        "Select an authorized customer Bank other than TruCalc."
                    ))
                vals.update({
                    "company_id": company.id or False,
                    "requestor_company_id": self.env.company.id,
                    "requestor_id": user.id,
                    "status": "draft",
                })
            if (
                vals.get("status", "new") != ("draft" if internal_draft else "new")
                or vals.get("bidding_round", 0) != 0
                or "bid_response_deadline" in vals
                or vals.get("assigned_vendor_id")
                or vals.get("vendor_fee")
                or vals.get("vendor_delivery_date")
                or vals.get("vendor_engaged_at")
            ):
                raise AccessError(_("Bid lifecycle fields cannot be set during order creation."))
            if bank_company:
                trusted = {
                    "company_id": bank_company.id,
                    "requestor_company_id": bank_company.id,
                    "requestor_id": user.id,
                }
                if any(
                    field in vals and vals[field] != value
                    for field, value in trusted.items()
                ):
                    raise AccessError(_("TruCalc bank order ownership is not authorized."))
                vals.update(trusted)
            if "inspection_contact_phone" in vals:
                vals["inspection_contact_phone"] = (
                    self._normalize_inspection_contact_phone(
                        vals["inspection_contact_phone"]
                    )
                )
            if vals.get("order_number", "New") == "New":
                sequence = self.env["ir.sequence"]
                if bank_company:
                    sequence = self.env.ref(
                        "trucalc_orders.seq_trucalc_order"
                    ).sudo()
                vals["order_number"] = (
                    sequence.next_by_id()
                    if bank_company
                    else sequence.next_by_code("trucalc.order")
                )
                vals["order_number"] = vals["order_number"] or "New"

        if not bank_company:
            orders = super().create(vals_list)
        else:
            trusted_context = dict(self.env.context)
            trusted_context["allowed_company_ids"] = []
            for field in ("company_id", "requestor_company_id", "requestor_id"):
                trusted_context.pop("default_%s" % field, None)
            trusted_model = self.with_context(trusted_context)
            orders = super(EvaluationOrder, trusted_model).create(vals_list)
        for order in orders:
            if internal_draft:
                order.sudo().message_post(body=Markup(_(
                    "<p><strong>Internal Draft Created</strong></p>"
                    "<ul><li>Created By: %(actor)s</li>"
                    "<li>Created At: %(created_at)s</li></ul>"
                )) % {
                    "actor": escape(user.name),
                    "created_at": tools.format_datetime(
                        order.env, order.create_date, tz=user.tz, dt_format="medium"
                    ),
                })
                continue
            order.sudo().message_post(body=Markup(_(
                "<p><strong>Order Created</strong></p>"
                "<ul>"
                "<li>Order Date: %(order_date)s</li>"
                "<li>Created At: %(created_at)s</li>"
                "</ul>"
            )) % {
                "order_date": order.order_date.strftime("%m/%d/%Y"),
                "created_at": tools.format_datetime(
                    order.env, order.create_date, tz=user.tz, dt_format="medium"
                ),
            })
        return orders

    @api.model
    @api.private
    def _resolve_bank_fee(self, bank, service_area):
        bank = bank.sudo().exists()
        service_area = service_area.sudo().exists()
        if len(bank) != 1 or bank._name != "res.company":
            raise ValidationError(_("A valid Bank is required to resolve pricing."))
        if len(service_area) != 1 or not service_area.active:
            raise ValidationError(_(
                "An active Service Area is required to resolve pricing."
            ))
        if bank.currency_id != service_area.currency_id:
            raise ValidationError(_(
                "The Bank and Service Area currencies do not match."
            ))
        schedules = self.env["trucalc.negotiated.fee"].sudo().search([
            ("bank_id", "=", bank.id),
            ("service_area_id", "=", service_area.id),
            ("active", "=", True),
        ], limit=2)
        if len(schedules) > 1:
            raise ValidationError(_("Negotiated pricing is ambiguous."))
        if schedules:
            return {
                "agreed_fee": schedules.negotiated_fee,
                "fee_source": "negotiated",
                "service_area_id": service_area.id,
                "negotiated_fee_id": schedules.id,
                "fee_currency_id": service_area.currency_id.id,
            }
        self.env.cr.execute(
            "SELECT base_fee FROM trucalc_service_area WHERE id = %s",
            (service_area.id,),
        )
        row = self.env.cr.fetchone()
        if not row or row[0] is None:
            raise ValidationError(_(
                "No Bank fee is configured for the selected Service Area."
            ))
        return {
            "agreed_fee": row[0],
            "fee_source": "base",
            "service_area_id": service_area.id,
            "negotiated_fee_id": False,
            "fee_currency_id": service_area.currency_id.id,
        }

    @api.model
    @api.private
    def _lock_pricing_key(self, bank_id, service_area_id):
        """Serialize one logical Bank + Service Area pricing configuration."""
        self.env.cr.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            ("trucalc.pricing:%s:%s" % (bank_id, service_area_id),),
        )

    @api.model
    @api.private
    def _resolve_and_lock_bank_fee(self, bank, service_area):
        """Resolve pricing after narrowly locking its complete configuration key."""
        bank = bank.sudo().exists()
        service_area = service_area.sudo().exists()
        if len(bank) != 1 or len(service_area) != 1:
            return self._resolve_bank_fee(bank, service_area)
        self._lock_pricing_key(bank.id, service_area.id)
        self.env.cr.execute(
            "SELECT id FROM res_company WHERE id = %s FOR SHARE", (bank.id,),
        )
        self.env.cr.execute(
            "SELECT id FROM trucalc_service_area WHERE id = %s FOR SHARE",
            (service_area.id,),
        )
        bank.invalidate_recordset(["currency_id"])
        service_area.invalidate_recordset(["active", "base_fee", "currency_id"])
        pricing = self._resolve_bank_fee(bank, service_area)
        if pricing["negotiated_fee_id"]:
            self.env.cr.execute(
                "SELECT id FROM trucalc_negotiated_fee WHERE id = %s FOR SHARE",
                (pricing["negotiated_fee_id"],),
            )
            self.env["trucalc.negotiated.fee"].browse(
                pricing["negotiated_fee_id"]
            ).invalidate_recordset(["active", "negotiated_fee", "currency_id"])
            pricing = self._resolve_bank_fee(bank, service_area)
        return pricing

    @api.model
    @api.private
    def _require_bank_draft_actor(self, actor):
        actor = actor.sudo().exists()
        if len(actor) != 1 or actor != self.env.user or not actor.active:
            raise AccessError(_("The Bank Draft operation is not authorized."))
        bank = actor._trucalc_bank_identity()
        if not (
            actor.has_group("trucalc_orders.group_bank_admin")
            or actor.has_group("trucalc_orders.group_bank_requestor")
        ):
            raise AccessError(_("The Bank Draft operation is not authorized."))
        return actor, bank

    @api.model
    @api.private
    def _authorize_bank_draft(self, order, actor):
        actor, bank = self._require_bank_draft_actor(actor)
        order = order.sudo().exists()
        is_admin = actor.has_group("trucalc_orders.group_bank_admin")
        if (
            len(order) != 1
            or order.status != "draft"
            or order.company_id != bank
            or order.requestor_company_id != bank
            or (not is_admin and order.requestor_id != actor)
        ):
            raise AccessError(_("The Bank Draft operation is not authorized."))
        return order, actor, bank

    @api.model
    @api.private
    def _bank_request_property_types(self):
        """Return the prospective property types exposed to Bank requestors."""
        return [
            item for item in self._fields["property_type"].selection
            if item[0] == BANK_PILOT_PROPERTY_TYPE
        ]

    @api.model
    @api.private
    def _prepare_bank_request_values(self, values, actor, final=False):
        if not isinstance(values, dict) or set(values) - BANK_REQUEST_FIELDS:
            raise AccessError(_("The Bank request contains unauthorized Order fields."))

        def clean_text(field_name, label, maximum=255, required=False):
            value = values.get(field_name)
            value = value.strip() if isinstance(value, str) else ""
            if required and not value:
                raise ValidationError(_("%(label)s is required.", label=label))
            if len(value) > maximum:
                raise ValidationError(_(
                    "%(label)s may not exceed %(maximum)s characters.",
                    label=label, maximum=maximum,
                ))
            return value or False

        prepared = {
            "borrower": clean_text("borrower", "Borrower", required=True),
            "property_address": clean_text(
                "property_address", "Property Address", 512, required=True,
            ),
            "city": clean_text("city", "City", required=final),
            "zip_code": clean_text("zip_code", "ZIP", 20, required=final),
            "loan_number": clean_text(
                "loan_number", "Loan Number", required=final,
            ),
            "inspection_contact_name": clean_text(
                "inspection_contact_name", "Inspection Contact Person",
                required=final,
            ),
        }

        loan_purpose = clean_text(
            "loan_purpose", "Loan Purpose", 64, required=final,
        )
        if loan_purpose and loan_purpose not in dict(LOAN_PURPOSE_SELECTION):
            raise ValidationError(_("Select a valid Loan Purpose."))
        prepared["loan_purpose"] = loan_purpose

        property_type = clean_text(
            "property_type", "Property Type", 64, required=final,
        )
        if not property_type and not final:
            property_type = BANK_PILOT_PROPERTY_TYPE
        if property_type and property_type not in dict(
            self._fields["property_type"].selection
        ):
            raise ValidationError(_("Select a valid Property Type."))
        if property_type and property_type != BANK_PILOT_PROPERTY_TYPE:
            raise ValidationError(_(
                "Bank New Requests currently support Single Family only."
            ))
        prepared["property_type"] = property_type

        service_type = clean_text(
            "service_type", "Service Type", 64, required=final,
        )
        if service_type and service_type not in dict(SERVICE_SELECTION):
            raise ValidationError(_("Select a valid Service Type."))

        area_input = values.get("service_area_id")
        state_input = values.get("service_state_id")
        county_input = values.get("service_county")
        has_area_input = bool(area_input or service_type)
        if has_area_input:
            try:
                service_area_id = int(area_input)
                state_id = int(state_input)
            except (TypeError, ValueError):
                raise ValidationError(_(
                    "Complete the State, County, and Service Type selection."
                ))
            service_area = self.env["trucalc.service.area"].sudo().browse(
                service_area_id
            ).exists()
            county_input = county_input.strip() if isinstance(county_input, str) else ""
            if (
                len(service_area) != 1
                or not service_area.active
                or service_area.state_id.id != state_id
                or service_area.county != county_input
                or service_area.service_type != service_type
            ):
                raise ValidationError(_(
                    "The selected State, County, and Service Type are not available."
                ))
            prepared.update({
                "service_type": service_type,
                "service_area_id": service_area.id,
                "state": service_area.state_id.code or service_area.state_id.name,
                "county": service_area.county,
                "pricing_state_id": service_area.state_id.id,
                "pricing_county_area_id": service_area.id,
            })
        else:
            if final:
                raise ValidationError(_("Select an active Service Area."))
            prepared.update({
                "service_type": False, "service_area_id": False,
                "state": False, "county": False,
                "pricing_state_id": False, "pricing_county_area_id": False,
            })

        due_input = values.get("due_date")
        try:
            due_date = fields.Date.to_date(due_input) if due_input else False
        except (TypeError, ValueError):
            due_date = False
        if final and not due_date:
            raise ValidationError(_("Enter a valid Client Due Date."))
        if due_input and not due_date:
            raise ValidationError(_("Enter a valid Client Due Date."))
        if due_date and due_date < fields.Date.context_today(self.with_user(actor)):
            raise ValidationError(_("Client Due Date may not be in the past."))
        prepared["due_date"] = due_date

        prepared["inspection_contact_phone"] = (
            self._normalize_inspection_contact_phone(
                values.get("inspection_contact_phone"), required=final,
            )
        )
        email_input = clean_text(
            "inspection_contact_email", "Inspection Contact Email", 254,
            required=final,
        )
        email = tools.email_normalize(email_input) if email_input else False
        if email_input and not email:
            raise ValidationError(_("Enter a valid Inspection Contact Email."))
        prepared["inspection_contact_email"] = email
        notes = values.get("notes")
        notes = notes.strip() if isinstance(notes, str) else False
        if notes and len(notes) > 5000:
            raise ValidationError(_("Notes / Instructions may not exceed 5000 characters."))
        prepared["notes"] = notes
        return prepared

    @api.model
    @api.private
    def _create_bank_draft(self, values, actor):
        actor, bank = self._require_bank_draft_actor(actor)
        create_values = self._prepare_bank_request_values(values, actor, final=False)
        create_values.update({
            "company_id": bank.id,
            "requestor_company_id": bank.id,
            "requestor_id": actor.id,
            "status": "draft",
            "order_date": False,
            "order_number": self.env.ref(
                "trucalc_orders.seq_trucalc_order"
            ).sudo().next_by_id() or "New",
        })
        trusted_model = self.with_user(actor).sudo().with_context(
            allowed_company_ids=[]
        )
        order = super(EvaluationOrder, trusted_model).create(create_values)
        order.sudo().message_post(body=Markup(_(
            "<p><strong>Bank Draft Created</strong></p><ul>"
            "<li>Order Number: %(order)s</li><li>Bank: %(bank)s</li>"
            "<li>Created By: %(requestor)s</li><li>Created At: %(created)s</li>"
            "</ul>"
        )) % {
            "order": escape(order.order_number),
            "bank": escape(order.company_id.name),
            "requestor": escape(actor.name),
            "created": escape(tools.format_datetime(
                order.env, fields.Datetime.now(), tz=actor.tz, dt_format="medium"
            )),
        })
        return order

    @api.model
    @api.private
    def _update_bank_draft(self, order, values, actor):
        order, actor, _bank = self._authorize_bank_draft(order, actor)
        order._lock_bank_draft()
        order, actor, _bank = self._authorize_bank_draft(order, actor)
        update_values = self._prepare_bank_request_values(values, actor, final=False)
        super(EvaluationOrder, order).write(update_values)
        order.message_post(body=Markup(_(
            "<p><strong>Bank Draft Updated</strong></p><ul>"
            "<li>Updated By: %(actor)s</li><li>Updated At: %(updated)s</li>"
            "</ul>"
        )) % {
            "actor": escape(actor.name),
            "updated": escape(tools.format_datetime(
                order.env, fields.Datetime.now(), tz=actor.tz, dt_format="medium"
            )),
        })
        return order

    @api.model
    @api.private
    def _send_bank_draft(self, order, values, actor):
        order, actor, bank = self._authorize_bank_draft(order, actor)
        order._lock_bank_draft()
        order, actor, bank = self._authorize_bank_draft(order, actor)
        send_values = self._prepare_bank_request_values(values, actor, final=True)
        send_values.update(self._resolve_and_lock_bank_fee(
            bank, self.env["trucalc.service.area"].browse(
                send_values["service_area_id"]
            ),
        ))
        send_values.update({
            "current_agreed_fee": send_values["agreed_fee"],
            "original_service_area_id": send_values["service_area_id"],
            "current_fee_change_request_id": False, "fee_workflow_revision": 0,
            "status": "new",
            "order_date": fields.Date.context_today(order.with_user(actor)),
            "fee_locked_at": fields.Datetime.now(),
        })
        super(EvaluationOrder, order).write(send_values)
        self.env["trucalc.order.lifecycle.event"]._log_event(
            order, "bank_request_sent", "draft", "new", actor,
        )
        order.message_post(body=Markup(_(
            "<p><strong>Bank Request Sent</strong></p><ul>"
            "<li>Order Number: %(order)s</li><li>Bank: %(bank)s</li>"
            "<li>Sent By: %(actor)s</li><li>Sent At: %(sent)s</li>"
            "<li>Transition: Draft → New</li></ul>"
        )) % {
            "order": escape(order.order_number),
            "bank": escape(order.company_id.name),
            "actor": escape(actor.name),
            "sent": escape(tools.format_datetime(
                order.env, fields.Datetime.now(), tz=actor.tz, dt_format="medium"
            )),
        })
        return order

    @api.private
    def _lock_bank_draft(self):
        self.ensure_one()
        self.flush_recordset(["status", "company_id", "requestor_company_id", "requestor_id"])
        self.env.cr.execute(
            "SELECT id FROM trucalc_order WHERE id = %s FOR UPDATE", (self.id,)
        )
        self.invalidate_recordset()

    def write(self, vals):
        if "completed_at" in vals:
            raise AccessError(_(
                "Date Completed is controlled by the authoritative completion workflow."
            ))
        if (FEE_SNAPSHOT_FIELDS | CURRENT_FEE_FIELDS).intersection(vals):
            raise AccessError(_("Order fee snapshots are server-controlled."))
        if {"reviewer_user_id", "review_due_date"}.intersection(vals):
            raise AccessError(_(
                "Reviewer assignment and Review Due Date require the controlled assignment action."
            ))
        self._check_operational_edit()
        self.invalidate_recordset([
            "status", "company_id", "requestor_company_id", "requestor_id",
            "fee_locked_at", "is_internal_draft",
        ])
        if "company_id" in vals:
            company = self.env["res.company"].browse(vals["company_id"]).exists()
            for order in self:
                if order.company_id == company:
                    continue
                if not order.is_internal_draft or order.fee_locked_at:
                    raise AccessError(_(
                        "The Bank/Client Company is immutable after Order creation."
                    ))
                if company and (
                    not company.trucalc_is_bank
                    or not company.trucalc_bank_active
                    or company == self.env.ref("base.main_company")
                    or company == order.requestor_company_id
                    or company not in self.env.user.company_ids
                ):
                    raise ValidationError(_(
                        "Select an authorized customer Bank other than TruCalc."
                    ))
        if "vendor_authorization_ids" in vals:
            raise AccessError(_("Vendor Order authorization is server-maintained."))
        if {
            "decline_reason", "decline_category", "declined_at",
            "declined_by_id", "vendor_notification_note",
        }.intersection(vals):
            raise AccessError(_(
                "Decline disposition fields require a controlled decline action."
            ))
        if "order_date" in vals:
            raise AccessError(_("Order Date is system-controlled."))
        if "status" in vals:
            raise AccessError(_(
                "Order status may only be changed through an authorized workflow action."
            ))
        if (
            "due_date" in vals and not vals["due_date"]
            and any(not order.is_internal_draft for order in self)
        ):
            raise ValidationError(_("Client Due Date is required."))
        for field_name, label in (
            ("borrower", "Borrower"),
            ("property_address", "Property Address"),
        ):
            if (
                field_name in vals and not vals[field_name]
                and any(not order.is_internal_draft for order in self)
            ):
                raise ValidationError(_("%(label)s is required.", label=label))
        if self.env.user._trucalc_has_bank_role():
            self.env.user._trucalc_bank_identity()
            if {"company_id", "requestor_company_id", "requestor_id"} & vals.keys():
                raise AccessError(_("TruCalc bank order ownership is immutable."))
        protected = {
            "bidding_round", "assigned_vendor_id", "vendor_fee",
            "vendor_delivery_date", "vendor_engaged_at", "bid_response_deadline",
        }
        if protected.intersection(vals):
            raise AccessError(_("Order bid lifecycle fields require an explicit action."))
        if "inspection_contact_phone" in vals:
            vals["inspection_contact_phone"] = (
                self._normalize_inspection_contact_phone(
                    vals["inspection_contact_phone"]
                )
            )
        if (
            {
                "service_area_id", "service_type", "state", "county",
                "pricing_state_id", "pricing_county_area_id",
            }.intersection(vals)
            and any(not order.is_internal_draft for order in self)
        ):
            raise AccessError(_(
                "Order service and area are immutable after submission."
            ))
        result = super().write(vals)
        return result

    @api.private
    def _check_operational_edit(self):
        """Serialize ordinary edits with completion; no context bypass."""
        for order in self.sudo().sorted("id"):
            order._lock_for_bid_lifecycle()
            if order.status in TERMINAL_ORDER_STATUSES:
                raise AccessError(_(
                    "Completed, Cancelled, and Declined Orders are closed to "
                    "operational editing."
                ))

    @api.private
    def _controlled_lifecycle_write(self, vals):
        vals = dict(vals)
        for order in self:
            requested = vals.get("original_service_area_id")
            if order.original_service_area_id and requested not in (
                None, order.original_service_area_id.id,
            ):
                raise AccessError(_(
                    "Original Service Area provenance is immutable."
                ))
            if (
                vals.get("fee_locked_at")
                and not order.fee_locked_at
                and not order.original_service_area_id
                and not requested
            ):
                service_area_id = vals.get(
                    "service_area_id", order.service_area_id.id
                )
                if not service_area_id:
                    raise ValidationError(_(
                        "Pricing lock requires original Service Area provenance."
                    ))
                vals["original_service_area_id"] = service_area_id
        return super(EvaluationOrder, self).write(vals)

    @api.private
    def _controlled_location_correction_write(self, vals):
        allowed = {
            "state", "county", "service_area_id",
            "pricing_state_id", "pricing_county_area_id",
        }
        if not vals or set(vals) != allowed:
            raise AccessError(_("Invalid controlled location correction fields."))
        return super(EvaluationOrder, self).write(vals)

    @api.private
    def _transition_status(
        self, from_status, to_status, event_type, values=None, deliverable=False,
        actor=False,
    ):
        self.ensure_one()
        actor = actor or self.env.user
        order = self.sudo()
        order._lock_for_bid_lifecycle()
        if order.status != from_status:
            raise ValidationError(_(
                "This lifecycle action is no longer valid for the current Order state."
            ))
        transition_values = dict(values or {}, status=to_status)
        super(EvaluationOrder, order).write(transition_values)
        self.env["trucalc.order.lifecycle.event"]._log_event(
            order, event_type, from_status, to_status, actor,
            deliverable=deliverable,
        )
        return True

    @api.model
    @api.private
    def _require_bid_manager(self):
        if not (
            self.env.user.has_group("trucalc_orders.group_trucalc_admin")
            or self.env.user.has_group("trucalc_orders.group_trucalc_operations")
        ):
            raise AccessError(_("Only TruCalc bid managers may perform this operation."))

    @api.model
    @api.private
    def _require_intake_manager(self):
        if not (
            self.env.user.has_group("trucalc_orders.group_trucalc_admin")
            or self.env.user.has_group("trucalc_orders.group_trucalc_operations")
        ):
            raise AccessError(_("Only TruCalc intake managers may perform this operation."))

    @api.private
    def _lock_for_bid_lifecycle(self):
        self.ensure_one()
        self.flush_recordset(
            ["status", "bidding_round", "assigned_vendor_id", "vendor_fee",
             "vendor_delivery_date", "vendor_engaged_at", "bid_response_deadline"]
        )
        self.env.cr.execute(
            "SELECT id FROM trucalc_order WHERE id = %s FOR UPDATE", (self.id,)
        )
        self.invalidate_recordset(
            ["status", "bidding_round", "assigned_vendor_id", "vendor_fee",
             "vendor_delivery_date", "vendor_engaged_at", "bid_response_deadline"]
        )

    @api.private
    def _validate_new_intake_disposition(self):
        self.ensure_one()
        if (
            self.status != "new"
            or self.bidding_round != 0
            or self.invitation_ids
            or self.bid_ids
            or self.assigned_vendor_id
        ):
            raise ValidationError(
                _("Only a New request without bid or assignment history may be disposed.")
            )

    def action_add_document(self):
        self._require_intake_manager()
        self.ensure_one()
        self._check_operational_edit()
        if self.status == "draft" and not self.is_internal_draft:
            raise AccessError(_("TruCalc personnel may not modify a Bank Draft."))
        self.check_access("read")
        return {
            "type": "ir.actions.act_window",
            "name": _("Add Document"),
            "res_model": "trucalc.document",
            "view_mode": "form",
            "view_id": self.env.ref("trucalc_orders.view_trucalc_document_form").id,
            "target": "new",
            "context": {
                "default_order_id": self.id,
                "default_origin": "trucalc",
                "trucalc_document_order_id": self.id,
            },
        }

    def action_accept_request(self):
        self._require_intake_manager()
        self.ensure_one()
        self._lock_for_bid_lifecycle()
        self._validate_new_intake_disposition()
        self._controlled_lifecycle_write({"status": "accepted"})
        self.message_post(body=_("Request accepted."))
        return True

    def action_submit_internal_draft(self):
        self._require_intake_manager()
        self.ensure_one()
        self._lock_for_bid_lifecycle()
        self.invalidate_recordset()
        if not self.is_internal_draft:
            raise ValidationError(_("Only an internal Draft may be submitted."))
        if (
            not self.company_id
            or self.company_id == self.requestor_company_id
            or self.company_id not in self.env.user.company_ids
        ):
            raise ValidationError(_(
                "Select an authorized customer Bank other than TruCalc before submitting."
            ))
        if (
            not self.borrower or not self.property_address or not self.due_date
            or not self.loan_purpose
        ):
            raise ValidationError(_(
                "Borrower, Loan Purpose, Property Address, and Client Due Date "
                "are required before submitting."
            ))
        area = self.service_area_id
        if (
            not self.pricing_state_id
            or not self.pricing_county_area_id
            or not self.service_type
            or not area or not area.active
            or area.state_id != self.pricing_state_id
            or area.county_normalized
            != self.pricing_county_area_id.county_normalized
            or area.service_type != self.service_type
            or self.state != (area.state_id.code or area.state_id.name)
            or self.county != area.county
        ):
            raise ValidationError(_(
                "Select a valid active State, County, and Service Type before submitting."
            ))
        values = self._resolve_and_lock_bank_fee(self.company_id, area)
        values.update({
            "current_agreed_fee": values["agreed_fee"],
            "original_service_area_id": values["service_area_id"],
            "current_fee_change_request_id": False, "fee_workflow_revision": 0,
            "status": "new",
            "order_date": fields.Date.context_today(self),
            "fee_locked_at": fields.Datetime.now(),
        })
        self._controlled_lifecycle_write(values)
        self.env["trucalc.order.lifecycle.event"]._log_event(
            self, "internal_request_submitted", "draft", "new", self.env.user,
        )
        self.message_post(body=_("Internal Draft submitted as a New request."))
        return True

    def action_open_decline_wizard(self):
        self._require_intake_manager()
        self.ensure_one()
        self._validate_new_intake_disposition()
        return {
            "type": "ir.actions.act_window",
            "name": _("Decline Request"),
            "res_model": "trucalc.order.decline.wizard",
            "view_mode": "form",
            "view_id": self.env.ref(
                "trucalc_orders.view_trucalc_order_decline_wizard_form"
            ).id,
            "target": "new",
            "context": {"default_order_id": self.id},
        }

    def action_decline_request(self, reason):
        self._require_intake_manager()
        self.ensure_one()
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError(_("A meaningful reason for decline is required."))
        reason = reason.strip()
        self._lock_for_bid_lifecycle()
        self._validate_new_intake_disposition()
        self._controlled_lifecycle_write({
            "status": "declined",
            "decline_reason": reason,
        })
        self.message_post(body=_("Request declined. Reason: %s") % escape(reason))
        return True

    def action_open_post_acceptance_decline_wizard(self):
        self._require_intake_manager()
        self.ensure_one()
        self._lock_for_bid_lifecycle()
        self.invalidate_recordset()
        if self.status != "engaged":
            raise ValidationError(_(
                "Decline After Acceptance is available only for an Engaged Order."
            ))
        return {
            "type": "ir.actions.act_window",
            "name": _("Decline After Acceptance"),
            "res_model": "trucalc.order.post.acceptance.decline.wizard",
            "view_mode": "form",
            "view_id": self.env.ref(
                "trucalc_orders.view_trucalc_order_post_acceptance_decline_wizard_form"
            ).id,
            "target": "new",
            "context": {
                "default_order_id": self.id,
                "default_category": "inspection_findings",
            },
        }

    def action_decline_after_acceptance(
        self, category, reason, vendor_notification_note,
    ):
        self._require_intake_manager()
        self.ensure_one()
        categories = dict(ORDER_DECLINE_CATEGORY_SELECTION)
        if category not in categories:
            raise ValidationError(_("Select a valid decline category."))
        reason = reason.strip() if isinstance(reason, str) else ""
        vendor_notification_note = (
            vendor_notification_note.strip()
            if isinstance(vendor_notification_note, str) else ""
        )
        if not reason or len(reason) > 5000:
            raise ValidationError(_(
                "A decline reason of 1 to 5000 characters is required."
            ))
        if not vendor_notification_note or len(vendor_notification_note) > 5000:
            raise ValidationError(_(
                "A manual Vendor communication note of 1 to 5000 characters "
                "is required."
            ))
        actor = self.env.user
        with self.env.cr.savepoint():
            order = self.sudo()
            order._lock_for_bid_lifecycle()
            order.invalidate_recordset()
            order.with_user(actor)._require_intake_manager()
            if order.status != "engaged":
                raise ValidationError(_(
                    "Decline After Acceptance is available only for an Engaged Order."
                ))
            if self.env["trucalc.vendor.deliverable"].sudo().search_count([
                ("order_id", "=", order.id),
                ("artifact_type", "in", ("valuation", "vendor_invoice")),
            ]):
                raise ValidationError(_(
                    "This Order cannot be declined after a Valuation or Vendor "
                    "Invoice has been submitted."
                ))
            if self.env["trucalc.bank.invoice"].sudo().search_count([
                ("order_id", "=", order.id),
            ]):
                raise ValidationError(_(
                    "This Order cannot be declined after a Bank Invoice exists."
                ))
            engagement = self.env["trucalc.vendor.engagement"].sudo().search([
                ("order_id", "=", order.id), ("active", "=", True),
            ])
            if len(engagement) != 1:
                raise ValidationError(_(
                    "An Engaged Order requires exactly one active Vendor engagement."
                ))
            self.env.cr.execute(
                "SELECT id FROM trucalc_vendor_engagement WHERE id = %s FOR UPDATE",
                (engagement.id,),
            )
            engagement.invalidate_recordset()
            authorization = engagement.assignment_authorization_id
            authorization.invalidate_recordset()
            if (
                not engagement.active
                or engagement.order_id != order
                or engagement.vendor_id != order.assigned_vendor_id
                or engagement.round_number != order.bidding_round
                or not authorization.active
                or authorization.source != "assignment"
                or authorization.order_id != order
                or authorization.vendor_id != order.assigned_vendor_id
                or authorization.round_number != order.bidding_round
            ):
                raise ValidationError(_(
                    "The active Vendor engagement or authorization is inconsistent."
                ))
            now = fields.Datetime.now()
            engagement.with_user(actor)._close_for_order_decline(reason, when=now)
            self.env[
                "trucalc.order.vendor.authorization"
            ]._deactivate([
                ("order_id", "=", order.id),
            ], "order_declined", when=now)
            order._controlled_lifecycle_write({
                "status": "declined",
                "decline_category": category,
                "decline_reason": reason,
                "declined_at": now,
                "declined_by_id": actor.id,
                "vendor_notification_note": vendor_notification_note,
            })
            self.env[
                "trucalc.order.lifecycle.event"
            ]._log_post_acceptance_decline(
                order, engagement, actor, event_at=now,
            )
            order.message_post(body=Markup(_(
                "<p><strong>Order declined after Vendor acceptance.</strong></p>"
                "<ul><li>Category: %(category)s</li>"
                "<li>Reason: %(reason)s</li>"
                "<li>Vendor: %(vendor)s</li>"
                "<li>Declined By: %(actor)s</li>"
                "<li>Manual Vendor Communication: %(notification)s</li></ul>"
                "<p>No Vendor or Bank payment obligation was created, waived, "
                "or modified by this action.</p>"
            )) % {
                "category": escape(categories[category]),
                "reason": escape(reason),
                "vendor": escape(engagement.vendor_id.display_name),
                "actor": escape(actor.display_name),
                "notification": escape(vendor_notification_note),
            })
        return True

    @api.onchange("assigned_vendor_id", "service_type")
    def _onchange_vendor_fee(self):
        if not self.assigned_vendor_id:
            return

        fee_schedule = self.env["trucalc.vendor.fee"].search(
            [
                ("vendor_id", "=", self.assigned_vendor_id.id),
                ("service_type", "=", self.service_type),
            ],
            limit=1,
        )

        if fee_schedule:
            self.vendor_fee = fee_schedule.fee

    @api.onchange("reviewer_id")
    def _onchange_reviewer_fee(self):
        """
        Auto-populate review fee from reviewer fee schedule.

        Rules:
        1. Use service_type='review'
        2. Do not overwrite if fee_override=True
        3. Set fee to 0 if no review fee exists
        4. Allow manual edits after population
        """

        if self.fee_override:
            return

        if not self.reviewer_id:
            self.review_fee = 0.0
            return

        fee_schedule = self.env["trucalc.vendor.fee"].search(
            [
                ("vendor_id", "=", self.reviewer_id.id),
                ("service_type", "=", "review"),
            ],
            limit=1,
        )

        if fee_schedule:
            self.review_fee = fee_schedule.fee
        else:
            self.review_fee = 0.0

    @api.private
    def action_bid_requested(self):
        self._require_bid_manager()
        self.ensure_one()
        self._lock_for_bid_lifecycle()
        self._require_location_correction_resolved()
        if (
            self.status != "accepted"
            or self.bidding_round != 0
            or self.invitation_ids
            or self.bid_ids
            or self.assigned_vendor_id
        ):
            raise ValidationError(_("Only an Accepted order without bid history may start bidding."))
        self._controlled_lifecycle_write({"status": "bid_requested", "bidding_round": 1})
        self.env["trucalc.bid.audit"]._log_event(
            "bidding_started", self,
            old_values={"status": "accepted", "bidding_round": 0},
            new_values={"status": "bid_requested", "bidding_round": 1},
        )
        return True

    @api.private
    def _eligible_solicitation_vendors(self):
        self.ensure_one()
        if self.service_type not in dict(SERVICE_SELECTION):
            return self.env["trucalc.vendor"].browse()
        fees = self.env["trucalc.vendor.fee"].search([
            ("service_type", "=", self.service_type),
            ("vendor_id.active", "=", True),
        ])
        return fees.mapped("vendor_id")

    @api.private
    def _validate_solicitation_vendors(self, vendors):
        self.ensure_one()
        vendors = vendors.exists()
        if not vendors:
            raise ValidationError(_("At least one eligible vendor is required."))
        if self.service_type not in dict(SERVICE_SELECTION):
            raise ValidationError(_("The order service type cannot be solicited."))
        fee_vendor_ids = set(self.env["trucalc.vendor.fee"].search([
            ("vendor_id", "in", vendors.ids),
            ("service_type", "=", self.service_type),
        ]).mapped("vendor_id").ids)
        invalid = vendors.filtered(
            lambda vendor: not vendor.active
            or vendor.id not in fee_vendor_ids
        )
        if invalid:
            raise ValidationError(_(
                "Every selected vendor must be active and have a matching standard fee."
            ))
        return vendors

    @api.private
    def _validate_future_deadline(self, deadline):
        parsed = fields.Datetime.to_datetime(deadline)
        if not parsed or parsed <= fields.Datetime.now():
            raise ValidationError(_("The Bid Response Deadline must be in the future."))
        return parsed

    @api.private
    def _format_response_deadline(self, deadline):
        return tools.format_datetime(self.env, deadline, dt_format="short")

    @api.private
    def action_request_vendor_bids(self, vendors, response_deadline, *, expected_round=None):
        self._require_bid_manager()
        self.ensure_one()
        self._lock_for_bid_lifecycle()
        self._require_location_correction_resolved()
        if expected_round is not None and expected_round != self.bidding_round:
            raise ValidationError(_("The bidding round changed. Reopen the wizard."))
        original_solicitation = self.status == "accepted" and self.bidding_round == 0
        reopened_solicitation = self._is_clean_reopened_unsolicited_round()
        if not original_solicitation and not reopened_solicitation:
            raise ValidationError(_(
                "Request Bids requires an Accepted original Order or a clean, "
                "unsolicited reopened bidding round."
            ))
        if not self.due_date:
            raise ValidationError(_("Set a Client Due Date before requesting Vendor bids."))
        vendors = self._validate_solicitation_vendors(vendors)
        deadline = self._validate_future_deadline(response_deadline)
        if original_solicitation:
            self.action_bid_requested()
        self._controlled_lifecycle_write({"bid_response_deadline": deadline})
        invitations = self.env["trucalc.bid.invitation"].create([
            {
                "order_id": self.id,
                "vendor_id": vendor.id,
                "response_deadline": deadline,
            }
            for vendor in vendors
        ])
        if len(invitations) != len(vendors):
            raise ValidationError(_("The complete vendor solicitation was not created."))
        vendor_names = ", ".join(vendors.mapped("name"))
        self.message_post(body=_(
            "Bid requests sent to %(vendors)s. Response deadline: %(deadline)s."
        ) % {
            "vendors": escape(vendor_names),
            "deadline": self._format_response_deadline(deadline),
        })
        self.env["trucalc.bid.audit"]._log_event(
            "solicitation_created", self,
            new_values={
                "vendor_ids": vendors.ids,
                "round_number": self.bidding_round,
                "response_deadline": fields.Datetime.to_string(deadline),
            },
        )
        return True

    @api.private
    def _current_round_invitations(self):
        self.ensure_one()
        return self.env["trucalc.bid.invitation"].search([
            ("order_id", "=", self.id),
            ("round_number", "=", self.bidding_round),
            ("is_legacy_reconstructed", "=", False),
        ])

    @api.private
    def _current_round_solicitation_facts(self):
        self.ensure_one()
        if self.bidding_round <= 0:
            return (
                self.env["trucalc.bid.invitation"].browse(),
                self.env["trucalc.order.vendor.authorization"].browse(),
                self.env["trucalc.bid"].browse(),
            )
        invitations = self._current_round_invitations()
        authorizations = self.env[
            "trucalc.order.vendor.authorization"
        ].sudo().with_context(active_test=False).search([
            ("order_id", "=", self.id),
            ("round_number", "=", self.bidding_round),
            ("source", "=", "invitation"),
        ])
        bids = self.env["trucalc.bid"].search([
            ("order_id", "=", self.id),
            ("round_number", "=", self.bidding_round),
        ])
        return invitations, authorizations, bids

    @api.private
    def _is_clean_reopened_unsolicited_round(self):
        self.ensure_one()
        invitations, authorizations, bids = self._current_round_solicitation_facts()
        return bool(
            self.status == "bid_requested"
            and self.bidding_round > 0
            and not invitations
            and not authorizations
            and not bids
        )

    @api.private
    def _current_round_deadline(self):
        self.ensure_one()
        if not self.bid_response_deadline:
            raise ValidationError(_("The current bidding round has no single response deadline."))
        return self.bid_response_deadline

    @api.private
    def _can_extend_bid_deadline(self):
        self.ensure_one()
        return bool(
            self.status == "bid_requested"
            and self.bidding_round > 0
            and self.bid_response_deadline
            and self.due_date
            and self.service_type in dict(SERVICE_SELECTION)
            and not self.location_correction_blocked
            and not self.assigned_vendor_id
            and not self.vendor_engaged_at
            and not self.current_engagement_id
            and not any(
                bid.round_number == self.bidding_round and bid.status == "selected"
                for bid in self.bid_ids
            )
        )

    @api.depends(
        "status", "bidding_round", "bid_response_deadline", "assigned_vendor_id",
        "vendor_engaged_at", "due_date", "service_type", "location_correction_blocked",
        "engagement_ids.active", "bid_ids.is_currently_selectable",
    )
    @api.depends_context("uid", "company")
    def _compute_no_bids_received(self):
        now = fields.Datetime.now()
        for order in self:
            order.no_bids_received = bool(
                order.company_id in self.env.user.company_ids
                and order._can_extend_bid_deadline()
                and order.bid_response_deadline < now
                and not any(bid._is_awardable(now) for bid in order.bid_ids if bid.status == "submitted")
            )

    @api.private
    def _require_current_bidding_manager(self):
        self._require_bid_manager()
        self.check_access("write")
        if self.company_id not in self.env.user.company_ids:
            raise AccessError(_("Bidding is not authorized for this company."))
        self._require_location_correction_resolved()

    @api.private
    def action_add_vendor_bid_requests(self, vendors, *, expected_round=None, expected_deadline=None):
        self.ensure_one()
        self._require_current_bidding_manager()
        self._lock_for_bid_lifecycle()
        self.invalidate_recordset()
        self._require_current_bidding_manager()
        if not self.due_date:
            raise ValidationError(_("Set a Client Due Date before adding Vendor bid requests."))
        if self.status != "bid_requested" or self.bidding_round <= 0:
            raise ValidationError(_("Only a Bid Requested order may add vendors."))
        deadline = self._current_round_deadline()
        self._check_bid_wizard_snapshot(expected_round, expected_deadline, deadline)
        self._validate_future_deadline(deadline)
        if not self._can_extend_bid_deadline():
            raise ValidationError(_("Only an unawarded bidding round may add Vendors."))
        vendors = self._validate_solicitation_vendors(vendors)
        already_invited = self._current_round_invitations().mapped("vendor_id")
        if vendors & already_invited:
            raise ValidationError(_("A selected vendor is already invited for this round."))
        invitations = self.env["trucalc.bid.invitation"].create([
            {"order_id": self.id, "vendor_id": vendor.id,
             "response_deadline": deadline}
            for vendor in vendors
        ])
        if len(invitations) != len(vendors):
            raise ValidationError(_("The complete additional solicitation was not created."))
        vendor_names = ", ".join(vendors.mapped("name"))
        self.message_post(body=_(
            "Additional bid requests sent to %(vendors)s. Response deadline: %(deadline)s."
        ) % {
            "vendors": escape(vendor_names),
            "deadline": self._format_response_deadline(deadline),
        })
        self.env["trucalc.bid.audit"]._log_event(
            "vendors_added", self,
            new_values={"vendor_ids": vendors.ids,
                        "response_deadline": fields.Datetime.to_string(deadline)},
        )
        return True

    @api.private
    def _check_bid_wizard_snapshot(self, expected_round, expected_deadline, deadline):
        if expected_round is not None and (
            expected_round != self.bidding_round or expected_deadline != deadline
        ):
            raise ValidationError(_("The bidding round or deadline changed. Reopen the wizard."))

    @api.private
    def action_extend_bid_deadline(self, new_deadline, reactivate=False, *,
                                   expected_round=None, expected_deadline=None):
        self.ensure_one()
        self._require_current_bidding_manager()
        self._lock_for_bid_lifecycle()
        if self.status != "bid_requested" or self.bidding_round <= 0:
            raise ValidationError(_("Only a Bid Requested order may extend its deadline."))
        self.invalidate_recordset()
        self._require_current_bidding_manager()
        old_deadline = self._current_round_deadline()
        self._check_bid_wizard_snapshot(expected_round, expected_deadline, old_deadline)
        if not self._can_extend_bid_deadline():
            raise ValidationError(_("Only an unawarded bidding round may extend its deadline."))
        deadline = self._validate_future_deadline(new_deadline)
        if deadline <= old_deadline:
            raise ValidationError(_("The new deadline must be later than the current deadline."))
        with self.env.cr.savepoint():
            return self._apply_bid_deadline_extension(old_deadline, deadline, reactivate)

    @api.private
    def _apply_bid_deadline_extension(self, old_deadline, deadline, reactivate):
        invitations = self._current_round_invitations().sorted("id")
        for invitation in invitations:
            invitation._lock_for_lifecycle()
        authorizations = invitations._lock_bid_authorizations()
        qualified = self._eligible_solicitation_vendors()
        now = fields.Datetime.now()
        if deadline <= now:
            raise ValidationError(_("The Bid Response Deadline must be in the future."))
        changes = []
        for invitation in invitations:
            invitation._expire_locked(now)
            authorization = invitation._matching_bid_authorization(
                authorizations.filtered(lambda row: row.invitation_id == invitation)
            )
            if (
                authorization and invitation.vendor_id in qualified
                and invitation.service_type == self.service_type
                and (invitation.state != "invited" or invitation.response_deadline == old_deadline)
            ):
                change = invitation._extend_bid_access(authorization, deadline, reactivate, now)
                if change:
                    changes.append(change)
        self._controlled_lifecycle_write({"bid_response_deadline": deadline})
        self.message_post(body=_(
            "Bid response deadline extended from %(old)s to %(new)s."
        ) % {
            "old": self._format_response_deadline(old_deadline),
            "new": self._format_response_deadline(deadline),
        })
        self.env["trucalc.bid.audit"]._log_event(
            "deadline_extended", self,
            old_values={"response_deadline": fields.Datetime.to_string(old_deadline)},
            new_values={
                "response_deadline": fields.Datetime.to_string(deadline),
                "round_number": self.bidding_round,
                "reactivation_requested": reactivate,
                "reactivated_count": sum(change["previous_state"] == "expired" for change in changes),
                "invitation_changes": changes,
            },
        )
        return len(changes)

    def action_open_request_bids_wizard(self):
        self._require_bid_manager()
        self.ensure_one()
        self._require_location_correction_resolved()
        if not self.id or not (
            (self.status == "accepted" and self.bidding_round == 0)
            or self._is_clean_reopened_unsolicited_round()
        ):
            raise ValidationError(_(
                "Request Bids requires an Accepted original Order or a clean, "
                "unsolicited reopened bidding round."
            ))
        return self._solicitation_wizard_action("request")

    def action_open_manage_bid_requests_wizard(self):
        self.ensure_one()
        self._require_current_bidding_manager()
        if self.status != "bid_requested" or not self._current_round_invitations():
            raise ValidationError(_(
                "The current bidding round must be solicited before managing bid requests."
            ))
        return self._solicitation_wizard_action("manage")

    @api.private
    def _solicitation_wizard_action(self, mode):
        return {
            "type": "ir.actions.act_window",
            "name": _("Request Bids") if mode == "request" else _("Manage Bid Requests"),
            "res_model": "trucalc.bid.request.wizard",
            "view_mode": "form",
            "view_id": self.env.ref("trucalc_orders.view_trucalc_bid_request_wizard_form").id,
            "target": "new",
            "context": {"default_order_id": self.id, "default_mode": mode},
        }

    def action_open_extend_bid_deadline_wizard(self):
        self.ensure_one()
        self._require_current_bidding_manager()
        if not self._can_extend_bid_deadline():
            raise ValidationError(_(
                "The current bidding round must be solicited before extending its deadline."
            ))
        return {
            "type": "ir.actions.act_window",
            "name": _("Extend Bid Deadline"),
            "res_model": "trucalc.bid.deadline.wizard",
            "view_mode": "form",
            "view_id": self.env.ref("trucalc_orders.view_trucalc_bid_deadline_wizard_form").id,
            "target": "new",
            "context": {"default_order_id": self.id},
        }

    def action_open_no_bids_received_wizard(self):
        self.ensure_one()
        self._require_current_bidding_manager()
        if not self.no_bids_received:
            raise ValidationError(_("This Order no longer requires a bidding deadline extension."))
        return self.action_open_extend_bid_deadline_wizard()

    def action_assigned(self):
        raise AccessError(_("An order may only be assigned by selecting a submitted bid."))

    def action_report_received(self):
        raise AccessError(_(
            "Report receipt is unavailable until the controlled report-delivery workflow."
        ))

    def action_view_previous_valuations(self):
        self.ensure_one()
        self.check_access("read")
        user = self.env.user
        if not (
            user.has_group("trucalc_orders.group_trucalc_admin")
            or user.has_group("trucalc_orders.group_trucalc_operations")
            or (user.has_group("trucalc_orders.group_trucalc_reviewer")
                and self.status == "completed" and self.reviewer_user_id == user)
        ):
            raise AccessError(_("Valuation history access is not authorized."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Previous Valuation Versions"),
            "res_model": "trucalc.vendor.deliverable",
            "view_mode": "list,form",
            "views": [
                (self.env.ref(
                    "trucalc_orders.view_trucalc_vendor_deliverable_history_list"
                ).id, "list"),
                (self.env.ref(
                    "trucalc_orders.view_trucalc_vendor_deliverable_history_form"
                ).id, "form"),
            ],
            "domain": [
                ("order_id", "=", self.id),
                ("artifact_type", "=", "valuation"),
                ("is_current", "=", False),
            ],
            "target": "new",
            "context": {"create": False, "edit": False, "delete": False},
        }

    def action_reopen_bidding(self):
        self._require_bid_manager()
        self.ensure_one()
        self._lock_for_bid_lifecycle()
        if self.status not in ("assigned", "engaged"):
            raise ValidationError(_("Only an assigned or engaged order may reopen bidding."))
        active_engagement = self.env["trucalc.vendor.engagement"].sudo().search([
            ("order_id", "=", self.id), ("active", "=", True),
        ])
        if self.status == "engaged" and len(active_engagement) != 1:
            raise ValidationError(_(
                "An Engaged order requires exactly one active Vendor engagement."
            ))
        if active_engagement:
            self.env.cr.execute(
                "SELECT id FROM trucalc_vendor_engagement WHERE id = %s FOR UPDATE",
                (active_engagement.id,),
            )
            active_engagement.invalidate_recordset()
        old_status = self.status
        old_round = self.bidding_round
        old_vendor = self.assigned_vendor_id.id
        old_fee = self.vendor_fee
        old_delivery_date = self.vendor_delivery_date
        old_engaged_at = self.vendor_engaged_at
        if active_engagement:
            active_engagement.with_user(self.env.user)._close_for_reopen()
        self._controlled_lifecycle_write({
            "status": "bid_requested",
            "bidding_round": old_round + 1,
            "bid_response_deadline": False,
            "assigned_vendor_id": False,
            "vendor_fee": 0.0,
            "vendor_delivery_date": False,
            "vendor_engaged_at": False,
        })
        self.env["trucalc.order.vendor.authorization"]._deactivate(
            [("order_id", "=", self.id), ("source", "=", "assignment")],
            "reopened",
        )
        self.env["trucalc.bid.audit"]._log_event(
            "bidding_reopened", self,
            old_values={"status": old_status, "bidding_round": old_round,
                        "assigned_vendor_id": old_vendor, "vendor_fee": old_fee,
                        "vendor_delivery_date": fields.Date.to_string(old_delivery_date),
                        "vendor_engaged_at": fields.Datetime.to_string(old_engaged_at)},
            new_values={"status": "bid_requested", "bidding_round": old_round + 1,
                        "assigned_vendor_id": False, "vendor_fee": 0.0,
                        "vendor_delivery_date": False,
                        "vendor_engaged_at": False},
        )
        return True


    def action_open_engagement_decision_wizard(self):
        self._require_bid_manager()
        self.ensure_one()
        engagement = self.current_engagement_id
        if (
            not engagement
            or engagement.response_state != "delivery_change_requested"
        ):
            raise ValidationError(_("There is no pending delivery-change request."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Review Delivery Change"),
            "res_model": "trucalc.vendor.engagement.decision.wizard",
            "view_mode": "form",
            "view_id": self.env.ref(
                "trucalc_orders.view_trucalc_vendor_engagement_decision_wizard_form"
            ).id,
            "target": "new",
            "context": {"default_engagement_id": engagement.id},
        }

    @api.constrains("reviewer_id")
    def _check_reviewer_capability(self):
        for order in self.filtered("reviewer_id"):
            if not order.reviewer_id.active or not self.env[
                "trucalc.vendor.fee"
            ].search_count([
                ("vendor_id", "=", order.reviewer_id.id),
                ("service_type", "=", "review"),
            ]):
                raise ValidationError(_(
                    "The selected Reviewer must be active and have a Review standard fee."
                ))

    @api.constrains("reviewer_user_id")
    def _check_reviewer_user(self):
        for order in self.filtered("reviewer_user_id"):
            order.reviewer_user_id._trucalc_reviewer_identity()

    def action_open_reviewer_assignment_wizard(self):
        self._require_intake_manager()
        self.ensure_one()
        if self.status not in ("report_received", "reviewer_assigned", "under_review"):
            raise ValidationError(_("Reviewer assignment is not available in this state."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Assign Reviewer") if self.status == "report_received" else _("Reassign Reviewer"),
            "res_model": "trucalc.reviewer.assignment.wizard",
            "view_mode": "form",
            "view_id": self.env.ref(
                "trucalc_orders.view_trucalc_reviewer_assignment_wizard_form"
            ).id,
            "target": "new",
            "context": {"default_order_id": self.id},
        }

    @api.model
    def _validated_review_due_date(self, review_due_date):
        try:
            due_date = fields.Date.to_date(review_due_date)
        except (TypeError, ValueError):
            due_date = False
        if not due_date:
            raise ValidationError(_("Review Due Date is required."))
        return due_date

    def action_assign_reviewer(self, reviewer_user=False, review_due_date=False):
        self._require_intake_manager()
        self.ensure_one()
        reviewer_user = (
            reviewer_user.sudo().exists()
            if reviewer_user else self.reviewer_user_id.sudo().exists()
        )
        if len(reviewer_user) != 1:
            raise ValidationError(_("Select an internal Reviewer before assignment."))
        self._lock_for_bid_lifecycle()
        if self.status != "report_received":
            raise ValidationError(_(
                "A Reviewer may be assigned only after controlled report receipt."
            ))
        reviewer_user = reviewer_user._trucalc_lock_reviewer_roster()
        reviewer_user._trucalc_reviewer_identity()
        review_due_date = self._validated_review_due_date(review_due_date)
        return self._transition_status(
            "report_received", "reviewer_assigned", "reviewer_assigned",
            {
                "reviewer_user_id": reviewer_user.id,
                "review_due_date": review_due_date,
                "reviewer_id": False,
                "review_fee": 0.0,
            },
        )

    def action_reassign_reviewer(self, reviewer_user, reason, review_due_date=False):
        self._require_intake_manager()
        self.ensure_one()
        reason = reason.strip() if isinstance(reason, str) else ""
        if not reason:
            raise ValidationError(_("A reassignment reason is required."))
        review_due_date = self._validated_review_due_date(review_due_date)
        reviewer_user = reviewer_user.sudo().exists()
        if len(reviewer_user) != 1:
            raise ValidationError(_("Select an internal Reviewer."))
        self._lock_for_bid_lifecycle()
        order = self.sudo()
        prior = order.reviewer_user_id
        if order.status not in ("reviewer_assigned", "under_review") or not prior:
            raise ValidationError(_("Reviewer reassignment is not available in this state."))
        if reviewer_user == prior:
            raise ValidationError(_("Select a different Reviewer."))
        locked_reviewers = (prior | reviewer_user)._trucalc_lock_reviewer_roster()
        reviewer_user = locked_reviewers.filtered(
            lambda user: user.id == reviewer_user.id
        )
        reviewer_user._trucalc_reviewer_identity()
        if order.status == "under_review" and self.env[
            "trucalc.order.lifecycle.event"
        ]._valuation_approval(order.current_valuation_id):
            raise ValidationError(_("An approved Valuation prevents Reviewer reassignment."))
        from_status = order.status
        to_status = "reviewer_assigned"
        order._controlled_lifecycle_write({
            "reviewer_user_id": reviewer_user.id,
            "review_due_date": review_due_date,
            "status": to_status,
        })
        self.env["trucalc.order.lifecycle.event"]._log_reviewer_reassignment(
            order, prior, reviewer_user, reason, from_status, to_status, self.env.user,
        )
        return True

    def action_start_review(self):
        self.ensure_one()
        actor = self._require_reviewer_actor()
        self._lock_for_bid_lifecycle()
        order = self.sudo()
        self._require_reviewer_actor()
        if order.reviewer_user_id != actor:
            raise AccessError(_("Only the assigned Reviewer may accept this review."))
        return order._transition_status(
            "reviewer_assigned", "under_review", "review_accepted", actor=actor,
        )

    @api.model
    @api.private
    def _require_reviewer_actor(self):
        actor = self.env.user
        try:
            actor._trucalc_reviewer_identity()
        except ValidationError:
            raise AccessError(_(
                "Only an active TruCalc Reviewer may perform this action."
            ))
        return actor

    @api.private
    def _require_assigned_reviewer(self):
        self.ensure_one()
        actor = self._require_reviewer_actor()
        if self.reviewer_user_id != actor:
            raise AccessError(_("Only the assigned Reviewer may perform this review action."))
        return actor

    def action_open_valuation_revision_wizard(self):
        self.ensure_one()
        self._require_assigned_reviewer()
        if self.status != "under_review" or not self.current_valuation_id:
            raise ValidationError(_("The current Valuation is not eligible for revision."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Request Valuation Revision"),
            "res_model": "trucalc.valuation.revision.wizard",
            "view_mode": "form",
            "view_id": self.env.ref(
                "trucalc_orders.view_trucalc_valuation_revision_wizard_form"
            ).id,
            "target": "new",
            "context": {
                "default_order_id": self.id,
                "default_target_valuation_id": self.current_valuation_id.id,
            },
        }

    def action_request_valuation_revision(self, target, instructions):
        self.ensure_one()
        actor = self._require_assigned_reviewer()
        self._lock_for_bid_lifecycle()
        order = self.sudo()
        self._require_reviewer_actor()
        if order.reviewer_user_id != actor:
            raise AccessError(_("Valuation revision is not authorized."))
        if order.status != "under_review":
            raise ValidationError(_("The current Valuation is not eligible for revision."))
        target = target.sudo().exists()
        if len(target) != 1:
            raise ValidationError(_("The targeted Valuation is no longer available."))
        self.env.cr.execute(
            "SELECT id FROM trucalc_vendor_deliverable WHERE id = %s FOR UPDATE",
            (target.id,),
        )
        target.invalidate_recordset()
        order.invalidate_recordset()
        if target != order.current_valuation_id or self.env[
            "trucalc.order.lifecycle.event"
        ]._valuation_approval(target):
            raise ValidationError(_("The targeted Valuation is no longer eligible for revision."))
        event = self.env["trucalc.order.lifecycle.event"]._request_valuation_revision(
            order, target, instructions, actor,
        )
        order.message_post(body=Markup(_(
            "Valuation revision requested for version %(version)s: %(filename)s"
        )) % {
            "version": target.version,
            "filename": escape(target.filename),
        })
        return event

    def action_approve_valuation(self, target=False):
        self.ensure_one()
        actor = self._require_assigned_reviewer()
        target = (target or self.current_valuation_id).sudo().exists()
        self._lock_for_bid_lifecycle()
        order = self.sudo()
        self._require_reviewer_actor()
        if order.reviewer_user_id != actor:
            raise AccessError(_("Valuation approval is not authorized."))
        if order.status != "under_review":
            raise ValidationError(_("The current Valuation is not eligible for approval."))
        if len(target) != 1:
            raise ValidationError(_("The targeted Valuation is no longer available."))
        self.env.cr.execute(
            "SELECT id FROM trucalc_vendor_deliverable WHERE id = %s FOR UPDATE",
            (target.id,),
        )
        target.invalidate_recordset()
        order.invalidate_recordset()
        Event = self.env["trucalc.order.lifecycle.event"]
        if (
            target.order_id != order or target.artifact_type != "valuation"
            or target.status != "submitted" or not target.is_current
            or target != order.current_valuation_id
        ):
            raise ValidationError(_("Only the exact current Valuation may be approved."))
        if Event._open_valuation_revision_request(target):
            raise ValidationError(_("A Valuation with an open revision request cannot be approved."))
        if Event._valuation_approval(target):
            raise ValidationError(_("This Valuation has already been approved."))
        Event._log_valuation_approval(order, target, actor)
        order.invalidate_recordset([
            "valuation_approved", "valuation_approved_at", "review_action",
        ])
        return True

    @api.private
    def _require_completion_actor(self):
        actor = self.env.user
        if (
            not actor.active or actor.share or actor._trucalc_has_external_role()
            or not (actor.has_group("trucalc_orders.group_trucalc_admin")
                    or actor.has_group("trucalc_orders.group_trucalc_operations"))
            or self.sudo().company_id not in actor.company_ids
        ):
            raise AccessError(_("Order completion is not authorized."))
        self.check_access("read")
        return actor

    @api.private
    def _completion_valuation(self):
        """Called only after the Order lock, with refreshed trusted records."""
        self.ensure_one()
        Event = self.env["trucalc.order.lifecycle.event"].sudo()
        if self.env["trucalc.fee.change.request"].sudo().search_count([
            ("order_id", "=", self.id), ("state", "=", "pending"),
        ]):
            raise ValidationError(_("A pending fee change request prevents completion."))
        if self.status != "under_review" or Event.search_count([
            ("order_id", "=", self.id), ("event_type", "=", "order_completed"),
        ]):
            raise ValidationError(_("Only an uncompleted Order Under Review may be completed."))
        valuation = self.env["trucalc.vendor.deliverable"].sudo().search([
            ("order_id", "=", self.id), ("artifact_type", "=", "valuation"),
            ("is_current", "=", True),
        ])
        if len(valuation) != 1:
            raise ValidationError(_("Completion requires one current Valuation."))
        self.env.cr.execute(
            "SELECT id FROM trucalc_vendor_deliverable WHERE id = %s FOR UPDATE",
            (valuation.id,),
        )
        valuation.invalidate_recordset()
        self.invalidate_recordset()
        if (valuation.status != "submitted" or not valuation.is_current
                or valuation != self.current_valuation_id
                or valuation.company_id != self.company_id):
            raise ValidationError(_("The current submitted Valuation is no longer valid."))
        approval = Event._valuation_approval(valuation)
        if (
            not approval or approval.order_id != self
            or approval.stable_order_id != self.id
            or approval.company_id != self.company_id
            or not self.reviewer_user_id
            or approval.reviewer_user_id != self.reviewer_user_id
            or approval.actor_id != self.reviewer_user_id
            or approval.from_status != "under_review" or approval.to_status != "under_review"
        ):
            raise ValidationError(_("Completion requires the exact current Reviewer approval."))
        if Event._open_valuation_revision_request(valuation):
            raise ValidationError(_("An open Valuation revision prevents completion."))
        assignment = Event.search([
            ("order_id", "=", self.id),
            ("event_type", "in", ("reviewer_assigned", "reviewer_reassigned")),
        ], order="id desc", limit=1)
        acceptance = Event.search([
            ("order_id", "=", self.id), ("event_type", "=", "review_accepted"),
        ], order="id desc", limit=1)
        if (
            not assignment or not acceptance
            or not assignment.id < acceptance.id < approval.id
            or not assignment.event_at <= acceptance.event_at <= approval.event_at
            or assignment.reviewer_user_id != self.reviewer_user_id
            or acceptance.reviewer_user_id != self.reviewer_user_id
            or acceptance.actor_id != self.reviewer_user_id
            or acceptance.company_id != self.company_id
            or assignment.company_id != self.company_id
            or acceptance.stable_order_id != self.id or assignment.stable_order_id != self.id
            or acceptance.from_status != "reviewer_assigned"
            or acceptance.to_status != "under_review"
        ):
            raise ValidationError(_("Completion requires acceptance and approval in the current review cycle."))
        invoice = self.env["trucalc.vendor.deliverable"].sudo().search([
            ("order_id", "=", self.id), ("artifact_type", "=", "vendor_invoice"),
        ])
        engagement = valuation.engagement_id
        authorization = valuation.authorization_id
        if (
            len(invoice) != 1 or invoice.status != "submitted"
            or invoice.version != 0 or invoice.is_current
            or invoice.company_id != self.company_id
            or invoice.vendor_id != self.assigned_vendor_id
            or invoice.vendor_id != valuation.vendor_id
            or invoice.engagement_id != engagement or invoice.authorization_id != authorization
            or invoice.bidding_round != self.bidding_round
            or valuation.bidding_round != self.bidding_round
            or not engagement.active or engagement.response_state != "accepted"
            or engagement.order_id != self or engagement.company_id != self.company_id
            or engagement.vendor_id != self.assigned_vendor_id
            or engagement.round_number != self.bidding_round
            or engagement.assignment_authorization_id != authorization
            or not authorization.active or authorization.source != "assignment"
            or authorization.order_id != self or authorization.company_id != self.company_id
            or authorization.vendor_id != self.assigned_vendor_id
            or authorization.round_number != self.bidding_round
        ):
            raise ValidationError(_("Completion requires a submitted Vendor Invoice from this Order's accepted engagement."))
        return valuation

    def action_complete_order(self):
        self.ensure_one()
        actor = self._require_completion_actor()
        # A savepoint also guarantees rollback when a trusted caller catches an error.
        with self.env.cr.savepoint():
            order = self.sudo()
            order._lock_for_bid_lifecycle()
            order.invalidate_recordset()
            self._require_completion_actor()
            valuation = order._completion_valuation()
            # Invoice, PDF, both audit events and completion share this savepoint.
            issued_at = fields.Datetime.now()
            self.env["trucalc.bank.invoice"]._issue_for_completion(order, issued_at)
            order.with_context(tracking_disable=True)._controlled_lifecycle_write({
                "status": "completed",
                "completed_at": issued_at,
            })
            completion_event = self.env[
                "trucalc.order.lifecycle.event"
            ]._log_order_completion(
                order, valuation, actor, event_at=issued_at,
            )
            self.env[
                "trucalc.notification.delivery"
            ]._capture_completion_intent_nonblocking(
                completion_event, order.requestor_id,
            )
        return True

    def action_complete_review(self):
        raise AccessError(_(
            "Review completion is unavailable until the controlled Reviewer workflow."
        ))

    def action_cancelled(self):
        self.ensure_one()
        actor = self._require_location_correction_actor()
        with self.env.cr.savepoint():
            order = self.sudo()
            order._lock_for_bid_lifecycle()
            order.invalidate_recordset()
            order.with_user(actor)._require_location_correction_actor()
            correction = self.env[
                "trucalc.location.correction.request"
            ].sudo().search([
                ("order_id", "=", order.id),
            ], order="id desc", limit=1)
            if (
                order.status != "accepted"
                or not correction
                or correction.state != "declined"
            ):
                raise AccessError(_(
                    "Cancellation is unavailable until the controlled "
                    "cancellation workflow."
                ))
            correction._lock()
            correction.invalidate_recordset()
            if correction.state != "declined":
                raise ValidationError(_(
                    "The location correction outcome changed. Refresh the Order."
                ))
            order._controlled_lifecycle_write({"status": "cancelled"})
        return True
