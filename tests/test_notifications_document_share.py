import base64
from datetime import timedelta

from odoo import fields, tools
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from ._notification_test_base import NotificationTestCase
from ..models.notification_delivery import DOCUMENT_SHARE_NOTIFICATION_TYPE


@tagged("post_install", "-at_install", "trucalc_notifications")
class TestDocumentShareNotification(NotificationTestCase):
    def _submitted_order(self):
        values = self._bank_values()
        order = self.env["trucalc.order"].with_user(
            self.requestor
        )._create_bank_draft(values, self.requestor)
        self.env["trucalc.order"].with_user(self.requestor)._send_bank_draft(
            order, values, self.requestor,
        )
        return order

    def _document(self, order, filename="Synthetic Supporting.pdf"):
        tag = self.env["trucalc.document.tag"].with_user(self.admin).create({
            "name": "Synthetic Sharing Tag %s" % filename,
        })
        return self.env["trucalc.document"].with_user(self.admin).create({
            "order_id": order.id,
            "tag_id": tag.id,
            "filename": filename,
            "attachment": base64.b64encode(b"synthetic supporting document"),
        })

    def _deliveries(self, document):
        return self.env["trucalc.notification.delivery"].sudo().search([
            ("notification_type", "=", DOCUMENT_SHARE_NOTIFICATION_TYPE),
            ("document_event_id.document_id", "=", document.id),
        ], order="id")

    def test_disabled_default_transition_deduplication_and_reshare(self):
        document = self._document(self._submitted_order())
        document.with_user(self.ops).write({"visible_to_bank": True})
        self.assertFalse(self._deliveries(document))
        document.with_user(self.ops).write({"visible_to_bank": False})

        self._enable_document_share_capture()
        document.with_user(self.ops).write({"visible_after_engagement": True})
        self.assertFalse(self._deliveries(document))
        document.with_user(self.ops).write({"visible_to_bank": True})
        first = self._deliveries(document)
        self.assertEqual(len(first), 1)
        self.assertEqual(first.state, "pending")
        self.assertEqual(first.recipient_user_id, self.requestor)
        self.assertEqual(first.audit_ids.audit_type, "enqueued")
        self.assertFalse(first.document_event_id.prior_visible_to_bank)
        self.assertTrue(first.document_event_id.new_visible_to_bank)

        document.with_user(self.ops).write({"visible_to_bank": True})
        self.assertEqual(self._deliveries(document), first)
        document.with_user(self.ops).write({"visible_to_bank": False})
        self.assertEqual(self._deliveries(document), first)
        document.with_user(self.ops).write({"visible_to_bank": True})
        self.assertEqual(len(self._deliveries(document)), 2)

    def test_rollback_revocation_and_stale_episode_suppression(self):
        document = self._document(self._submitted_order(), "Rollback Supporting.pdf")
        self._enable_document_share_capture()
        event_count = len(document.event_ids)
        try:
            with self.env.cr.savepoint():
                document.with_user(self.ops).write({"visible_to_bank": True})
                raise ValidationError("force rollback")
        except ValidationError:
            pass
        document.invalidate_recordset()
        self.assertFalse(document.visible_to_bank)
        self.assertEqual(len(document.event_ids), event_count)
        self.assertFalse(self._deliveries(document))

        document.with_user(self.ops).write({"visible_to_bank": True})
        first = self._deliveries(document)
        document.with_user(self.ops).write({"visible_to_bank": False})
        claimed = self.env["trucalc.notification.delivery"]._claim_next_due()
        self.assertEqual(claimed, first)
        self.assertFalse(claimed._prepare_attempt())
        self.assertEqual(first.state, "skipped_ineligible")
        self.assertEqual(first.failure_category, "document_visibility_revoked")

        document.with_user(self.ops).write({"visible_to_bank": True})
        second = self._deliveries(document)[-1]
        document.with_user(self.ops).write({"visible_to_bank": False})
        document.with_user(self.ops).write({"visible_to_bank": True})
        latest = self._deliveries(document)[-1]
        second._controlled_write({
            "next_attempt_at": fields.Datetime.now() - timedelta(seconds=1),
        })
        claimed = self.env["trucalc.notification.delivery"]._claim_next_due()
        self.assertEqual(claimed, second)
        self.assertFalse(claimed._prepare_attempt())
        self.assertEqual(second.failure_category, "share_episode_stale")
        self.assertEqual(latest.state, "pending")

    def test_safe_template_and_completion_registry_unchanged(self):
        document = self._document(self._submitted_order(), "Confidential Name.pdf")
        self._enable_document_share_capture()
        self._configure_rendering()
        document.with_user(self.ops).write({"visible_to_bank": True})
        delivery = self._deliveries(document)
        claimed = self.env["trucalc.notification.delivery"]._claim_next_due()
        self.assertEqual(claimed, delivery)
        mail = claimed._prepare_attempt()
        self.assertEqual(
            mail.subject,
            "TruCalc — Supporting document available for %s"
            % document.order_id.order_number,
        )
        self.assertEqual(mail.email_to, self.requestor.email)
        self.assertFalse(mail.email_cc)
        self.assertFalse(mail.recipient_ids)
        self.assertFalse(mail.attachment_ids)
        body = tools.html2plaintext(mail.body_html or "")
        self.assertIn(document.order_id.order_number, body)
        self.assertNotIn(document.filename, mail.body_html)
        self.assertNotIn(document.order_id.borrower, mail.body_html)
        self.assertNotIn(document.order_id.property_address, mail.body_html)
        registry = delivery._registry()
        self.assertIn("bank.order.completed.v1", registry)
        self.assertEqual(
            registry["bank.order.completed.v1"]["resolver"],
            "_resolve_bank_order_completed_v1",
        )
