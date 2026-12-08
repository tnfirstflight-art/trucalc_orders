from lxml import etree

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged

from ..models.res_users import (
    INTERNAL_ORDER_COLUMN_KEYS,
    INTERNAL_ORDER_DEFAULT_COLUMN_KEYS,
)


@tagged("post_install", "-at_install", "trucalc_internal_order_columns")
class TestInternalOrderColumns(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Users = cls.env["res.users"].with_context(no_reset_password=True)
        cls.admin_group = cls.env.ref("trucalc_orders.group_trucalc_admin")
        cls.operations_group = cls.env.ref(
            "trucalc_orders.group_trucalc_operations"
        )
        cls.reviewer_group = cls.env.ref("trucalc_orders.group_trucalc_reviewer")
        cls.portal_group = cls.env.ref("base.group_portal")
        cls.admin = cls._make_user("columns-admin", cls.admin_group)
        cls.operations = cls._make_user("columns-operations", cls.operations_group)
        cls.reviewer = cls._make_user(
            "columns-reviewer", cls.operations_group, cls.reviewer_group,
        )
        cls.portal = cls._make_user("columns-portal", cls.portal_group)

    @classmethod
    def _make_user(cls, login, *groups):
        return cls.Users.create({
            "name": login,
            "login": f"{login}@example.test",
            "email": f"{login}@example.test",
            "group_ids": [Command.set([group.id for group in groups])],
        })

    def _preferences(self, user):
        return self.env["res.users"].with_user(
            user
        ).trucalc_get_internal_order_list_preferences()

    def _update(self, user, revision, operation, **values):
        return self.env["res.users"].with_user(
            user
        ).trucalc_update_internal_order_list_preferences(
            revision, operation, **values,
        )

    def test_primary_view_has_exact_allowlisted_inventory_and_defaults(self):
        arch = etree.fromstring(self.env.ref(
            "trucalc_orders.view_trucalc_order_list"
        ).arch_db.encode())
        self.assertEqual(arch.get("js_class"), "trucalc_internal_order_list")
        fields = [
            node.get("name") for node in arch.xpath(
                "./field[not(@column_invisible='True')]"
            )
        ]
        self.assertEqual(fields, list(INTERNAL_ORDER_COLUMN_KEYS))
        self.assertFalse(arch.xpath(
            "./field[@name='engagement_action_required_reason']"
        ))
        self.assertFalse(arch.xpath("./field[@name='loan_amount']"))
        by_name = {node.get("name"): node for node in arch.xpath("./field")}
        self.assertIsNone(by_name["order_number"].get("optional"))
        for name in INTERNAL_ORDER_COLUMN_KEYS[1:]:
            expected = (
                "show" if name in INTERNAL_ORDER_DEFAULT_COLUMN_KEYS else "hide"
            )
            self.assertEqual(by_name[name].get("optional"), expected)
        self.assertEqual(by_name["zip_code"].get("string"), "ZIP")
        date_types = {
            "order_date": "date",
            "due_date": "date",
            "vendor_engaged_at": "datetime",
            "vendor_delivery_date": "date",
            "review_due_date": "date",
            "completed_at": "datetime",
        }
        for name, field_type in date_types.items():
            with self.subTest(date_field=name):
                self.assertEqual(
                    by_name[name].get("widget"),
                    "trucalc_internal_order_us_date",
                )
                self.assertEqual(
                    self.env["trucalc.order"]._fields[name].type,
                    field_type,
                )

    def test_defaults_visibility_widths_and_resets_are_revisioned(self):
        initial = self._preferences(self.admin)
        self.assertEqual(initial["revision"], 0)
        self.assertFalse(initial["initialized"])
        self.assertEqual(initial["columns"], list(INTERNAL_ORDER_DEFAULT_COLUMN_KEYS))
        self.assertEqual(initial["order"], list(INTERNAL_ORDER_COLUMN_KEYS))
        self.assertIn("loan_purpose", initial["allowed_columns"])
        self.assertNotIn("loan_purpose", initial["columns"])

        visible = self._update(
            self.admin,
            0,
            "save_visibility",
            columns=["order_number", "company_id", "county", "loan_purpose"],
        )["preferences"]
        self.assertEqual(visible["revision"], 1)
        self.assertEqual(
            visible["columns"], ["order_number", "company_id", "county", "loan_purpose"]
        )

        sized = self._update(
            self.admin,
            1,
            "save_widths",
            widths={"order_number": 211.4, "county": 330, "loan_purpose": 190},
        )["preferences"]
        self.assertEqual(sized["revision"], 2)
        self.assertEqual(sized["widths"], {"order_number": 211, "county": 330, "loan_purpose": 190})
        self.assertEqual(sized["columns"], visible["columns"])
        self.assertEqual(sized["order"], list(INTERNAL_ORDER_COLUMN_KEYS))

        reset = self._update(
            self.admin, 2, "reset_widths"
        )["preferences"]
        self.assertEqual(reset["revision"], 3)
        self.assertFalse(reset["widths"])
        self.assertEqual(reset["columns"], visible["columns"])

        reordered = list(INTERNAL_ORDER_COLUMN_KEYS)
        reordered.remove("county")
        reordered.insert(1, "county")
        reordered.remove("loan_purpose")
        reordered.insert(2, "loan_purpose")
        ordered = self._update(
            self.admin, 3, "save_order", order=reordered,
        )["preferences"]
        self.assertEqual(ordered["revision"], 4)
        self.assertEqual(ordered["order"], reordered)
        self.assertEqual(
            ordered["columns"], ["order_number", "county", "loan_purpose", "company_id"]
        )
        self.assertFalse(ordered["widths"])

        order_reset = self._update(
            self.admin, 4, "reset_order",
        )["preferences"]
        self.assertEqual(order_reset["revision"], 5)
        self.assertEqual(order_reset["order"], list(INTERNAL_ORDER_COLUMN_KEYS))
        self.assertEqual(
            order_reset["columns"], ["order_number", "company_id", "county", "loan_purpose"]
        )
        self.assertFalse(order_reset["widths"])

        restored = self._update(
            self.admin, 5, "restore_defaults"
        )["preferences"]
        self.assertEqual(restored["revision"], 6)
        self.assertEqual(
            restored["columns"], list(INTERNAL_ORDER_DEFAULT_COLUMN_KEYS)
        )
        self.assertEqual(restored["order"], list(INTERNAL_ORDER_COLUMN_KEYS))
        self.assertFalse(restored["widths"])

    def test_date_columns_keep_native_values_sorting_and_filters(self):
        Order = self.env["trucalc.order"].with_user(self.admin)
        earlier = Order.create({
            "borrower": "Columns Date Earlier",
            "property_address": "1 Native Date Way",
            "company_id": self.env.company.id,
            "service_type": "evaluation",
            "due_date": fields.Date.to_date("2026-12-15"),
        })
        later = Order.create({
            "borrower": "Columns Date Later",
            "property_address": "2 Native Date Way",
            "company_id": self.env.company.id,
            "service_type": "evaluation",
            "due_date": fields.Date.to_date("2027-01-03"),
        })
        later._controlled_lifecycle_write({
            "vendor_engaged_at": fields.Datetime.to_datetime(
                "2027-01-01 00:30:00"
            ),
        })
        earlier._controlled_lifecycle_write({
            "completed_at": fields.Datetime.to_datetime(
                "2026-12-31 23:30:00"
            ),
        })
        later._controlled_lifecycle_write({
            "completed_at": fields.Datetime.to_datetime(
                "2027-01-01 00:30:00"
            ),
        })
        domain = [("id", "in", (earlier.id, later.id))]
        self.assertEqual(
            Order.search(domain, order="due_date asc").ids,
            [earlier.id, later.id],
        )
        self.assertEqual(
            Order.search(domain, order="due_date desc").ids,
            [later.id, earlier.id],
        )
        self.assertEqual(
            Order.search(domain + [("due_date", ">=", "2027-01-01")]),
            later,
        )
        self.assertEqual(later.due_date, fields.Date.to_date("2027-01-03"))
        self.assertEqual(
            later.vendor_engaged_at,
            fields.Datetime.to_datetime("2027-01-01 00:30:00"),
        )
        self.assertEqual(
            Order.search(domain, order="completed_at asc").ids,
            [earlier.id, later.id],
        )
        self.assertEqual(
            Order.search(domain, order="completed_at desc").ids,
            [later.id, earlier.id],
        )
        self.assertEqual(
            Order.search(domain + [("completed_at", ">=", "2027-01-01")]),
            later,
        )

    def test_completed_at_inventory_position_defaults_and_preferences(self):
        self.assertEqual(len(INTERNAL_ORDER_COLUMN_KEYS), 23)
        self.assertEqual(INTERNAL_ORDER_COLUMN_KEYS[18], "completed_at")
        self.assertEqual(
            INTERNAL_ORDER_COLUMN_KEYS[17:20],
            ("review_due_date", "completed_at", "requestor_id"),
        )
        self.assertNotIn("completed_at", INTERNAL_ORDER_DEFAULT_COLUMN_KEYS)

        custom_order = list(INTERNAL_ORDER_COLUMN_KEYS)
        custom_order.remove("completed_at")
        custom_order.remove("review_due_date")
        custom_order.insert(3, "review_due_date")
        stored = {
            "revision": 4,
            "columns": ["order_number", "review_due_date", "county"],
            "order": custom_order,
            "widths": {"review_due_date": 222, "county": 311},
            "eligible": custom_order,
        }
        self.admin.sudo().with_context(
            trucalc_internal_order_preferences_write=True
        ).write({"trucalc_internal_order_list_preferences": stored})
        payload = self._preferences(self.admin)
        completed_index = payload["order"].index("completed_at")
        last_existing_date = max(
            (
                (custom_order.index(key), key)
                for key in (
                    "order_date", "due_date", "vendor_engaged_at",
                    "vendor_delivery_date", "review_due_date",
                )
            ),
        )[1]
        self.assertEqual(
            payload["order"][completed_index - 1], last_existing_date,
        )
        self.assertNotIn("completed_at", payload["columns"])
        self.assertEqual(
            payload["widths"], {"review_due_date": 222, "county": 311},
        )
        self.assertEqual(
            [key for key in payload["order"] if key != "completed_at"],
            custom_order,
        )

    def test_compare_and_swap_returns_authoritative_preferences(self):
        saved = self._update(
            self.operations,
            0,
            "save_visibility",
            columns=["order_number", "borrower"],
        )
        self.assertTrue(saved["ok"])
        conflict = self._update(
            self.operations,
            0,
            "save_widths",
            widths={"order_number": 240},
        )
        self.assertFalse(conflict["ok"])
        self.assertTrue(conflict["conflict"])
        self.assertEqual(conflict["preferences"]["revision"], 1)
        self.assertEqual(
            conflict["preferences"]["columns"], ["order_number", "borrower"]
        )
        self.assertFalse(conflict["preferences"]["widths"])
        self.assertEqual(
            conflict["preferences"]["order"], list(INTERNAL_ORDER_COLUMN_KEYS)
        )

    def test_width_order_and_visibility_resets_are_independent(self):
        visible = self._update(
            self.admin, 0, "save_visibility",
            columns=["order_number", "company_id", "county"],
        )["preferences"]
        sized = self._update(
            self.admin, 1, "save_widths",
            widths={"company_id": 280, "county": 340},
        )["preferences"]
        custom_order = list(INTERNAL_ORDER_COLUMN_KEYS)
        custom_order.remove("county")
        custom_order.insert(1, "county")
        ordered = self._update(
            self.admin, 2, "save_order", order=custom_order,
        )["preferences"]
        self.assertEqual(ordered["widths"], sized["widths"])
        self.assertEqual(
            ordered["columns"], ["order_number", "county", "company_id"]
        )

        order_reset = self._update(
            self.admin, 3, "reset_order",
        )["preferences"]
        self.assertEqual(order_reset["columns"], visible["columns"])
        self.assertEqual(order_reset["widths"], sized["widths"])

        ordered_again = self._update(
            self.admin, 4, "save_order", order=custom_order,
        )["preferences"]
        width_reset = self._update(
            self.admin, 5, "reset_widths",
        )["preferences"]
        self.assertEqual(width_reset["order"], ordered_again["order"])
        self.assertEqual(width_reset["columns"], ordered_again["columns"])
        self.assertFalse(width_reset["widths"])

        restored = self._update(
            self.admin, 6, "restore_defaults",
        )["preferences"]
        self.assertEqual(restored["order"], list(INTERNAL_ORDER_COLUMN_KEYS))
        self.assertEqual(
            restored["columns"], list(INTERNAL_ORDER_DEFAULT_COLUMN_KEYS)
        )
        self.assertFalse(restored["widths"])

    def test_legacy_preferences_gain_order_without_passive_write(self):
        legacy = {
            "revision": 7,
            "columns": ["order_number", "county", "company_id"],
            "widths": {"county": 321},
            "eligible": [
                key for key in (
                    "order_number", "company_id", "borrower", "property_address",
                    "service_type", "due_date", "status", "assigned_vendor_id",
                    "requestor_id", "loan_number", "current_agreed_fee",
                    "reviewer_user_id", "city", "state", "county", "order_date",
                    "vendor_engaged_at", "vendor_delivery_date", "review_due_date",
                    "property_type",
                )
            ],
        }
        self.admin.sudo().with_context(
            trucalc_internal_order_preferences_write=True
        ).write({"trucalc_internal_order_list_preferences": legacy})
        payload = self._preferences(self.admin)
        self.assertEqual(payload["revision"], 7)
        self.assertEqual(payload["order"], list(INTERNAL_ORDER_COLUMN_KEYS))
        self.assertEqual(
            payload["columns"], ["order_number", "company_id", "county"]
        )
        self.assertNotIn("zip_code", payload["columns"])
        self.assertEqual(payload["widths"], {"county": 321})
        self.assertNotIn(
            "order",
            self.admin.sudo().trucalc_internal_order_list_preferences,
        )

    def test_reviewer_capability_gain_does_not_auto_select_columns(self):
        initial = self._preferences(self.operations)
        self.assertIn("vendor_engaged_at", initial["allowed_columns"])
        self.assertIn("review_due_date", initial["allowed_columns"])
        saved = self._update(
            self.operations,
            0,
            "save_visibility",
            columns=["order_number", "review_due_date"],
        )["preferences"]
        self.operations.sudo().write({
            "group_ids": [Command.link(self.reviewer_group.id)]
        })
        gained = self._preferences(self.operations)
        self.assertEqual(gained["columns"], saved["columns"])
        self.assertEqual(gained["order"], saved["order"])

    def test_invalid_payloads_and_external_accounts_are_rejected(self):
        invalid = (
            ("save_visibility", {"columns": ["company_id"]}),
            ("save_visibility", {"columns": ["order_number", "order_number"]}),
            ("save_visibility", {"columns": ["order_number", "loan_amount"]}),
            ("save_widths", {"widths": {"order_number": True}}),
            ("save_widths", {"widths": {"order_number": float("nan")}}),
            ("save_widths", {"widths": {"order_number": float("inf")}}),
            ("save_widths", {"widths": {"order_number": 79}}),
            ("save_widths", {"widths": {"loan_amount": 200}}),
            ("save_order", {"order": list(INTERNAL_ORDER_COLUMN_KEYS[1:])}),
            ("save_order", {"order": list(INTERNAL_ORDER_COLUMN_KEYS) + ["city"]}),
            ("save_order", {"order": ["order_number", "loan_amount"]}),
        )
        for operation, values in invalid:
            with self.subTest(operation=operation, values=values):
                with self.assertRaises(ValidationError):
                    self._update(self.admin, 0, operation, **values)
        with self.assertRaises(ValidationError):
            self._update(self.admin, True, "reset_widths")
        with self.assertRaises(ValidationError):
            self._update(self.admin, 0, "unknown")
        with self.assertRaises(AccessError):
            self._preferences(self.portal)

    def test_direct_preference_field_is_not_exposed_to_internal_roles(self):
        model = self.env["res.users"].with_user(self.operations)
        with self.assertRaises(AccessError):
            model.browse(self.operations.id).read([
                "trucalc_internal_order_list_preferences"
            ])
        with self.assertRaises(AccessError):
            model.browse(self.operations.id).write({
                "trucalc_internal_order_list_preferences": {
                    "revision": 1,
                    "columns": ["order_number"],
                    "order": list(INTERNAL_ORDER_COLUMN_KEYS),
                    "widths": {},
                    "eligible": list(INTERNAL_ORDER_COLUMN_KEYS),
                }
            })
        system_admin = self.env.ref("base.user_admin")
        with self.assertRaises(AccessError):
            self.env["res.users"].with_user(system_admin).browse(
                self.operations.id
            ).read(["trucalc_internal_order_list_preferences"])
