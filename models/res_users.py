import logging
import math
import uuid
from contextlib import contextmanager
from datetime import timedelta

from psycopg2 import errors

from odoo import Command, api, fields, models, tools, _
from odoo.exceptions import AccessError, UserError, ValidationError

from ..utils.phone import format_phone


_logger = logging.getLogger(__name__)

BANK_PORTAL_COLUMN_KEYS = (
    "order_number", "borrower", "property_address", "city", "loan_number",
    "loan_purpose", "service_type", "status", "request_date",
    "anticipated_delivery_date", "estimated_delivery_date",
    "completion_date", "fee",
)
VENDOR_PORTAL_COLUMN_KEYS = (
    "order_number", "borrower", "property_address", "loan_purpose",
    "service_type", "status", "invitation_date", "bid_due_date",
    "award_date", "agreed_vendor_fee", "delivery_due_date", "response",
)
INTERNAL_ORDER_COLUMN_KEYS = (
    "order_number", "company_id", "borrower", "property_address",
    "city", "state", "zip_code", "county", "property_type", "service_type",
    "order_date", "due_date", "status", "assigned_vendor_id",
    "vendor_engaged_at", "vendor_delivery_date", "reviewer_user_id",
    "review_due_date", "completed_at", "requestor_id", "loan_number",
    "current_agreed_fee", "loan_purpose",
)
INTERNAL_ORDER_DEFAULT_COLUMN_KEYS = (
    "order_number", "company_id", "borrower", "property_address",
    "service_type", "due_date", "status",
)
INTERNAL_ORDER_MANAGER_ONLY_COLUMN_KEYS = {
    "vendor_engaged_at", "vendor_delivery_date",
}
INTERNAL_ORDER_DATE_COLUMN_KEYS = (
    "order_date", "due_date", "vendor_engaged_at", "vendor_delivery_date",
    "review_due_date", "completed_at",
)
INTERNAL_ORDER_MIN_WIDTH = 80
INTERNAL_ORDER_MAX_WIDTH = 1200


class ResPartner(models.Model):
    _inherit = "res.partner"

    def _generate_signup_token(self, expiration=None):
        """Keep one-time reset nonces on Odoo's reset-token validity window."""
        self.ensure_one()
        if (
            expiration is None
            and (self.sudo().signup_type or "").startswith("reset:")
        ):
            expiration = int(self.env["ir.config_parameter"].sudo().get_param(
                "auth_signup.reset_password.validity.hours", 4,
            ))
        return super()._generate_signup_token(expiration=expiration)


class ResUsers(models.Model):
    _inherit = "res.users"

    trucalc_bank_company_id = fields.Many2one(
        "res.company",
        string="TruCalc Authorized Bank",
        index=True,
        help="Bank this user is authorized to represent in TruCalc.",
    )

    trucalc_vendor_id = fields.Many2one(
        "trucalc.vendor",
        string="TruCalc Vendor Organization",
        index=True,
        help="Vendor organization this user is authorized to represent in TruCalc.",
    )

    trucalc_bank_portal_columns = fields.Json(
        string="Bank Portal Columns",
        copy=False,
        help="Allowlisted Bank Order columns selected by this user.",
    )

    trucalc_vendor_portal_columns = fields.Json(
        string="Vendor Portal Columns",
        copy=False,
        help="Allowlisted Vendor Order columns selected by this user.",
    )

    trucalc_internal_order_list_preferences = fields.Json(
        string="Internal Order List Preferences",
        copy=False,
        groups="base.group_no_one",
        help=(
            "Revisioned, allowlisted column visibility, ordering, and explicit "
            "widths for the primary internal Orders list."
        ),
    )

    @api.constrains(
        "trucalc_bank_portal_columns", "trucalc_vendor_portal_columns",
    )
    def _check_trucalc_portal_columns(self):
        specifications = (
            ("trucalc_bank_portal_columns", BANK_PORTAL_COLUMN_KEYS),
            ("trucalc_vendor_portal_columns", VENDOR_PORTAL_COLUMN_KEYS),
        )
        for user in self:
            for field_name, allowed in specifications:
                value = user[field_name]
                if value in (False, None):
                    continue
                if not isinstance(value, list):
                    raise ValidationError(_(
                        "Portal column preferences must be stored as a list."
                    ))
                selected = {key for key in value if isinstance(key, str)}
                normalized = [key for key in allowed if key in selected]
                if value != normalized or not value or value[0] != "order_number":
                    raise ValidationError(_(
                        "Portal column preferences contain invalid columns or ordering."
                    ))

    @api.constrains("trucalc_internal_order_list_preferences")
    def _check_trucalc_internal_order_list_preferences(self):
        for user in self.sudo():
            value = user.trucalc_internal_order_list_preferences
            if value in (False, None):
                continue
            self._trucalc_validate_internal_order_preferences(value)

    @api.model
    @api.private
    def _trucalc_internal_order_allowed_columns(self, user=None):
        user = (user or self.env.user).sudo()
        groups = user.all_group_ids
        admin = self.env.ref("trucalc_orders.group_trucalc_admin")
        operations = self.env.ref("trucalc_orders.group_trucalc_operations")
        reviewer = self.env.ref("trucalc_orders.group_trucalc_reviewer")
        internal_group_ids = {admin.id, operations.id, reviewer.id}
        if (
            not user.active
            or user.share
            or not (internal_group_ids & set(groups.ids))
        ):
            raise AccessError(_(
                "Internal Order list preferences are available only to authorized "
                "TruCalc internal users."
            ))
        if admin in groups or operations in groups:
            return list(INTERNAL_ORDER_COLUMN_KEYS)
        return [
            key for key in INTERNAL_ORDER_COLUMN_KEYS
            if key not in INTERNAL_ORDER_MANAGER_ONLY_COLUMN_KEYS
        ]

    @api.model
    @api.private
    def _trucalc_validate_internal_order_columns(
        self, columns, allowed, *, order=None,
    ):
        if not isinstance(columns, list) or any(
            not isinstance(key, str) for key in columns
        ):
            raise ValidationError(_("Selected columns must be a list of field names."))
        if len(columns) != len(set(columns)):
            raise ValidationError(_("Selected columns cannot contain duplicates."))
        if "order_number" not in columns:
            raise ValidationError(_("Order Number is a required column."))
        if any(key not in allowed for key in columns):
            raise ValidationError(_("Selected columns contain an unavailable field."))
        order = order or allowed
        return [key for key in order if key in columns]

    @api.model
    @api.private
    def _trucalc_validate_internal_order_widths(self, widths, allowed):
        if not isinstance(widths, dict):
            raise ValidationError(_("Column widths must be a field-to-pixel mapping."))
        normalized = {}
        for key, width in widths.items():
            if key not in allowed:
                raise ValidationError(_("Column widths contain an unavailable field."))
            if (
                isinstance(width, bool)
                or not isinstance(width, (int, float))
                or not math.isfinite(width)
            ):
                raise ValidationError(_("Column widths must be numeric pixel values."))
            width = round(width)
            if not INTERNAL_ORDER_MIN_WIDTH <= width <= INTERNAL_ORDER_MAX_WIDTH:
                raise ValidationError(_(
                    "Column widths must be between %(minimum)s and %(maximum)s pixels.",
                    minimum=INTERNAL_ORDER_MIN_WIDTH,
                    maximum=INTERNAL_ORDER_MAX_WIDTH,
                ))
            normalized[key] = width
        return {key: normalized[key] for key in allowed if key in normalized}

    @api.model
    @api.private
    def _trucalc_validate_internal_order_preferences(self, value):
        if not isinstance(value, dict):
            raise ValidationError(_("Internal Order list preferences are malformed."))
        allowed_keys = {
            "revision", "columns", "widths", "eligible", "order",
        }
        if set(value) not in (
            allowed_keys - {"order"},
            allowed_keys,
        ):
            raise ValidationError(_("Internal Order list preferences are malformed."))
        revision = value["revision"]
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise ValidationError(_("The preference revision is invalid."))
        eligible = value["eligible"]
        if (
            not isinstance(eligible, list)
            or any(not isinstance(key, str) for key in eligible)
            or len(eligible) != len(set(eligible))
            or any(key not in INTERNAL_ORDER_COLUMN_KEYS for key in eligible)
            or not eligible
            or eligible[0] != "order_number"
        ):
            raise ValidationError(_("The preference eligibility snapshot is invalid."))
        order = value.get("order", eligible)
        self._trucalc_validate_internal_order_order(order, eligible)
        self._trucalc_validate_internal_order_columns(
            value["columns"], eligible, order=order,
        )
        self._trucalc_validate_internal_order_widths(value["widths"], eligible)

    @api.model
    @api.private
    def _trucalc_validate_internal_order_order(self, order, allowed):
        if not isinstance(order, list) or any(
            not isinstance(key, str) for key in order
        ):
            raise ValidationError(_("Column order must be a list of field names."))
        if len(order) != len(set(order)):
            raise ValidationError(_("Column order cannot contain duplicates."))
        if order != list(dict.fromkeys(order)) or set(order) != set(allowed):
            raise ValidationError(_(
                "Column order must contain every available field exactly once."
            ))
        if not order or order[0] != "order_number":
            raise ValidationError(_("Order Number must remain the first column."))
        return list(order)

    @api.model
    @api.private
    def _trucalc_normalize_internal_order_order(self, stored_order, allowed):
        if not isinstance(stored_order, list):
            return list(allowed)
        normalized = []
        for key in stored_order:
            if (
                isinstance(key, str)
                and key in allowed
                and key not in normalized
            ):
                normalized.append(key)
        if "order_number" in normalized:
            normalized.remove("order_number")
        normalized.insert(0, "order_number")
        if "completed_at" in allowed and "completed_at" not in normalized:
            date_positions = [
                normalized.index(key) for key in INTERNAL_ORDER_DATE_COLUMN_KEYS
                if key != "completed_at" and key in normalized
            ]
            if date_positions:
                insertion = max(date_positions) + 1
            else:
                insertion = min(allowed.index("completed_at"), len(normalized))
            normalized.insert(insertion, "completed_at")
        # Newly eligible or newly introduced fields are deterministic and hidden:
        # append them in the approved canonical sequence without disturbing the
        # user's saved relative order.
        normalized.extend(key for key in allowed if key not in normalized)
        return normalized

    @api.model
    @api.private
    def _trucalc_internal_order_preferences_payload(self, stored=None):
        allowed = self._trucalc_internal_order_allowed_columns()
        defaults = [key for key in INTERNAL_ORDER_DEFAULT_COLUMN_KEYS if key in allowed]
        stored = stored if isinstance(stored, dict) else {}
        order = self._trucalc_normalize_internal_order_order(
            stored.get("order"), allowed,
        )
        stored_columns = stored.get("columns", defaults)
        columns = [key for key in order if key in stored_columns]
        if "order_number" not in columns:
            columns.insert(0, "order_number")
        stored_widths = stored.get("widths", {})
        widths = {
            key: stored_widths[key] for key in allowed
            if key in stored_widths
            and isinstance(stored_widths[key], (int, float))
            and not isinstance(stored_widths[key], bool)
            and INTERNAL_ORDER_MIN_WIDTH <= stored_widths[key] <= INTERNAL_ORDER_MAX_WIDTH
        }
        revision = stored.get("revision", 0)
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            revision = 0
        return {
            "revision": revision,
            "columns": columns,
            "order": order,
            "widths": widths,
            "allowed_columns": allowed,
            "default_order": list(allowed),
            "default_columns": defaults,
            "initialized": bool(stored),
            "minimum_width": INTERNAL_ORDER_MIN_WIDTH,
            "maximum_width": INTERNAL_ORDER_MAX_WIDTH,
        }

    @api.model
    def trucalc_get_internal_order_list_preferences(self):
        user = self.env.user.sudo()
        return self._trucalc_internal_order_preferences_payload(
            user.trucalc_internal_order_list_preferences
        )

    @api.model
    def trucalc_update_internal_order_list_preferences(
        self, expected_revision, operation, columns=None, widths=None,
        order=None,
    ):
        if (
            isinstance(expected_revision, bool)
            or not isinstance(expected_revision, int)
            or expected_revision < 0
        ):
            raise ValidationError(_("The expected preference revision is invalid."))
        if operation not in {
            "save_visibility", "save_widths", "save_order", "reset_widths",
            "reset_order", "restore_defaults",
        }:
            raise ValidationError(_("The preference operation is invalid."))

        actor = self.env.user
        allowed = self._trucalc_internal_order_allowed_columns(actor)
        self._trucalc_advisory_lock(
            "internal-order-list-preferences", actor.id,
        )
        user = actor.sudo()
        user.invalidate_recordset(["trucalc_internal_order_list_preferences"])
        stored = user.trucalc_internal_order_list_preferences or {}
        current = self._trucalc_internal_order_preferences_payload(stored)
        if expected_revision != current["revision"]:
            return {"ok": False, "conflict": True, "preferences": current}

        saved_columns = current["columns"]
        saved_widths = current["widths"]
        saved_order = current["order"]
        if operation == "save_visibility":
            saved_columns = self._trucalc_validate_internal_order_columns(
                columns, allowed, order=saved_order,
            )
        elif operation == "save_widths":
            saved_widths = self._trucalc_validate_internal_order_widths(
                widths, allowed,
            )
        elif operation == "save_order":
            saved_order = self._trucalc_validate_internal_order_order(
                order, allowed,
            )
            saved_columns = [
                key for key in saved_order if key in saved_columns
            ]
        elif operation == "reset_widths":
            saved_widths = {}
        elif operation == "reset_order":
            saved_order = list(allowed)
            saved_columns = [
                key for key in saved_order if key in saved_columns
            ]
        else:
            saved_order = list(allowed)
            saved_columns = [
                key for key in INTERNAL_ORDER_DEFAULT_COLUMN_KEYS if key in allowed
            ]
            saved_widths = {}

        new_value = {
            "revision": current["revision"] + 1,
            "columns": saved_columns,
            "order": saved_order,
            "widths": saved_widths,
            "eligible": allowed,
        }
        self._trucalc_validate_internal_order_preferences(new_value)
        user.with_context(trucalc_internal_order_preferences_write=True).write({
            "trucalc_internal_order_list_preferences": new_value,
        })
        return {
            "ok": True,
            "conflict": False,
            "preferences": self._trucalc_internal_order_preferences_payload(new_value),
        }

    def _notify_security_setting_update(
        self, subject, content, mail_values=None, **kwargs,
    ):
        if self.env.context.get("trucalc_suppress_security_update_mail"):
            return None
        return super()._notify_security_setting_update(
            subject, content, mail_values=mail_values, **kwargs,
        )

    @api.model
    @api.private
    def _trucalc_advisory_lock(self, *keys):
        """Serialize narrow controlled mutations using stable PostgreSQL keys."""
        normalized = sorted({str(key) for key in keys if key is not None})
        for key in normalized:
            self.env.cr.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                ["trucalc_orders:%s" % key],
            )

    @api.model
    @api.private
    def _trucalc_lock_internal_admin_roster(self):
        """Fence the Administrator roster against an older ORM snapshot."""
        self._trucalc_advisory_lock("internal-admin-roster")
        admin_group = self.env.ref("trucalc_orders.group_trucalc_admin")
        try:
            with self.env.cr.savepoint():
                # A no-op UPDATE creates a row-version conflict when a waiter began
                # before the prior roster mutation committed.  That prevents a
                # REPEATABLE READ transaction from validating a stale roster.
                self.env.cr.execute(
                    "UPDATE res_groups SET id = id WHERE id = %s RETURNING id",
                    [admin_group.id],
                )
                if not self.env.cr.fetchone():
                    raise ValidationError(_(
                        "The TruCalc Administrator roster is unavailable."
                    ))
        except errors.SerializationFailure as exc:
            raise ValidationError(_(
                "The TruCalc Administrator roster changed concurrently. "
                "Reload and try again."
            )) from exc
        admin_group.invalidate_recordset()
        return admin_group

    @api.private
    def _trucalc_lock_reviewer_roster(self):
        """Serialize eligibility and assignment changes for these Reviewers."""
        reviewers = self.sudo().with_context(active_test=False).exists().sorted("id")
        if len(reviewers) != len(self):
            raise AccessError(_("The managed Reviewer no longer exists."))
        self._trucalc_advisory_lock(*(
            "reviewer:%s" % reviewer.id for reviewer in reviewers
        ))
        try:
            with self.env.cr.savepoint():
                for reviewer in reviewers:
                    # See the Administrator fence above. Assignment, reassignment,
                    # capability removal, and deactivation all update this row
                    # version before evaluating eligibility or active assignments.
                    self.env.cr.execute(
                        "UPDATE res_users SET id = id WHERE id = %s RETURNING id",
                        [reviewer.id],
                    )
                    if not self.env.cr.fetchone():
                        raise AccessError(_(
                            "The managed Reviewer no longer exists."
                        ))
        except errors.SerializationFailure as exc:
            raise ValidationError(_(
                "Reviewer eligibility or assignment changed concurrently. "
                "Reload and try again."
            )) from exc
        reviewers.invalidate_recordset()
        reviewers.mapped("partner_id").invalidate_recordset()
        return reviewers

    @api.private
    def _trucalc_lock_target(self):
        self.ensure_one()
        user = self.sudo().with_context(active_test=False).exists()
        if len(user) != 1:
            raise AccessError(_("The managed user no longer exists."))
        self.env.cr.execute("SELECT id FROM res_users WHERE id = %s FOR UPDATE", [user.id])
        self.env.cr.execute(
            "SELECT id FROM res_partner WHERE id = %s FOR UPDATE",
            [user.partner_id.id],
        )
        user.invalidate_recordset()
        user.partner_id.invalidate_recordset()
        return user

    @api.model
    @api.private
    def _trucalc_token_metadata(self, kind, mail, template, *, resend=False):
        parameter = (
            "auth_signup.reset_password.validity.hours"
            if kind == "reset"
            else "auth_signup.signup.validity.hours"
        )
        default_hours = 4 if kind == "reset" else 144
        hours = int(self.env["ir.config_parameter"].sudo().get_param(
            parameter, default_hours,
        ))
        sent_at = fields.Datetime.now()
        outcome = (
            "sent" if mail.state == "sent"
            else "queued" if mail.state == "outgoing"
            else "failed"
        )
        return {
            "account_action": kind,
            "link_kind": kind,
            "resend": bool(resend),
            "delivery_outcome": outcome,
            "sent_at": fields.Datetime.to_string(sent_at),
            "expires_at": fields.Datetime.to_string(sent_at + timedelta(hours=hours)),
            "validity_hours": hours,
            "template": template.get_external_id().get(template.id),
        }

    @api.private
    def _trucalc_account_state_from_audit(
        self, audit_model, invitation_events, reset_events,
    ):
        """Return authoritative setup state without exposing signed tokens."""
        self.ensure_one()
        user = self.sudo().with_context(active_test=False)
        if not user.active:
            return "inactive"
        token_type = user.partner_id.sudo().signup_type or ""
        events = tuple(invitation_events) + tuple(reset_events)
        latest = self.env[audit_model].sudo().search([
            ("target_user_id", "=", user.id),
            ("event_type", "in", events),
        ], order="event_at desc, id desc", limit=1)
        expires_at = False
        metadata = (latest.metadata or {}) if latest else {}
        if metadata.get("expires_at"):
            try:
                expires_at = fields.Datetime.to_datetime(metadata["expires_at"])
            except (TypeError, ValueError):
                expires_at = False
        token_is_current = bool(token_type) and (
            not expires_at or expires_at > fields.Datetime.now()
        )
        if user.login_date:
            if token_type.startswith("reset:") and token_is_current:
                return "reset_pending"
            return "confirmed"
        invitation_history = bool(latest and latest.event_type in invitation_events)
        if token_type.startswith("signup"):
            return "invitation_pending" if token_is_current else "invitation_expired"
        if invitation_history:
            return "invitation_expired"
        return "never_invited"

    @api.model
    @api.private
    def _trucalc_assert_account_action(self, state, action):
        allowed = {
            "invite": {"never_invited"},
            "resend_invite": {"invitation_pending", "invitation_expired"},
            "reset": {"confirmed", "reset_pending"},
        }
        if state not in allowed[action]:
            messages = {
                "invite": _("Send Invitation is available only for an active user who has never been invited."),
                "resend_invite": _("Resend Invitation is available only while account setup is pending or expired."),
                "reset": _("Send Password Reset is available only for an active confirmed user."),
            }
            raise ValidationError(messages[action])
        return True

    @api.model
    @api.private
    def _trucalc_bank_role_map(self):
        return {
            "administrator": self.env.ref("trucalc_orders.group_bank_admin"),
            "requestor": self.env.ref("trucalc_orders.group_bank_requestor"),
            "view_only": self.env.ref("trucalc_orders.group_bank_view_only"),
        }

    @api.private
    def _trucalc_bank_role_key(self):
        self.ensure_one()
        memberships = self._trucalc_persona_membership()["bank"]
        for key, group in self._trucalc_bank_role_map().items():
            if group in memberships:
                return key
        return False

    @api.model
    @api.private
    def _trucalc_normalize_login(self, value):
        normalized = tools.email_normalize(value or "")
        if not normalized or normalized != (value or "").strip().casefold():
            raise ValidationError(_("Enter one valid email address for the Bank user."))
        return normalized

    @api.model
    @api.private
    def _trucalc_clean_bank_phone(self, value):
        return format_phone(value)

    @api.model
    @api.private
    def _trucalc_identity_collision(self):
        return ValidationError(_(
            "This email cannot be provisioned automatically. Resolve the identity "
            "through controlled administration before trying again."
        ))

    @api.model
    @api.private
    def _trucalc_raise_identity_unique_collision(self, exc):
        """Translate only the expected login backstop into the neutral error."""
        if (
            isinstance(exc, errors.UniqueViolation)
            and exc.diag.constraint_name == "res_users_login_key"
        ):
            raise self._trucalc_identity_collision() from exc
        raise exc

    @contextmanager
    def _trucalc_identity_savepoint(self):
        """Keep expected concurrent login collisions scoped and recoverable."""
        try:
            with self.env.cr.savepoint():
                yield
        except errors.UniqueViolation as exc:
            self._trucalc_raise_identity_unique_collision(exc)

    @api.model
    @api.private
    def _trucalc_find_bank_user_identity(self, normalized):
        Users = self.sudo().with_context(active_test=False)
        Partners = self.env["res.partner"].sudo().with_context(active_test=False)
        users = Users.search([
            "|", ("login", "=ilike", normalized),
            ("partner_id.email", "=ilike", normalized),
        ]).filtered(lambda item: (
            tools.email_normalize(item.login or "") == normalized
            or tools.email_normalize(item.partner_id.email or "") == normalized
        ))
        partners = Partners.search([("email", "=ilike", normalized)]).filtered(
            lambda item: tools.email_normalize(item.email or "") == normalized
        ) | users.partner_id
        if len(users) > 1 or len(partners) > 1:
            raise self._trucalc_identity_collision()
        if users and (
            not partners
            or users.partner_id != partners
            or tools.email_normalize(users.login or "") != normalized
            or tools.email_normalize(users.partner_id.email or "") != normalized
        ):
            raise self._trucalc_identity_collision()
        return partners, users

    @api.model
    @api.private
    def _trucalc_assert_bank_email_available(self, normalized, target):
        target.ensure_one()
        Users = self.sudo().with_context(active_test=False)
        Partners = self.env["res.partner"].sudo().with_context(active_test=False)
        users = Users.search([
            ("id", "!=", target.id),
            "|", ("login", "=ilike", normalized),
            ("partner_id.email", "=ilike", normalized),
        ]).filtered(lambda item: (
            tools.email_normalize(item.login or "") == normalized
            or tools.email_normalize(item.partner_id.email or "") == normalized
        ))
        partners = Partners.search([
            ("id", "!=", target.partner_id.id),
            ("email", "=ilike", normalized),
        ]).filtered(
            lambda item: tools.email_normalize(item.email or "") == normalized
        )
        if users or partners:
            raise self._trucalc_identity_collision()
        return True

    @api.private
    def _trucalc_assert_plain_portal_reusable(self):
        self.ensure_one()
        user = self.sudo()
        membership = user._trucalc_persona_membership()
        if (
            not user.active or not user.share
            or self.env.ref("base.group_portal") not in user.all_group_ids
            or self.env.ref("base.group_user") in user.all_group_ids
            or self.env.ref("base.group_public") in user.all_group_ids
            or any(membership.values())
            or user.trucalc_bank_company_id or user.trucalc_vendor_id
        ):
            raise self._trucalc_identity_collision()
        return user

    @api.private
    def _trucalc_assert_managed_bank_user(self, bank, require_active=True):
        self.ensure_one()
        bank = bank._trucalc_bank_identity_record(require_active=require_active)
        user = self.sudo().with_context(active_test=False).exists()
        membership = user._trucalc_persona_membership() if user else {}
        if (
            not user or (require_active and not user.active)
            or len(membership.get("bank", self.env["res.groups"])) != 1
            or membership.get("internal") or membership.get("reviewer")
            or membership.get("vendor") or user.trucalc_vendor_id
            or user.trucalc_bank_company_id != bank
            or user.company_id != bank or user.company_ids != bank
            or not user.share
            or self.env.ref("base.group_portal") not in user.all_group_ids
            or self.env.ref("base.group_user") in user.all_group_ids
            or self.env.ref("base.group_public") in user.all_group_ids
        ):
            raise AccessError(_("The Bank user is not configured for this controlled action."))
        if require_active:
            user._trucalc_bank_identity()
        return user

    @api.model
    @api.private
    def _trucalc_provision_bank_user(
        self, bank, name, login, role, active=True, phone=False,
    ):
        actor = self.env["res.company"]._trucalc_require_bank_administrator()
        bank = bank._trucalc_bank_identity_record()
        normalized = self._trucalc_normalize_login(login)
        self._trucalc_advisory_lock("identity:%s" % normalized)
        clean_name = " ".join((name or "").split())
        role_group = self._trucalc_bank_role_map().get(role)
        if not clean_name or not role_group:
            raise ValidationError(_("Name and one Bank role are required."))
        partner, user = self._trucalc_find_bank_user_identity(normalized)
        if user:
            if user.trucalc_bank_company_id == bank and user._trucalc_bank_role_key():
                if user.active:
                    raise ValidationError(_(
                        "This Bank user already exists. Use the controlled Bank Users actions."
                    ))
                raise ValidationError(_(
                    "This Bank user is inactive. Use the controlled Reactivate action."
                ))
            user._trucalc_assert_plain_portal_reusable()
        elif partner:
            if not partner.active or partner.user_ids:
                raise self._trucalc_identity_collision()
        with self._trucalc_identity_savepoint():
            values = {
                "name": clean_name,
                "login": normalized,
                "email": normalized,
                "phone": self._trucalc_clean_bank_phone(phone),
                "active": bool(active),
                "share": True,
                "group_ids": [Command.set([role_group.id])],
                "trucalc_bank_company_id": bank.id,
                "trucalc_vendor_id": False,
                "company_id": bank.id,
                "company_ids": [Command.set([bank.id])],
            }
            if user:
                user.with_context(no_reset_password=True).write(values)
            else:
                if partner:
                    values["partner_id"] = partner.id
                user = self.sudo().with_context(no_reset_password=True).create(values)
            user.invalidate_recordset()
            user._trucalc_assert_managed_bank_user(bank, require_active=bool(active))
            self.env["trucalc.bank.admin.audit"]._trucalc_log(
                "bank_user_created", actor, bank, target_user=user,
                prior_status=False, new_status="active" if active else "inactive",
                metadata={
                    "role": role,
                    "reused_identity": bool(partner),
                    "phone_provided": bool(self._trucalc_clean_bank_phone(phone)),
                },
            )
        return user

    @api.private
    def _trucalc_edit_bank_identity(self, bank, name, phone=False):
        self.ensure_one()
        actor = self.env["res.company"]._trucalc_require_bank_administrator()
        target = self._trucalc_assert_managed_bank_user(bank)
        target = target._trucalc_lock_target()._trucalc_assert_managed_bank_user(bank)
        clean_name = " ".join((name or "").split())
        if not clean_name:
            raise ValidationError(_("Bank User Name is required."))
        clean_phone = self._trucalc_clean_bank_phone(phone)
        prior = {"name": target.name, "phone": target.phone or False}
        if format_phone(prior["phone"]) == clean_phone:
            # Do not rewrite equivalent legacy storage solely for presentation.
            clean_phone = prior["phone"]
        updated = {"name": clean_name, "phone": clean_phone}
        changes = {
            field_name: {"old": prior[field_name], "new": updated[field_name]}
            for field_name in updated
            if prior[field_name] != updated[field_name]
        }
        if not changes:
            return False
        with self.env.cr.savepoint():
            target.write(updated)
            target.invalidate_recordset()
            target = target._trucalc_assert_managed_bank_user(bank)
            if target.name != clean_name or (target.phone or False) != clean_phone:
                raise ValidationError(_(
                    "The Bank user identity update did not complete safely."
                ))
            self.env["trucalc.bank.admin.audit"]._trucalc_log(
                "bank_user_identity_updated", actor, bank, target_user=target,
                metadata={
                    "changed_fields": sorted(changes),
                    "changes": changes,
                },
            )
        return True

    @api.private
    def _trucalc_change_bank_email(self, bank, login):
        self.ensure_one()
        actor = self.env["res.company"]._trucalc_require_bank_administrator()
        target = self._trucalc_assert_managed_bank_user(bank)
        normalized = self._trucalc_normalize_login(login)
        old_normalized = self._trucalc_normalize_login(target.login)
        self._trucalc_advisory_lock(
            "identity:%s" % old_normalized,
            "identity:%s" % normalized,
        )
        target = target._trucalc_lock_target()._trucalc_assert_managed_bank_user(bank)
        old_login = target.login
        old_email = target.email or False
        if (
            tools.email_normalize(old_login or "") == normalized
            and tools.email_normalize(old_email or "") == normalized
        ):
            raise ValidationError(_("The Bank user already uses this email address."))

        partner_id = target.partner_id.id
        user_id = target.id
        invitation_state = target._trucalc_bank_account_state(bank)
        outstanding_link = bool(target.partner_id.signup_type)
        with self._trucalc_identity_savepoint():
            self._trucalc_assert_bank_email_available(normalized, target)
            target.with_context(
                no_reset_password=True,
                trucalc_suppress_security_update_mail=True,
            ).write({
                "login": normalized,
                "email": normalized,
            })
            if outstanding_link:
                target.partner_id.sudo().signup_cancel()
            target.invalidate_recordset()
            target.partner_id.invalidate_recordset()
            target = target._trucalc_assert_managed_bank_user(bank)
            if (
                target.id != user_id
                or target.partner_id.id != partner_id
                or target.login != normalized
                or target.email != normalized
                or (outstanding_link and target.partner_id.signup_type)
            ):
                raise ValidationError(_(
                    "The Bank user email update did not complete safely."
                ))
            self.env["trucalc.bank.admin.audit"]._trucalc_log(
                "bank_user_email_updated", actor, bank, target_user=target,
                prior_status=old_login, new_status=normalized,
                metadata={
                    "old_login": old_login,
                    "old_email": old_email,
                    "new_login": normalized,
                    "new_email": normalized,
                    "invitation_state": invitation_state,
                    "pending_invite_invalidated": outstanding_link,
                    "outstanding_account_link_invalidated": outstanding_link,
                },
            )
        return True

    @api.private
    def _trucalc_change_bank_role(self, bank, role):
        self.ensure_one()
        actor = self.env["res.company"]._trucalc_require_bank_administrator()
        target = self._trucalc_assert_managed_bank_user(bank)
        target = target._trucalc_lock_target()._trucalc_assert_managed_bank_user(bank)
        selected = self._trucalc_bank_role_map().get(role)
        if not selected:
            raise ValidationError(_("Select one Bank role."))
        prior = target._trucalc_bank_role_key()
        if prior == role:
            raise ValidationError(_("The Bank user already has this role."))
        bank_roles = self.env["res.groups"].browse(
            [group.id for group in self._trucalc_bank_role_map().values()]
        )
        direct = target.group_ids - bank_roles
        with self.env.cr.savepoint():
            target.write({
                "group_ids": [Command.set((direct | selected).ids)],
                "trucalc_bank_company_id": bank.id,
                "company_id": bank.id,
                "company_ids": [Command.set([bank.id])],
            })
            target.invalidate_recordset()
            target._trucalc_assert_managed_bank_user(bank)
            self.env["trucalc.bank.admin.audit"]._trucalc_log(
                "role_changed", actor, bank, target_user=target,
                prior_status=prior, new_status=role,
            )
        return True

    @api.private
    def _trucalc_deactivate_bank_user(self, bank):
        self.ensure_one()
        actor = self.env["res.company"]._trucalc_require_bank_administrator()
        target = self._trucalc_assert_managed_bank_user(bank)
        target = target._trucalc_lock_target()._trucalc_assert_managed_bank_user(bank)
        with self.env.cr.savepoint():
            target.write({"active": False})
            target.invalidate_recordset()
            target._trucalc_assert_managed_bank_user(bank, require_active=False)
            if target.active or target.partner_id.signup_type:
                raise ValidationError(_("Bank user deactivation did not complete safely."))
            self.env["trucalc.bank.admin.audit"]._trucalc_log(
                "user_deactivated", actor, bank, target_user=target,
                prior_status="active", new_status="inactive",
            )
        return True

    @api.private
    def _trucalc_reactivate_bank_user(self, bank):
        self.ensure_one()
        actor = self.env["res.company"]._trucalc_require_bank_administrator()
        bank = bank._trucalc_bank_identity_record()
        target = self._trucalc_assert_managed_bank_user(bank, require_active=False)
        if target.active:
            raise ValidationError(_("The Bank user is already active."))
        normalized = self._trucalc_normalize_login(target.login)
        self._trucalc_advisory_lock("identity:%s" % normalized)
        target = target._trucalc_lock_target()._trucalc_assert_managed_bank_user(
            bank, require_active=False,
        )
        partner, collision = self._trucalc_find_bank_user_identity(normalized)
        if collision != target or partner != target.partner_id:
            raise self._trucalc_identity_collision()
        with self.env.cr.savepoint():
            target.write({
                "active": True, "share": True,
                "trucalc_bank_company_id": bank.id,
                "trucalc_vendor_id": False,
                "company_id": bank.id,
                "company_ids": [Command.set([bank.id])],
            })
            target.invalidate_recordset()
            target._trucalc_assert_managed_bank_user(bank)
            self.env["trucalc.bank.admin.audit"]._trucalc_log(
                "user_reactivated", actor, bank, target_user=target,
                prior_status="inactive", new_status="active",
            )
        return True

    @api.private
    def _trucalc_bank_account_state(self, bank):
        self.ensure_one()
        self._trucalc_assert_managed_bank_user(bank, require_active=False)
        return self._trucalc_account_state_from_audit(
            "trucalc.bank.admin.audit",
            (
                "invitation_sent", "invitation_resent", "invitation_queued",
                "invitation_resend_queued", "invitation_failed",
                "invitation_resend_failed",
            ),
            ("password_reset_sent", "password_reset_queued", "password_reset_failed"),
        )

    @api.private
    def _trucalc_send_bank_account_email(self, bank, action):
        self.ensure_one()
        actor = self.env["res.company"]._trucalc_require_bank_administrator()
        target = self._trucalc_assert_managed_bank_user(bank)
        normalized = self._trucalc_normalize_login(target.login)
        self._trucalc_advisory_lock("identity:%s" % normalized)
        target = target._trucalc_lock_target()._trucalc_assert_managed_bank_user(bank)
        partner, collision = self._trucalc_find_bank_user_identity(normalized)
        if collision != target or partner != target.partner_id:
            raise self._trucalc_identity_collision()
        state = target._trucalc_bank_account_state(bank)
        self._trucalc_assert_account_action(state, action)
        reset = action == "reset"
        resend = action == "resend_invite"
        template = self.env.ref(
            "trucalc_orders.mail_template_bank_user_password_reset"
            if reset else "trucalc_orders.mail_template_bank_user_invitation"
        )
        main_company = self.env.ref("base.main_company")
        if not main_company.email:
            raise UserError(_("The TruCalc sender email is not configured."))
        try:
            with self.env.cr.savepoint():
                target.partner_id.sudo().signup_prepare(
                    signup_type="%s:%s" % (
                        "reset" if reset else "signup", uuid.uuid4().hex,
                    ),
                )
                mail_id = template.sudo().with_context(
                    dbname=self.env.cr.dbname,
                    lang=target.lang or self.env.lang,
                    allowed_company_ids=[main_company.id],
                ).send_mail(
                    target.id, force_send=True, raise_exception=False,
                    email_values={
                        # Retain the exact rendered outbound artifact for delivery
                        # inspection and for diagnosing a failed SMTP attempt.
                        "auto_delete": False,
                        "email_from": main_company.email_formatted,
                        "email_to": target.email,
                        "recipient_ids": [],
                        "partner_ids": [],
                    },
                )
                if not mail_id:
                    raise UserError(_(
                        "The TruCalc account email could not be created."
                    ))
                mail = self.env["mail.mail"].sudo().browse(mail_id).exists()
                if not mail:
                    raise UserError(_(
                        "The TruCalc account email could not be retained for inspection."
                    ))
                target._trucalc_assert_managed_bank_user(bank)
                metadata = self._trucalc_token_metadata(
                    "reset" if reset else "invitation", mail, template,
                    resend=resend,
                )
                outcome = metadata["delivery_outcome"]
                if reset:
                    event_type = "password_reset_%s" % outcome
                elif resend:
                    event_type = {
                        "sent": "invitation_resent",
                        "queued": "invitation_resend_queued",
                        "failed": "invitation_resend_failed",
                    }[outcome]
                else:
                    event_type = "invitation_%s" % outcome
                self.env["trucalc.bank.admin.audit"]._trucalc_log(
                    event_type, actor, bank, target_user=target,
                    new_status=("reset_pending" if reset else "invitation_pending"),
                    mail=mail, metadata=metadata,
                )
        except Exception as exc:
            if isinstance(exc, (AccessError, ValidationError, UserError)):
                raise
            raise UserError(_(
                "The TruCalc account email could not be sent."
            )) from exc
        return {
            "sent": mail.state == "sent",
            "queued": mail.state == "outgoing",
            "mail_id": mail.id,
            "state": mail.state,
        }

    @api.private
    def _trucalc_send_bank_invitation(self, bank):
        return self._trucalc_send_bank_account_email(bank, "invite")

    @api.private
    def _trucalc_resend_bank_invitation(self, bank):
        return self._trucalc_send_bank_account_email(bank, "resend_invite")

    @api.private
    def _trucalc_send_bank_password_reset(self, bank):
        return self._trucalc_send_bank_account_email(bank, "reset")

    @api.model
    @api.private
    def _trucalc_internal_role_map(self):
        return {
            "administrator": self.env.ref("trucalc_orders.group_trucalc_admin"),
            "operations": self.env.ref("trucalc_orders.group_trucalc_operations"),
        }

    @api.private
    def _trucalc_internal_role_key(self):
        self.ensure_one()
        memberships = self._trucalc_persona_membership()["internal"]
        for key, group in self._trucalc_internal_role_map().items():
            if group in memberships:
                return key
        return False

    @api.private
    def _trucalc_should_hide_company_selector(self):
        """Return whether the standard company chooser is noise for this user."""
        self.ensure_one()
        user = self.sudo().with_context(active_test=False)
        membership = user._trucalc_persona_membership()
        effective_groups = user.all_group_ids
        return bool(
            user.active
            and not user.share
            and len(membership["internal"]) == 1
            and not membership["bank"]
            and not membership["vendor"]
            and not user.trucalc_bank_company_id
            and not user.trucalc_vendor_id
            and self.env.ref("base.group_user") in effective_groups
            and self.env.ref("base.group_system") not in effective_groups
            and user.company_id == self.env.ref("base.main_company")
            and user.company_ids == user._trucalc_internal_companies()
        )

    @api.model
    @api.private
    def _trucalc_normalize_internal_login(self, value):
        normalized = tools.email_normalize(value or "")
        if not normalized or normalized != (value or "").strip().casefold():
            raise ValidationError(_(
                "Enter one valid email address for the TruCalc internal user."
            ))
        return normalized

    @api.model
    @api.private
    def _trucalc_format_internal_phone(self, value):
        return format_phone(value)

    @api.model
    @api.private
    def _trucalc_find_internal_user_identity(self, normalized):
        return self._trucalc_find_bank_user_identity(normalized)

    @api.model
    @api.private
    def _trucalc_assert_internal_email_available(self, normalized, target):
        return self._trucalc_assert_bank_email_available(normalized, target)

    @api.model
    @api.private
    def _trucalc_internal_companies(self):
        main_company = self.env.ref("base.main_company")
        banks = self.env["res.company"].sudo().with_context(active_test=False).search([
            ("trucalc_is_bank", "=", True),
        ])
        return main_company | banks

    @api.model
    @api.private
    def _trucalc_require_internal_administrator(self):
        actor = self.env.user
        membership = actor._trucalc_persona_membership()
        if (
            not actor.active or actor.share
            or membership["internal"] != self.env.ref(
                "trucalc_orders.group_trucalc_admin"
            )
            or membership["bank"] or membership["vendor"]
            or actor.trucalc_bank_company_id or actor.trucalc_vendor_id
            or self.env.ref("base.group_user") not in actor.sudo().all_group_ids
        ):
            raise AccessError(_(
                "Only active TruCalc Administrators may manage TruCalc internal users."
            ))
        return actor

    @api.private
    def _trucalc_assert_managed_internal_user(
        self, require_active=True, require_company_binding=True,
    ):
        self.ensure_one()
        user = self.sudo().with_context(active_test=False).exists()
        membership = user._trucalc_persona_membership() if user else {}
        companies = self._trucalc_internal_companies()
        if (
            not user or (require_active and not user.active)
            or len(membership.get("internal", self.env["res.groups"])) != 1
            or membership.get("bank") or membership.get("vendor")
            or user.share
            or self.env.ref("base.group_user") not in user.all_group_ids
            or user.trucalc_bank_company_id or user.trucalc_vendor_id
            or (
                require_company_binding
                and (
                    user.company_id != self.env.ref("base.main_company")
                    or user.company_ids != companies
                )
            )
        ):
            raise AccessError(_(
                "The TruCalc internal user is not configured for this controlled action."
            ))
        return user

    @api.private
    def _trucalc_edit_internal_identity(self, name, phone=False):
        self.ensure_one()
        actor = self.env["res.users"]._trucalc_require_internal_administrator()
        target = self._trucalc_assert_managed_internal_user()
        target = target._trucalc_lock_target()._trucalc_assert_managed_internal_user()
        clean_name = " ".join((name or "").split())
        if not clean_name:
            raise ValidationError(_("TruCalc User Name is required."))
        clean_phone = self._trucalc_format_internal_phone(phone)
        prior = {"name": target.name, "phone": target.phone or False}
        if self._trucalc_format_internal_phone(prior["phone"]) == clean_phone:
            clean_phone = prior["phone"]
        updated = {"name": clean_name, "phone": clean_phone}
        changes = {
            field_name: {"old": prior[field_name], "new": updated[field_name]}
            for field_name in updated
            if prior[field_name] != updated[field_name]
        }
        if not changes:
            return False
        role = target._trucalc_internal_role_key()
        reviewer = bool(target._trucalc_persona_membership()["reviewer"])
        with self.env.cr.savepoint():
            target.write(updated)
            target.invalidate_recordset()
            target = target._trucalc_assert_managed_internal_user()
            if target.name != clean_name or (target.phone or False) != clean_phone:
                raise ValidationError(_(
                    "The TruCalc user identity update did not complete safely."
                ))
            self.env["trucalc.internal.user.admin.audit"]._trucalc_log(
                "identity_updated", actor, target,
                prior_role=role, new_role=role,
                prior_reviewer=reviewer, new_reviewer=reviewer,
                prior_active=True, new_active=True,
                metadata={
                    "changed_fields": sorted(changes),
                    "changes": changes,
                },
            )
        return True

    @api.private
    def _trucalc_change_internal_email(self, login):
        self.ensure_one()
        actor = self.env["res.users"]._trucalc_require_internal_administrator()
        target = self._trucalc_assert_managed_internal_user()
        normalized = self._trucalc_normalize_internal_login(login)
        old_normalized = self._trucalc_normalize_internal_login(target.login)
        self._trucalc_advisory_lock(
            "identity:%s" % old_normalized,
            "identity:%s" % normalized,
        )
        target = target._trucalc_lock_target()._trucalc_assert_managed_internal_user()
        old_login = target.login
        old_email = target.email or False
        if (
            tools.email_normalize(old_login or "") == normalized
            and tools.email_normalize(old_email or "") == normalized
        ):
            raise ValidationError(_(
                "The TruCalc user already uses this email address."
            ))
        user_id = target.id
        partner_id = target.partner_id.id
        account_state = target._trucalc_internal_account_state()
        outstanding_link = bool(target.partner_id.signup_type)
        role = target._trucalc_internal_role_key()
        reviewer = bool(target._trucalc_persona_membership()["reviewer"])
        with self._trucalc_identity_savepoint():
            self._trucalc_assert_internal_email_available(normalized, target)
            target.with_context(
                no_reset_password=True,
                trucalc_suppress_security_update_mail=True,
            ).write({"login": normalized, "email": normalized})
            if outstanding_link:
                target.partner_id.sudo().signup_cancel()
            target.invalidate_recordset()
            target.partner_id.invalidate_recordset()
            target = target._trucalc_assert_managed_internal_user()
            if (
                target.id != user_id
                or target.partner_id.id != partner_id
                or target.login != normalized
                or target.email != normalized
                or (outstanding_link and target.partner_id.signup_type)
            ):
                raise ValidationError(_(
                    "The TruCalc user email update did not complete safely."
                ))
            self.env["trucalc.internal.user.admin.audit"]._trucalc_log(
                "email_updated", actor, target,
                prior_role=role, new_role=role,
                prior_reviewer=reviewer, new_reviewer=reviewer,
                prior_active=True, new_active=True,
                metadata={
                    "old_login": old_login,
                    "old_email": old_email,
                    "new_login": normalized,
                    "new_email": normalized,
                    "account_state": account_state,
                    "outstanding_account_link_invalidated": outstanding_link,
                },
            )
        return True

    @api.model
    @api.private
    def _trucalc_partner_is_internal_reusable(self, partner, normalized):
        partner.ensure_one()
        partner = partner.sudo().with_context(active_test=False)
        company_partners = self.env["res.company"].sudo().with_context(
            active_test=False
        ).search([("trucalc_is_bank", "=", True)]).mapped("partner_id")
        vendor_collision = self.env["trucalc.vendor"].sudo().with_context(
            active_test=False
        ).search([("email", "=ilike", normalized)]).filtered(
            lambda vendor: tools.email_normalize(vendor.email or "") == normalized
        )
        if (
            not partner.active or partner.user_ids
            or tools.email_normalize(partner.email or "") != normalized
            or partner in company_partners
            or partner.commercial_partner_id in company_partners
            or partner.company_id.trucalc_is_bank
            or vendor_collision
        ):
            raise self._trucalc_identity_collision()
        return partner

    @api.model
    @api.private
    def _trucalc_provision_internal_user(
        self, name, login, phone, role, reviewer=False,
    ):
        actor = self._trucalc_require_internal_administrator()
        normalized = self._trucalc_normalize_internal_login(login)
        self._trucalc_advisory_lock("identity:%s" % normalized)
        clean_name = " ".join((name or "").split())
        selected = self._trucalc_internal_role_map().get(role)
        if not clean_name or not selected:
            raise ValidationError(_("Name and one TruCalc internal role are required."))
        if role == "administrator":
            self._trucalc_lock_internal_admin_roster()
        partner, user = self._trucalc_find_internal_user_identity(normalized)
        if user:
            membership = user._trucalc_persona_membership()
            if (
                len(membership["internal"]) == 1
                and not membership["bank"] and not membership["vendor"]
                and not user.trucalc_bank_company_id and not user.trucalc_vendor_id
            ):
                if user.active:
                    raise ValidationError(_(
                        "This TruCalc internal user already exists. Use the controlled "
                        "TruCalc Users actions."
                    ))
                raise ValidationError(_(
                    "This TruCalc internal user is inactive. Use the controlled "
                    "Reactivate action."
                ))
            raise self._trucalc_identity_collision()
        reused_partner = bool(partner)
        if partner:
            partner = self._trucalc_partner_is_internal_reusable(partner, normalized)
        reviewer_group = self.env.ref("trucalc_orders.group_trucalc_reviewer")
        groups = selected | (reviewer_group if reviewer else self.env["res.groups"])
        companies = self._trucalc_internal_companies()
        main_company = self.env.ref("base.main_company")
        with self._trucalc_identity_savepoint():
            values = {
                "name": clean_name,
                "login": normalized,
                "email": normalized,
                "phone": self._trucalc_format_internal_phone(phone),
                "active": True,
                "share": False,
                "group_ids": [Command.set(groups.ids)],
                "trucalc_bank_company_id": False,
                "trucalc_vendor_id": False,
                "company_id": main_company.id,
                "company_ids": [Command.set(companies.ids)],
            }
            if partner:
                values["partner_id"] = partner.id
            user = self.sudo().with_context(no_reset_password=True).create(values)
            user.invalidate_recordset()
            user._trucalc_assert_managed_internal_user()
            if (
                user._trucalc_internal_role_key() != role
                or bool(user._trucalc_persona_membership()["reviewer"]) != bool(reviewer)
                or user.action_id.id != self.env.ref(
                    "trucalc_orders.action_trucalc_orders"
                ).id
            ):
                raise ValidationError(_(
                    "TruCalc internal user provisioning did not complete safely "
                    "(role=%(role)s, reviewer=%(reviewer)s, home_action=%(action)s).",
                    role=user._trucalc_internal_role_key(),
                    reviewer=bool(user._trucalc_persona_membership()["reviewer"]),
                    action=user.action_id.id,
                ))
            Audit = self.env["trucalc.internal.user.admin.audit"]
            Audit._trucalc_log(
                "user_provisioned", actor, user,
                new_role=role, new_reviewer=reviewer, new_active=True,
                reused_identity=reused_partner,
                metadata={"phone_provided": bool(phone)},
            )
            if reused_partner:
                Audit._trucalc_log(
                    "existing_partner_reused", actor, user,
                    new_role=role, new_reviewer=reviewer, new_active=True,
                    reused_identity=True,
                )
        return user

    @api.model
    @api.private
    def _trucalc_active_internal_administrators(self):
        admin = self.env.ref("trucalc_orders.group_trucalc_admin")
        candidates = self.sudo().search([
            ("active", "=", True), ("share", "=", False),
            ("group_ids", "in", admin.id),
        ])
        return candidates.filtered(lambda user: (
            user._trucalc_persona_membership()["internal"] == admin
            and not user._trucalc_persona_membership()["bank"]
            and not user._trucalc_persona_membership()["vendor"]
            and not user.trucalc_bank_company_id and not user.trucalc_vendor_id
        ))

    @api.private
    def _trucalc_change_internal_role(self, role):
        self.ensure_one()
        actor = self.env["res.users"]._trucalc_require_internal_administrator()
        self._trucalc_lock_internal_admin_roster()
        target = self._trucalc_assert_managed_internal_user()
        target = target._trucalc_lock_target()._trucalc_assert_managed_internal_user()
        selected = self._trucalc_internal_role_map().get(role)
        if not selected:
            raise ValidationError(_("Select one TruCalc internal role."))
        prior = target._trucalc_internal_role_key()
        if prior == role:
            raise ValidationError(_("The TruCalc internal user already has this role."))
        if target == actor and prior == "administrator" and role != "administrator":
            raise ValidationError(_("You cannot remove your own TruCalc Administrator role."))
        if (
            prior == "administrator" and role != "administrator"
            and len(self._trucalc_active_internal_administrators()) <= 1
        ):
            raise ValidationError(_(
                "TruCalc must retain at least one active Administrator."
            ))
        internal_roles = self.env["res.groups"].browse([
            group.id for group in self._trucalc_internal_role_map().values()
        ])
        direct = target.group_ids - internal_roles
        companies = self._trucalc_internal_companies()
        with self.env.cr.savepoint():
            target.write({
                "group_ids": [Command.set((direct | selected).ids)],
                "company_id": self.env.ref("base.main_company").id,
                "company_ids": [Command.set(companies.ids)],
            })
            target.invalidate_recordset()
            target._trucalc_assert_managed_internal_user()
            if (
                target._trucalc_internal_role_key() != role
                or target.action_id.id != self.env.ref(
                    "trucalc_orders.action_trucalc_orders"
                ).id
            ):
                raise ValidationError(_("The TruCalc role change did not complete safely."))
            self.env["trucalc.internal.user.admin.audit"]._trucalc_log(
                "role_changed", actor, target,
                prior_role=prior, new_role=role,
                prior_reviewer=bool(target._trucalc_persona_membership()["reviewer"]),
                new_reviewer=bool(target._trucalc_persona_membership()["reviewer"]),
                prior_active=True, new_active=True,
            )
        return True

    @api.private
    def _trucalc_active_review_assignment_count(self):
        self.ensure_one()
        return self.env["trucalc.order"].sudo().search_count([
            ("reviewer_user_id", "=", self.id),
            ("status", "in", ("reviewer_assigned", "under_review")),
        ])

    @api.private
    def _trucalc_set_internal_reviewer(self, enabled):
        self.ensure_one()
        actor = self.env["res.users"]._trucalc_require_internal_administrator()
        target = self._trucalc_assert_managed_internal_user()
        target = target._trucalc_lock_reviewer_roster()
        target = target._trucalc_lock_target()._trucalc_assert_managed_internal_user()
        reviewer_group = self.env.ref("trucalc_orders.group_trucalc_reviewer")
        prior = bool(target._trucalc_persona_membership()["reviewer"])
        enabled = bool(enabled)
        if prior == enabled:
            raise ValidationError(_(
                "The TruCalc user already has this Reviewer capability state."
            ))
        if not enabled and target._trucalc_active_review_assignment_count():
            raise ValidationError(_(
                "Reassign the user's active reviews before removing Reviewer capability."
            ))
        command = Command.link(reviewer_group.id) if enabled else Command.unlink(
            reviewer_group.id
        )
        with self.env.cr.savepoint():
            target.write({"group_ids": [command]})
            target.invalidate_recordset()
            target._trucalc_assert_managed_internal_user()
            if bool(target._trucalc_persona_membership()["reviewer"]) != enabled:
                raise ValidationError(_(
                    "The Reviewer capability change did not complete safely."
                ))
            self.env["trucalc.internal.user.admin.audit"]._trucalc_log(
                "reviewer_added" if enabled else "reviewer_removed",
                actor, target,
                prior_role=target._trucalc_internal_role_key(),
                new_role=target._trucalc_internal_role_key(),
                prior_reviewer=prior, new_reviewer=enabled,
                prior_active=True, new_active=True,
            )
        return True

    @api.private
    def _trucalc_open_activity_count(self):
        self.ensure_one()
        return self.env["mail.activity"].sudo().search_count([
            ("user_id", "=", self.id),
        ])

    @api.private
    def _trucalc_deactivate_internal_user(self, acknowledge_open_activities=False):
        self.ensure_one()
        actor = self.env["res.users"]._trucalc_require_internal_administrator()
        self._trucalc_lock_internal_admin_roster()
        target = self._trucalc_assert_managed_internal_user()
        target = target._trucalc_lock_reviewer_roster()
        target = target._trucalc_lock_target()._trucalc_assert_managed_internal_user()
        if target == actor:
            raise ValidationError(_("You cannot deactivate your own TruCalc account."))
        if (
            target._trucalc_internal_role_key() == "administrator"
            and len(self._trucalc_active_internal_administrators()) <= 1
        ):
            raise ValidationError(_(
                "TruCalc must retain at least one active Administrator."
            ))
        if target._trucalc_active_review_assignment_count():
            raise ValidationError(_(
                "Reassign the user's active reviews before deactivating the user."
            ))
        activity_count = target._trucalc_open_activity_count()
        if activity_count and not acknowledge_open_activities:
            raise ValidationError(_(
                "Acknowledge the user's open activities before deactivation."
            ))
        role = target._trucalc_internal_role_key()
        reviewer = bool(target._trucalc_persona_membership()["reviewer"])
        companies = target.company_ids
        groups = target.group_ids
        partner = target.partner_id
        with self.env.cr.savepoint():
            target.write({"active": False})
            target.invalidate_recordset()
            target._trucalc_assert_managed_internal_user(
                require_active=False, require_company_binding=True,
            )
            if (
                target.active or target.group_ids != groups
                or target.company_ids != companies or target.partner_id != partner
            ):
                raise ValidationError(_(
                    "TruCalc internal user deactivation did not complete safely."
                ))
            self.env["trucalc.internal.user.admin.audit"]._trucalc_log(
                "user_deactivated", actor, target,
                prior_role=role, new_role=role,
                prior_reviewer=reviewer, new_reviewer=reviewer,
                prior_active=True, new_active=False,
                metadata={
                    "open_activity_count": activity_count,
                    "open_activities_acknowledged": bool(activity_count),
                },
            )
        return True

    @api.private
    def _trucalc_reactivate_internal_user(self):
        self.ensure_one()
        actor = self.env["res.users"]._trucalc_require_internal_administrator()
        target = self._trucalc_assert_managed_internal_user(
            require_active=False, require_company_binding=False,
        )
        if target.active:
            raise ValidationError(_("The TruCalc internal user is already active."))
        normalized = self._trucalc_normalize_internal_login(target.login)
        self._trucalc_advisory_lock("identity:%s" % normalized)
        target = target._trucalc_lock_target()._trucalc_assert_managed_internal_user(
            require_active=False, require_company_binding=False,
        )
        partner, collision = self._trucalc_find_internal_user_identity(normalized)
        if collision != target or partner != target.partner_id:
            raise self._trucalc_identity_collision()
        role = target._trucalc_internal_role_key()
        reviewer = bool(target._trucalc_persona_membership()["reviewer"])
        if role == "administrator":
            self._trucalc_lock_internal_admin_roster()
            target = target._trucalc_lock_target()._trucalc_assert_managed_internal_user(
                require_active=False, require_company_binding=False,
            )
        companies = self._trucalc_internal_companies()
        main_company = self.env.ref("base.main_company")
        if (
            target.company_id != main_company
            or bool(target.company_ids - companies)
        ):
            raise self._trucalc_identity_collision()
        with self.env.cr.savepoint():
            target.write({
                "active": True,
                "share": False,
                "trucalc_bank_company_id": False,
                "trucalc_vendor_id": False,
                "company_id": main_company.id,
                "company_ids": [Command.set(companies.ids)],
            })
            target.invalidate_recordset()
            target._trucalc_assert_managed_internal_user()
            if target.action_id.id != self.env.ref(
                "trucalc_orders.action_trucalc_orders"
            ).id:
                raise ValidationError(_(
                    "TruCalc internal user reactivation did not complete safely."
                ))
            self.env["trucalc.internal.user.admin.audit"]._trucalc_log(
                "user_reactivated", actor, target,
                prior_role=role, new_role=role,
                prior_reviewer=reviewer, new_reviewer=reviewer,
                prior_active=False, new_active=True,
            )
        return True

    @api.private
    def _trucalc_internal_account_state(self):
        self.ensure_one()
        self._trucalc_assert_managed_internal_user(
            require_active=False, require_company_binding=False,
        )
        return self._trucalc_account_state_from_audit(
            "trucalc.internal.user.admin.audit",
            (
                "invitation_sent", "invitation_resent", "invitation_queued",
                "invitation_resend_queued", "invitation_failed",
                "invitation_resend_failed",
            ),
            ("password_reset_sent", "password_reset_queued", "password_reset_failed"),
        )

    @api.private
    def _trucalc_send_internal_account_email(self, action):
        self.ensure_one()
        actor = self.env["res.users"]._trucalc_require_internal_administrator()
        target = self._trucalc_assert_managed_internal_user()
        normalized = self._trucalc_normalize_internal_login(target.login)
        self._trucalc_advisory_lock("identity:%s" % normalized)
        target = target._trucalc_lock_target()._trucalc_assert_managed_internal_user()
        partner, collision = self._trucalc_find_internal_user_identity(normalized)
        if collision != target or partner != target.partner_id:
            raise self._trucalc_identity_collision()
        state = target._trucalc_internal_account_state()
        self._trucalc_assert_account_action(state, action)
        reset = action == "reset"
        resend = action == "resend_invite"
        template = self.env.ref(
            "trucalc_orders.mail_template_internal_user_password_reset"
            if reset else "trucalc_orders.mail_template_internal_user_invitation"
        )
        main_company = self.env.ref("base.main_company")
        if not main_company.email:
            raise UserError(_("The TruCalc sender email is not configured."))
        Audit = self.env["trucalc.internal.user.admin.audit"]
        try:
            with self.env.cr.savepoint():
                target.partner_id.sudo().signup_prepare(signup_type="%s:%s" % (
                    "reset" if reset else "signup", uuid.uuid4().hex,
                ))
                mail_id = template.sudo().with_context(
                    dbname=self.env.cr.dbname,
                    lang=target.lang or self.env.lang,
                    allowed_company_ids=[main_company.id],
                ).send_mail(
                    target.id, force_send=True, raise_exception=False,
                    email_values={
                        "auto_delete": False,
                        "email_from": main_company.email_formatted,
                        "email_to": target.email,
                        "recipient_ids": [],
                        "partner_ids": [],
                    },
                )
                if not mail_id:
                    raise UserError(_(
                        "The TruCalc account email could not be created."
                    ))
                mail = self.env["mail.mail"].sudo().browse(mail_id).exists()
                if not mail:
                    raise UserError(_(
                        "The TruCalc account email could not be retained for inspection."
                    ))
                target._trucalc_assert_managed_internal_user()
                metadata = self._trucalc_token_metadata(
                    "reset" if reset else "invitation", mail, template,
                    resend=resend,
                )
                outcome = metadata["delivery_outcome"]
                if reset:
                    event_type = "password_reset_%s" % outcome
                elif resend:
                    event_type = {
                        "sent": "invitation_resent",
                        "queued": "invitation_resend_queued",
                        "failed": "invitation_resend_failed",
                    }[outcome]
                else:
                    event_type = "invitation_%s" % outcome
                Audit._trucalc_log(
                    event_type,
                    actor, target,
                    prior_role=target._trucalc_internal_role_key(),
                    new_role=target._trucalc_internal_role_key(),
                    prior_reviewer=bool(
                        target._trucalc_persona_membership()["reviewer"]
                    ),
                    new_reviewer=bool(
                        target._trucalc_persona_membership()["reviewer"]
                    ),
                    prior_active=True, new_active=True,
                    mail=mail,
                    metadata=metadata,
                )
        except Exception as exc:
            if isinstance(exc, (AccessError, ValidationError, UserError)):
                raise
            raise UserError(_(
                "The TruCalc account email could not be sent."
            )) from exc
        return {
            "sent": mail.state == "sent", "queued": mail.state == "outgoing",
            "mail_id": mail.id, "state": mail.state,
        }

    @api.private
    def _trucalc_send_internal_invitation(self):
        return self._trucalc_send_internal_account_email("invite")

    @api.private
    def _trucalc_resend_internal_invitation(self):
        return self._trucalc_send_internal_account_email("resend_invite")

    @api.private
    def _trucalc_send_internal_password_reset(self):
        return self._trucalc_send_internal_account_email("reset")

    @api.model
    def _get_invalidation_fields(self):
        return super()._get_invalidation_fields() | {
            "trucalc_bank_company_id",
            "trucalc_vendor_id",
        }

    @api.model_create_multi
    def create(self, vals_list):
        if any(
            "trucalc_internal_order_list_preferences" in vals
            for vals in vals_list
        ) and not self.env.context.get(
            "trucalc_internal_order_preferences_write"
        ):
            raise AccessError(_(
                "Internal Order list preferences must use the controlled API."
            ))
        users = super().create(vals_list)
        users._trucalc_sync_home_action()
        return users

    def write(self, vals):
        if (
            "trucalc_internal_order_list_preferences" in vals
            and not self.env.context.get(
                "trucalc_internal_order_preferences_write"
            )
        ):
            raise AccessError(_(
                "Internal Order list preferences must use the controlled API."
            ))
        if self.env.context.get("trucalc_home_action_sync"):
            return super().write(vals)
        home_action = self.env.ref("trucalc_orders.action_trucalc_orders")
        previously_restricted = {
            user.id: user._trucalc_uses_orders_home_action()
            for user in self
        }
        previous_actions = {user.id: user.action_id for user in self}
        result = super().write(vals)
        self._trucalc_sync_home_action(
            previously_restricted=previously_restricted,
            previous_actions=previous_actions,
            explicit_action="action_id" in vals,
            home_action=home_action,
        )
        return result

    @api.private
    def _trucalc_is_restricted_internal(self):
        self.ensure_one()
        membership = self._trucalc_persona_membership()
        user = self.sudo()
        return bool(
            user.active
            and not user.share
            and membership["reviewer"]
            and not membership["internal"]
            and not membership["bank"]
            and not membership["vendor"]
            and self.env.ref("base.group_user") in user.all_group_ids
            and not user.trucalc_bank_company_id
            and not user.trucalc_vendor_id
        )

    @api.private
    def _trucalc_uses_orders_home_action(self):
        self.ensure_one()
        if self._trucalc_is_restricted_internal():
            return True
        membership = self._trucalc_persona_membership()
        user = self.sudo()
        return bool(
            user.active
            and not user.share
            and len(membership["internal"]) == 1
            and not membership["bank"]
            and not membership["vendor"]
            and self.env.ref("base.group_user") in user.all_group_ids
            and not user.trucalc_bank_company_id
            and not user.trucalc_vendor_id
        )

    @api.private
    def _trucalc_sync_home_action(
        self, previously_restricted=None, previous_actions=None,
        explicit_action=False, home_action=None,
    ):
        home_action = home_action or self.env.ref(
            "trucalc_orders.action_trucalc_orders"
        )
        previously_restricted = previously_restricted or {}
        previous_actions = previous_actions or {}
        for user in self:
            uses_orders_home = user._trucalc_uses_orders_home_action()
            if uses_orders_home and user.action_id.id != home_action.id:
                user.sudo().with_context(trucalc_home_action_sync=True).write({
                    "action_id": home_action.id,
                })
            elif (
                not uses_orders_home
                and previously_restricted.get(user.id)
                and not explicit_action
                and previous_actions.get(user.id).id == home_action.id
                and user.action_id.id == home_action.id
            ):
                user.sudo().with_context(trucalc_home_action_sync=True).write({
                    "action_id": False,
                })

    @api.model
    @api.private
    def _trucalc_sync_all_home_actions(self):
        users = self.sudo().with_context(active_test=False).search([]).filtered(
            lambda user: user._trucalc_uses_orders_home_action()
        )
        users._trucalc_sync_home_action()
        return True

    @api.model
    @api.private
    def _trucalc_persona_groups(self):
        return {
            "internal": self.env["res.groups"].browse([
                self.env.ref("trucalc_orders.group_trucalc_admin").id,
                self.env.ref("trucalc_orders.group_trucalc_operations").id,
            ]),
            "reviewer": self.env.ref("trucalc_orders.group_trucalc_reviewer"),
            "bank": self.env["res.groups"].browse([
                self.env.ref("trucalc_orders.group_bank_admin").id,
                self.env.ref("trucalc_orders.group_bank_requestor").id,
                self.env.ref("trucalc_orders.group_bank_view_only").id,
            ]),
            "vendor": self.env.ref("trucalc_orders.group_vendor_portal"),
        }

    @api.private
    def _trucalc_persona_membership(self):
        self.ensure_one()
        groups = self.sudo().all_group_ids
        persona_groups = self._trucalc_persona_groups()
        return {
            "internal": groups & persona_groups["internal"],
            "reviewer": groups & persona_groups["reviewer"],
            "bank": groups & persona_groups["bank"],
            "vendor": groups & persona_groups["vendor"],
        }

    @api.constrains(
        "group_ids", "trucalc_bank_company_id", "trucalc_vendor_id",
        "company_id", "company_ids",
    )
    def _check_trucalc_persona(self):
        for user in self:
            membership = user._trucalc_persona_membership()
            internal_family = bool(
                membership["internal"] or membership["reviewer"]
            )
            family_count = sum((
                internal_family,
                bool(membership["bank"]),
                bool(membership["vendor"]),
            ))
            user_sudo = user.sudo()
            bank_company = user_sudo.trucalc_bank_company_id
            vendor = user_sudo.trucalc_vendor_id
            effective_groups = user_sudo.all_group_ids
            portal_group = self.env.ref("base.group_portal")
            internal_group = self.env.ref("base.group_user")

            if bank_company and vendor:
                raise ValidationError(_(
                    "A TruCalc user cannot have both bank and vendor mappings."
                ))
            if family_count > 1:
                raise ValidationError(_(
                    "A user may belong to only one TruCalc persona family."
                ))
            if len(membership["internal"]) > 1:
                raise ValidationError(_(
                    "A user may have only one TruCalc Internal role."
                ))
            if membership["reviewer"] and len(membership["internal"]) != 1:
                raise ValidationError(_(
                    "TruCalc Reviewer authorization requires exactly one normal "
                    "TruCalc Internal role."
                ))
            if len(membership["bank"]) > 1:
                raise ValidationError(_(
                    "A user may have only one TruCalc Bank role."
                ))
            if internal_family and (bank_company or vendor):
                raise ValidationError(_(
                    "A TruCalc Internal user cannot have an external authorization mapping."
                ))
            if membership["bank"] and (not bank_company or vendor):
                raise ValidationError(_(
                    "A TruCalc Bank user requires one bank mapping and no vendor mapping."
                ))
            if bank_company and (
                not bank_company.trucalc_is_bank
                or bank_company == self.env.ref("base.main_company")
            ):
                raise ValidationError(_(
                    "A TruCalc Bank user must map to an authorized Bank company."
                ))
            if membership["bank"] and (
                internal_group in effective_groups
                or portal_group not in effective_groups
                or not user_sudo.share
            ):
                raise ValidationError(_(
                    "A TruCalc Bank user must be an external portal user."
                ))
            if membership["bank"] and (
                user_sudo.company_id != bank_company
                or user_sudo.company_ids != bank_company
            ):
                raise ValidationError(_(
                    "A TruCalc Bank user's primary and allowed company must be exactly the mapped Bank."
                ))
            if membership["vendor"] and (not vendor or bank_company):
                raise ValidationError(_(
                    "A TruCalc Vendor user requires one vendor mapping and no bank mapping."
                ))

    @api.private
    def _trucalc_has_bank_role(self):
        self.ensure_one()
        return bool(self._trucalc_persona_membership()["bank"])

    @api.private
    def _trucalc_has_external_role(self):
        self.ensure_one()
        membership = self._trucalc_persona_membership()
        return bool(membership["bank"] or membership["vendor"])

    @api.private
    def _trucalc_bank_identity(self):
        self.ensure_one()
        membership = self._trucalc_persona_membership()
        user = self.sudo()
        effective_groups = user.all_group_ids
        if (
            not user.active
            or len(membership["bank"]) != 1
            or membership["internal"]
            or membership["vendor"]
            or not user.trucalc_bank_company_id
            or not user.trucalc_bank_company_id.trucalc_is_bank
            or not user.trucalc_bank_company_id.trucalc_bank_active
            or user.trucalc_bank_company_id == self.env.ref("base.main_company")
            or user.trucalc_vendor_id
            or self.env.ref("base.group_user") in effective_groups
            or self.env.ref("base.group_portal") not in effective_groups
            or not user.share
            or user.company_id != user.trucalc_bank_company_id
            or user.company_ids != user.trucalc_bank_company_id
        ):
            raise AccessError(_("TruCalc bank authorization is not configured."))
        return user.trucalc_bank_company_id

    @api.private
    def _trucalc_vendor_identity(self):
        self.ensure_one()
        membership = self._trucalc_persona_membership()
        user = self.sudo()
        effective_groups = user.all_group_ids
        vendor = user.trucalc_vendor_id
        if (
            not user.active
            or len(membership["vendor"]) != 1
            or membership["internal"]
            or membership["reviewer"]
            or membership["bank"]
            or not vendor
            or not vendor.active
            or user.trucalc_bank_company_id
            or self.env.ref("base.group_user") in effective_groups
            or self.env.ref("base.group_portal") not in effective_groups
            or not user.share
        ):
            raise AccessError(_("TruCalc vendor authorization is not configured."))
        return vendor

    @api.private
    def _trucalc_reviewer_identity(self):
        self.ensure_one()
        membership = self._trucalc_persona_membership()
        user = self.sudo()
        if (
            not user.active
            or user.share
            or membership["bank"]
            or membership["vendor"]
            or len(membership["internal"]) != 1
            or not membership["reviewer"]
            or self.env.ref("base.group_user") not in user.all_group_ids
            or user.trucalc_bank_company_id
            or user.trucalc_vendor_id
        ):
            raise ValidationError(_(
                "The assigned Reviewer user must be an active internal TruCalc "
                "Reviewer."
            ))
        return user

    @api.private
    def _trucalc_provision_vendor_portal(self, vendor, actor):
        self.ensure_one()
        vendor.ensure_one()
        actor.ensure_one()

        if actor != self.env.user or not actor.has_group(
            "trucalc_orders.group_trucalc_admin"
        ):
            raise AccessError(_("Only TruCalc Administrators may provision vendor users."))

        target = self.sudo().exists()
        selected_vendor = vendor.sudo().exists()
        if not target or not selected_vendor or not selected_vendor.active:
            raise ValidationError(_("The portal user and an active vendor are required."))

        groups = target.all_group_ids
        persona = target._trucalc_persona_membership()
        portal_group = self.env.ref("base.group_portal")
        internal_group = self.env.ref("base.group_user")
        vendor_group = self.env.ref("trucalc_orders.group_vendor_portal")
        if (
            not target.active
            or not target.share
            or portal_group not in groups
            or internal_group in groups
            or persona["internal"]
            or persona["bank"]
            or persona["vendor"]
            or target.trucalc_bank_company_id
            or target.trucalc_vendor_id
            or vendor_group in groups
        ):
            raise ValidationError(_("The selected user is not eligible for vendor provisioning."))

        target.write({
            "trucalc_vendor_id": selected_vendor.id,
            "group_ids": [Command.link(vendor_group.id)],
        })
        target.invalidate_recordset(["group_ids", "trucalc_vendor_id"])
        if (
            target.trucalc_vendor_id != selected_vendor
            or not target.has_group("trucalc_orders.group_vendor_portal")
            or target.has_group("base.group_user")
        ):
            raise ValidationError(_("Vendor persona provisioning did not complete safely."))

        _logger.info(
            "TruCalc vendor portal provisioning succeeded: db=%s actor_id=%s "
            "actor_login=%s target_user_id=%s target_login=%s vendor_id=%s vendor_name=%s",
            self.env.cr.dbname,
            actor.id,
            actor.login,
            target.id,
            target.login,
            selected_vendor.id,
            selected_vendor.name,
        )
        return True
