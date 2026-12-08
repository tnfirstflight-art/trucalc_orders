from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError
from markupsafe import Markup

from .vendor_fee import SERVICE_SELECTION

MANAGER_GROUPS = (
    "trucalc_orders.group_trucalc_admin",
    "trucalc_orders.group_trucalc_operations",
)
COMMERCIAL_FIELDS = {"option_name", "bid_amount", "turn_time_days", "notes"}


class TruCalcBidInvitation(models.Model):
    _name = "trucalc.bid.invitation"
    _description = "Vendor Bid Invitation"
    _order = "order_id, round_number desc, vendor_id"

    order_id = fields.Many2one(
        "trucalc.order", string="Order", required=True, index=True, ondelete="cascade"
    )
    vendor_id = fields.Many2one(
        "trucalc.vendor", string="Vendor", required=True, index=True, ondelete="restrict"
    )
    service_type = fields.Selection(
        SERVICE_SELECTION, string="Solicited Service", readonly=True, copy=False,
    )
    standard_fee = fields.Float(
        string="Standard Fee at Solicitation", readonly=True, copy=False,
        help="Vendor standard fee snapshotted when this invitation was created.",
    )
    requested_delivery_date = fields.Date(
        string="Requested Delivery Date", readonly=True, copy=False,
        help="Client due date snapshotted when this invitation was created.",
    )
    company_id = fields.Many2one(
        "res.company", string="Company", related="order_id.company_id",
        store=True, readonly=True, index=True,
    )
    round_number = fields.Integer(string="Bidding Round", required=True, default=1)
    state = fields.Selection(
        [("invited", "Invited"), ("declined", "Declined"),
         ("revoked", "Revoked"), ("expired", "Expired"), ("closed", "Closed")],
        string="State", required=True, default="invited",
    )
    response_deadline = fields.Datetime(string="Response Deadline")
    invited_by = fields.Many2one("res.users", string="Invited By", readonly=True)
    invited_at = fields.Datetime(string="Invited At", readonly=True)
    declined_at = fields.Datetime(string="Declined At", readonly=True)
    decline_reason = fields.Text(string="Decline Reason", readonly=True, copy=False)
    revoked_at = fields.Datetime(string="Revoked At", readonly=True)
    is_legacy_reconstructed = fields.Boolean(
        string="Legacy Reconstructed", default=False, readonly=True
    )
    bid_ids = fields.One2many("trucalc.bid", "invitation_id", string="Bid Options")

    _order_vendor_round_unique = models.Constraint(
        "UNIQUE(order_id, vendor_id, round_number)",
        "A vendor may only have one invitation per order and bidding round.",
    )
    _round_number_positive = models.Constraint(
        "CHECK(round_number > 0)", "The bidding round must be greater than zero."
    )

    @api.model
    @api.private
    def _is_manager(self):
        return any(self.env.user.has_group(group) for group in MANAGER_GROUPS)

    @api.model
    @api.private
    def _require_manager(self):
        if not self._is_manager():
            raise AccessError(_("Only TruCalc bid managers may perform this operation."))

    @api.model
    @api.private
    def _vendor_identity(self):
        user = self.env.user
        if not user.has_group("trucalc_orders.group_vendor_portal"):
            raise AccessError(_("Vendor lifecycle access is not authorized."))
        if self._is_manager():
            raise AccessError(_("Mixed internal and vendor personas are not permitted."))
        if not user.trucalc_vendor_id:
            raise AccessError(_("Vendor lifecycle access is not authorized."))
        return user.trucalc_vendor_id

    @api.private
    def _authorized_vendor_invitation(self):
        self.ensure_one()
        vendor = self._vendor_identity()
        invitation = self.sudo().exists()
        if not invitation or invitation.vendor_id.id != vendor.id:
            raise AccessError(_("Vendor lifecycle access is not authorized."))
        return invitation

    @api.private
    def _lock_for_lifecycle(self):
        self.ensure_one()
        self.flush_recordset(["state", "response_deadline", "round_number", "order_id"])
        self.env.cr.execute(
            "SELECT id FROM trucalc_bid_invitation WHERE id = %s FOR UPDATE",
            (self.id,),
        )
        self.invalidate_recordset(["state", "response_deadline", "round_number", "order_id"])

    @api.private
    def _validate_current_active(self):
        self.ensure_one()
        self.order_id._lock_for_bid_lifecycle()
        self._lock_for_lifecycle()
        now = fields.Datetime.now()
        if (
            self.state != "invited"
            or self.order_id.status != "bid_requested"
            or self.round_number != self.order_id.bidding_round
            or not self.vendor_id.active
            or (self.response_deadline and now > self.response_deadline)
            or not self._matching_bid_authorization().active
            or (self.order_id.bid_response_deadline
                and self.response_deadline != self.order_id.bid_response_deadline)
        ):
            raise ValidationError(_("This invitation is not open for a response."))

    @api.model_create_multi
    def create(self, vals_list):
        self._require_manager()
        protected = {
            "company_id", "round_number", "state", "invited_by", "invited_at",
            "declined_at", "revoked_at", "is_legacy_reconstructed", "service_type",
            "standard_fee", "requested_delivery_date", "decline_reason",
        }
        prepared = []
        order_ids = []
        for incoming in vals_list:
            if protected.intersection(incoming):
                raise AccessError(_("Invitation lifecycle fields are server-controlled."))
            if not incoming.get("order_id") or not incoming.get("vendor_id"):
                raise ValidationError(_("An order and vendor are required."))
            order_ids.append(incoming["order_id"])
        orders = self.env["trucalc.order"].browse(sorted(set(order_ids))).exists()
        if len(orders) != len(set(order_ids)):
            raise ValidationError(_("A valid active vendor and order are required."))
        orders.flush_recordset(["status", "bidding_round"])
        self.env.cr.execute(
            "SELECT id FROM trucalc_order WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
            (orders.ids,),
        )
        orders.invalidate_recordset(["status", "bidding_round"])
        for incoming in vals_list:
            order = orders.filtered(lambda candidate: candidate.id == incoming["order_id"])
            vendor = self.env["trucalc.vendor"].browse(incoming["vendor_id"]).exists()
            if not order or not vendor or not vendor.active:
                raise ValidationError(_("A valid active vendor and order are required."))
            if order.status != "bid_requested" or order.bidding_round <= 0:
                raise ValidationError(_("The order is not in an active bidding round."))
            if not order.due_date:
                raise ValidationError(_("Set a Client Due Date before requesting Vendor bids."))
            fee = self.env["trucalc.vendor.fee"].search([
                ("vendor_id", "=", vendor.id),
                ("service_type", "=", order.service_type),
            ])
            if len(fee) != 1:
                raise ValidationError(_("The vendor has no matching fee schedule."))
            if self.search_count([
                ("order_id", "=", order.id),
                ("vendor_id", "=", vendor.id),
                ("round_number", "=", order.bidding_round),
            ]):
                raise ValidationError(
                    _("This vendor is already invited for the current bidding round.")
                )
            vals = dict(incoming)
            vals.update({
                "round_number": order.bidding_round,
                "state": "invited",
                "invited_by": self.env.user.id,
                "invited_at": fields.Datetime.now(),
                "is_legacy_reconstructed": False,
                "service_type": order.service_type,
                "standard_fee": fee.fee,
                "requested_delivery_date": order.due_date,
            })
            prepared.append(vals)
        invitations = super().create(prepared)
        for invitation in invitations:
            self.env["trucalc.order.vendor.authorization"]._create_for_invitation(
                invitation
            )
            self.env["trucalc.bid.audit"]._log_event(
                "invitation_created", invitation.order_id, invitation=invitation,
                new_values={"vendor_id": invitation.vendor_id.id,
                            "round_number": invitation.round_number,
                            "service_type": invitation.service_type,
                            "standard_fee": invitation.standard_fee,
                            "requested_delivery_date": fields.Date.to_string(
                                invitation.requested_delivery_date
                            )},
            )
        return invitations

    def write(self, vals):
        raise AccessError(_("Invitation changes require an explicit lifecycle action."))

    @api.private
    def _controlled_write(self, vals):
        return super(TruCalcBidInvitation, self).write(vals)

    def unlink(self):
        raise AccessError(_("Invitation history cannot be deleted."))

    def action_set_response_deadline(self, deadline):
        self._require_manager()
        for invitation in self:
            invitation.order_id._lock_for_bid_lifecycle()
            invitation._lock_for_lifecycle()
            if invitation.order_id.bid_response_deadline:
                raise ValidationError(_("Use Extend Bid Deadline for the current bidding round."))
            if invitation.state != "invited":
                raise ValidationError(_("Only an open invitation deadline may be changed."))
            super(TruCalcBidInvitation, invitation).write({"response_deadline": deadline})
            if deadline and fields.Datetime.now() > fields.Datetime.to_datetime(deadline):
                invitation._expire_locked(fields.Datetime.now())
            else:
                self.env["trucalc.order.vendor.authorization"]._update_invitation_expiry(
                    invitation
                )
        return True

    @api.private
    def _lock_bid_authorizations(self):
        authorization = self.env["trucalc.order.vendor.authorization"].sudo().with_context(active_test=False)
        rows = authorization.search([("invitation_id", "in", self.ids)], order="id")
        if rows:
            rows.flush_recordset()
            self.env.cr.execute(
                "SELECT id FROM trucalc_order_vendor_authorization "
                "WHERE id = ANY(%s) ORDER BY id FOR UPDATE", (rows.ids,),
            )
            rows.invalidate_recordset()
        return rows

    @api.private
    def _matching_bid_authorization(self, rows=None):
        self.ensure_one()
        if rows is None:
            rows = self.env["trucalc.order.vendor.authorization"].sudo().with_context(
                active_test=False,
            ).search([("invitation_id", "=", self.id)])
        if len(rows) == 1 and (
            rows.source == "invitation"
            and rows.invitation_id == self
            and rows.order_id == self.order_id
            and rows.vendor_id == self.vendor_id
            and rows.company_id == self.company_id == self.order_id.company_id
            and rows.round_number == self.round_number == self.order_id.bidding_round
            and rows.expires_at == self.response_deadline
            and not self.is_legacy_reconstructed
        ):
            return rows
        return rows.browse()

    @api.private
    def _extend_bid_access(self, authorization, deadline, reactivate, now):
        self.ensure_one()
        reactivating = bool(
            reactivate and self.state == "expired"
            and authorization._is_naturally_expired(now)
            and not self.declined_at and not self.revoked_at
            and not self.bid_ids
        )
        if not reactivating and not (self.state == "invited" and authorization.active):
            return False
        change = {
            "invitation_id": self.id,
            "vendor_id": self.vendor_id.id,
            "authorization_id": authorization.id,
            "previous_deadline": fields.Datetime.to_string(self.response_deadline),
            "previous_state": self.state,
            "previous_authorization_active": authorization.active,
            "previous_deauthorization_reason": authorization.deauthorization_reason,
            "previous_deauthorized_at": fields.Datetime.to_string(authorization.deauthorized_at),
            "new_deadline": fields.Datetime.to_string(deadline),
            "new_authorization_active": True,
        }
        self._controlled_write({"state": "invited", "response_deadline": deadline})
        authorization._set_bid_expiry(deadline, reactivate=reactivating)
        return change

    def action_revoke(self):
        self._require_manager()
        now = fields.Datetime.now()
        for order in self.order_id.sorted("id"):
            order._lock_for_bid_lifecycle()
        for invitation in self.sorted("id"):
            invitation._lock_for_lifecycle()
            if invitation.state != "invited":
                raise ValidationError(_("Only an open invitation may be revoked."))
            if invitation.bid_ids.filtered(lambda bid: bid.status != "draft"):
                raise ValidationError(_("An invitation with a submitted or final bid cannot be revoked."))
        super(TruCalcBidInvitation, self).write({"state": "revoked", "revoked_at": now})
        self.env["trucalc.order.vendor.authorization"]._deactivate(
            [("invitation_id", "in", self.ids)], "revoked", now
        )
        for invitation in self:
            self.env["trucalc.bid.audit"]._log_event(
                "invitation_revoked", invitation.order_id, invitation=invitation
            )
        return True

    def action_vendor_decline(self, reason=None):
        invitation = self._authorized_vendor_invitation()
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError(_("A decline reason is required."))
        reason = reason.strip()
        invitation._validate_current_active()
        if invitation.state != "invited" or invitation.bid_ids.filtered(
            lambda bid: bid.status != "draft"
        ):
            raise ValidationError(_("The invitation cannot be declined."))
        drafts = invitation.bid_ids.filtered(lambda bid: bid.status == "draft")
        if drafts:
            drafts._controlled_unlink()
        super(TruCalcBidInvitation, invitation).write(
            {"state": "declined", "declined_at": fields.Datetime.now(),
             "decline_reason": reason}
        )
        invitation.flush_recordset(["state", "declined_at", "decline_reason"])
        deactivated = self.env["trucalc.order.vendor.authorization"]._deactivate(
            [("invitation_id", "=", invitation.id)], "declined"
        )
        deactivated.flush_recordset([
            "active", "deauthorized_at", "deauthorization_reason"
        ])
        self.env["trucalc.bid.audit"]._log_event(
            "invitation_declined", invitation.order_id, invitation=invitation,
            reason=reason, new_values={"state": "declined", "reason": reason},
        )
        invitation.order_id.sudo().message_post(
            body=Markup(_(
                "Vendor %(vendor)s declined the bid request. Reason: %(reason)s"
            )) % {
                "vendor": invitation.vendor_id.name,
                "reason": reason,
            }
        )
        return True

    def action_vendor_submit_response(self, response_type, proposed_fee=None,
                                      proposed_delivery_date=None, comments=None):
        invitation = self._authorized_vendor_invitation()
        invitation._validate_current_active()
        if not invitation.requested_delivery_date:
            raise ValidationError(_("This historical invitation has no recorded requested delivery date."))
        return self.env["trucalc.bid"]._controlled_submit_response(
            invitation, response_type, proposed_fee=proposed_fee,
            proposed_delivery_date=proposed_delivery_date, comments=comments,
        )

    def action_vendor_create_option(self, values):
        invitation = self._authorized_vendor_invitation()
        invitation._validate_current_active()
        if set(values) - COMMERCIAL_FIELDS:
            raise AccessError(_("Only commercial bid fields may be supplied."))
        if invitation.bid_ids.filtered(lambda bid: bid.status != "draft"):
            raise ValidationError(_("No new options may be added after submission."))
        return self.env["trucalc.bid"]._controlled_create_draft(invitation, values)

    def action_support_create_option(self, values):
        self._require_manager()
        self.ensure_one()
        self._validate_current_active()
        if set(values) - COMMERCIAL_FIELDS:
            raise AccessError(_("Only commercial bid fields may be supplied."))
        if self.bid_ids.filtered(lambda bid: bid.status != "draft"):
            raise ValidationError(_("No new options may be added after submission."))
        return self.env["trucalc.bid"]._controlled_create_draft(self, values)

    def action_vendor_submit(self):
        invitation = self._authorized_vendor_invitation()
        invitation._validate_current_active()
        bids = invitation.bid_ids
        if not bids or any(bid.status != "draft" for bid in bids):
            raise ValidationError(_("All response options must be draft and submitted together."))
        bids._validate_submission_values()
        bids._controlled_write({"status": "submitted"})
        self.env["trucalc.bid.audit"]._log_event(
            "response_submitted", invitation.order_id, invitation=invitation,
            new_values={"bid_ids": bids.ids},
        )
        return True

    @api.private
    def _expire_locked(self, now):
        self.ensure_one()
        if (
            self.is_legacy_reconstructed
            or self.state != "invited"
            or not self.response_deadline
            or now <= self.response_deadline
        ):
            return False
        super(TruCalcBidInvitation, self).write({"state": "expired"})
        self.env["trucalc.order.vendor.authorization"]._deactivate(
            [("invitation_id", "=", self.id)], "expired", now
        )
        self.env["trucalc.bid.audit"]._log_event(
            "invitation_expired", self.order_id, invitation=self
        )
        return True

    @api.model
    @api.private
    def _cron_expire_vendor_order_authorizations(self):
        now = fields.Datetime.now()
        candidates = self.sudo().search([
            ("is_legacy_reconstructed", "=", False),
            ("state", "=", "invited"),
            ("response_deadline", "!=", False),
            ("response_deadline", "<", now),
        ])
        by_order = candidates.grouped("order_id")
        for order in candidates.order_id.sorted("id"):
            # Use the order lock before invitation locks, as submission and extension do.
            order._lock_for_bid_lifecycle()
            for invitation in by_order[order].sorted("id"):
                invitation._lock_for_lifecycle()
                invitation._expire_locked(fields.Datetime.now())
        return True
