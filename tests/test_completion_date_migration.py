import importlib.util
from pathlib import Path

from odoo import fields
from odoo.tests import TransactionCase, tagged


ROOT = Path(__file__).resolve().parents[1]


def _load_migration(stage):
    path = ROOT / "migrations" / "1.56" / (stage + "-migrate.py")
    spec = importlib.util.spec_from_file_location(
        "trucalc_completion_date_%s" % stage.replace("-", "_"), path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PRE = _load_migration("pre")
POST = _load_migration("post")


@tagged("post_install", "-at_install", "trucalc_completion_date_migration")
class TestCompletionDateMigration(TransactionCase):
    def _order(self, status="new"):
        order = self.env["trucalc.order"].with_context(
            trucalc_internal_draft_intake=True
        ).create({
            "borrower": "Completion migration",
            "property_address": "1 Historical Way",
            "company_id": self.env.company.id,
            "service_type": "evaluation",
            "due_date": fields.Date.to_date("2027-01-15"),
        })
        if status != order.status:
            self.env.cr.execute(
                "UPDATE trucalc_order SET status = %s WHERE id = %s",
                (status, order.id),
            )
            order.invalidate_recordset(["status"])
        return order

    def _completion_event(self, order, event_at, **overrides):
        values = {
            "order_id": order.id,
            "stable_order_id": order.id,
            "company_id": order.company_id.id,
            "event_type": "order_completed",
            "from_status": "under_review",
            "to_status": "completed",
            "actor_id": self.env.user.id,
            "event_at": event_at,
            "create_uid": self.env.user.id,
            "write_uid": self.env.user.id,
            "create_date": fields.Datetime.now(),
            "write_date": fields.Datetime.now(),
        }
        values.update(overrides)
        columns = list(values)
        self.env.cr.execute(
            "INSERT INTO trucalc_order_lifecycle_event (%s) VALUES (%s)"
            % (", ".join(columns), ", ".join(["%s"] * len(columns))),
            [values[column] for column in columns],
        )

    def test_backfill_is_exact_preserving_and_idempotent(self):
        event_at = fields.Datetime.to_datetime("2026-12-31 23:30:45")
        completed = self._order("completed")
        incomplete = self._order("under_review")
        self._completion_event(completed, event_at)
        completed._controlled_lifecycle_write({"completed_at": False})
        protected_before = PRE._protected_state(self.env.cr)

        PRE.migrate(self.env.cr, "1.55")
        POST.migrate(self.env.cr, "1.55")
        self.env.invalidate_all()
        self.assertEqual(completed.completed_at, event_at)
        self.assertFalse(incomplete.completed_at)
        self.assertEqual(POST._protected_state(self.env.cr), protected_before)

        PRE.migrate(self.env.cr, "1.55")
        POST.migrate(self.env.cr, "1.55")
        self.env.invalidate_all()
        self.assertEqual(completed.completed_at, event_at)

    def test_missing_completion_event_aborts_without_context(self):
        self._order("completed")
        with self.assertRaisesRegex(RuntimeError, "missing one authoritative"):
            PRE.migrate(self.env.cr, "1.55")
        self.env.cr.execute("SELECT to_regclass(%s)", (PRE.CONTEXT_TABLE,))
        self.assertFalse(self.env.cr.fetchone()[0])

    def test_malformed_completion_event_aborts(self):
        completed = self._order("completed")
        self._completion_event(completed, fields.Datetime.now(), from_status="new")
        with self.assertRaisesRegex(RuntimeError, "missing one authoritative"):
            PRE.migrate(self.env.cr, "1.55")

    def test_completion_event_on_incomplete_order_aborts(self):
        incomplete = self._order("under_review")
        self._completion_event(incomplete, fields.Datetime.now())
        with self.assertRaisesRegex(RuntimeError, "incomplete Order"):
            PRE.migrate(self.env.cr, "1.55")
