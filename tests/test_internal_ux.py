from ast import literal_eval
import base64
from datetime import timedelta
import json
from pathlib import Path
from unittest.mock import patch

from lxml import etree

from odoo import Command, fields
from odoo.exceptions import AccessError
from odoo.fields import Domain
from odoo.tests import HttpCase, TransactionCase, tagged
from odoo.tools.safe_eval import safe_eval

from ..models.fee_change_request import FeeChangeRequest
from ..models.ir_ui_menu import IrUiMenu


@tagged("post_install", "-at_install", "trucalc_internal_ux")
class TestInternalUXPassA(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.admin = cls._user("admin", ["group_trucalc_admin"])
        cls.ops = cls._user("ops", ["group_trucalc_operations"])
        cls.admin_reviewer = cls._user(
            "admin-reviewer",
            ["group_trucalc_admin", "group_trucalc_reviewer"],
        )
        cls.ops_reviewer = cls._user(
            "ops-reviewer",
            ["group_trucalc_operations", "group_trucalc_reviewer"],
        )

    @classmethod
    def _user(cls, suffix, group_names):
        return cls.env["res.users"].with_context(no_reset_password=True).create({
            "name": "Internal UX %s" % suffix,
            "login": "internal-ux-%s@example.test" % suffix,
            "email": "internal-ux-%s@example.test" % suffix,
            "company_id": cls.company.id,
            "company_ids": [Command.set(cls.company.ids)],
            "group_ids": [Command.set([
                cls.env.ref("trucalc_orders.%s" % name).id
                for name in group_names
            ])],
        })

    def _order(self, label, status="new", due_date=None):
        order = self.env["trucalc.order"].with_user(self.admin).create({
            "borrower": "Internal UX %s" % label,
            "property_address": "%s UX Way" % label,
            "company_id": self.company.id,
            "service_type": "evaluation",
            "due_date": due_date or fields.Date.add(fields.Date.today(), days=14),
        })
        if status != "new":
            order._controlled_lifecycle_write({"status": status})
        return order

    def _search_arch(self):
        return etree.fromstring(self.env.ref(
            "trucalc_orders.view_trucalc_order_search"
        ).arch_db.encode())

    def _filter_domain(self, name):
        node = self._search_arch().xpath(
            "./filter[@name='%s']" % name
        )[0]
        return safe_eval(node.get("domain"), {
            "context_today": fields.Date.today,
        })

    def _launcher_ids(self):
        launcher_xmlids = {
                "Discuss": "mail.menu_root_discuss",
                "To-Do": "project_todo.menu_todo_todos",
                "Contacts": "contacts.menu_contacts",
                "Project": "project.menu_main_pm",
                "Apps": "base.menu_management",
                "Settings": "base.menu_administration",
                "TruCalc": "trucalc_orders.menu_trucalc_root",
        }
        return {
            label: menu.id
            for label, xmlid in launcher_xmlids.items()
            if (menu := self.env.ref(xmlid, raise_if_not_found=False))
        }

    def _launcher_user(self, suffix, role=None, reviewer=False):
        group_xmlids = [
            "base.group_system",
        ]
        if role:
            group_xmlids.append(
                "trucalc_orders.group_trucalc_%s" % role
            )
        if reviewer:
            group_xmlids.append("trucalc_orders.group_trucalc_reviewer")
        return self.env["res.users"].with_context(
            no_reset_password=True
        ).create({
            "name": "Internal UX launcher %s" % suffix,
            "login": "internal-ux-launcher-%s@example.test" % suffix,
            "email": "internal-ux-launcher-%s@example.test" % suffix,
            "company_id": self.company.id,
            "company_ids": [Command.set(self.company.ids)],
            "group_ids": [Command.set([
                self.env.ref(xmlid).id for xmlid in group_xmlids
            ])],
        })

    def _visible_launcher_labels(self, user):
        launcher_ids = self._launcher_ids()
        visible_ids = self.env["ir.ui.menu"].with_user(
            user
        )._visible_menu_ids(False)
        return {
            label for label, menu_id in launcher_ids.items()
            if menu_id in visible_ids
        }

    def _loaded_launcher_labels(self, user):
        launcher_ids = self._launcher_ids()
        loaded = self.env["ir.ui.menu"].with_user(user).load_menus(False)
        return {
            label for label, menu_id in launcher_ids.items()
            if menu_id in loaded
        }

    def test_navigation_hierarchy_labels_sequences_and_groups(self):
        root = self.env.ref("trucalc_orders.menu_trucalc_root")
        menus = {
            name: self.env.ref("trucalc_orders.%s" % name)
            for name in (
                "menu_trucalc_orders", "menu_unpaid_bank_invoices",
                "menu_trucalc_notification_deliveries",
                "menu_trucalc_draft_support", "menu_trucalc_vendors",
                "menu_trucalc_configuration", "menu_trucalc_banks",
                "menu_trucalc_internal_users",
                "menu_trucalc_service_areas", "menu_trucalc_negotiated_fees",
                "menu_trucalc_document_tags",
            )
        }
        self.assertEqual(
            [(menu.name, menu.sequence) for menu in root.child_id.sorted(
                lambda menu: (menu.sequence, menu.id)
            )],
            [
                ("Orders", 10), ("Unpaid Invoices", 15),
                ("Notification Deliveries", 20),
                ("Vendors", 30), ("Configuration", 90),
            ],
        )
        self.assertEqual(menus["menu_trucalc_draft_support"].parent_id, root)
        self.assertFalse(menus["menu_trucalc_draft_support"].active)
        self.assertEqual(
            menus["menu_trucalc_draft_support"].action,
            self.env.ref("trucalc_orders.action_trucalc_draft_support"),
        )
        self.assertEqual(
            [(menu.name, menu.sequence) for menu in menus[
                "menu_trucalc_configuration"
            ].child_id.sorted(lambda menu: (menu.sequence, menu.id))],
            [
                ("Banks", 10), ("TruCalc Users", 20),
                ("Service Areas", 30),
                ("Negotiated Fee Schedules", 40), ("Document Tags", 50),
            ],
        )
        self.assertEqual(
            self.env.ref("trucalc_orders.action_trucalc_negotiated_fees").name,
            "Negotiated Fee Schedules",
        )
        admin_group = self.env.ref("trucalc_orders.group_trucalc_admin")
        ops_group = self.env.ref("trucalc_orders.group_trucalc_operations")
        reviewer_group = self.env.ref("trucalc_orders.group_trucalc_reviewer")
        self.assertEqual(
            menus["menu_trucalc_vendors"].group_ids,
            admin_group | ops_group,
        )
        self.assertNotIn(reviewer_group, menus["menu_trucalc_vendors"].group_ids)
        self.assertEqual(
            menus["menu_trucalc_draft_support"].group_ids,
            admin_group,
        )

    def test_role_specific_root_menu_visibility(self):
        menu_ids = {
            name: self.env.ref("trucalc_orders.%s" % name).id
            for name in (
                "menu_trucalc_orders", "menu_unpaid_bank_invoices",
                "menu_trucalc_draft_support", "menu_trucalc_vendors",
                "menu_trucalc_configuration",
            )
        }
        for user in (self.admin, self.admin_reviewer):
            loaded = self.env["ir.ui.menu"].with_user(user).load_menus(False)
            for name in (
                "menu_trucalc_orders", "menu_unpaid_bank_invoices",
                "menu_trucalc_vendors", "menu_trucalc_configuration",
            ):
                self.assertIn(menu_ids[name], loaded)
            self.assertNotIn(menu_ids["menu_trucalc_draft_support"], loaded)
        for user in (self.ops, self.ops_reviewer):
            loaded = self.env["ir.ui.menu"].with_user(user).load_menus(False)
            for name in ("menu_trucalc_orders", "menu_unpaid_bank_invoices", "menu_trucalc_vendors"):
                self.assertIn(menu_ids[name], loaded)
            for name in ("menu_trucalc_draft_support", "menu_trucalc_configuration"):
                self.assertNotIn(menu_ids[name], loaded)

        reviewer_only = self.env["res.users"].with_context(
            no_reset_password=True
        ).create({
            "name": "Internal UX legacy reviewer-only",
            "login": "internal-ux-legacy-reviewer-only@example.test",
            "email": "internal-ux-legacy-reviewer-only@example.test",
            "company_id": self.company.id,
            "company_ids": [Command.set(self.company.ids)],
            "group_ids": [Command.set([
                self.env.ref("base.group_user").id,
            ])],
        })
        self.env.cr.execute(
            "INSERT INTO res_groups_users_rel (uid, gid) VALUES (%s, %s) "
            "ON CONFLICT DO NOTHING",
            (
                reviewer_only.id,
                self.env.ref("trucalc_orders.group_trucalc_reviewer").id,
            ),
        )
        self.env.invalidate_all()
        loaded = self.env["ir.ui.menu"].with_user(reviewer_only).load_menus(False)
        self.assertNotIn(menu_ids["menu_trucalc_vendors"], loaded)
        self.assertNotIn(menu_ids["menu_trucalc_configuration"], loaded)

    def test_app_launcher_visibility_by_trucalc_persona(self):
        admin = self._launcher_user("admin", "admin")
        operations = self._launcher_user("operations", "operations")
        admin_reviewer = self._launcher_user(
            "admin-reviewer", "admin", reviewer=True
        )
        operations_reviewer = self._launcher_user(
            "operations-reviewer", "operations", reviewer=True
        )
        available = set(self._launcher_ids())
        expected_admin = available.difference({"To-Do", "Contacts", "Project"})
        expected_operations = expected_admin.difference({"Apps", "Settings"})
        self.assertEqual(
            self._visible_launcher_labels(admin), expected_admin
        )
        self.assertEqual(self._loaded_launcher_labels(admin), expected_admin)
        self.assertEqual(
            self._visible_launcher_labels(admin_reviewer), expected_admin
        )
        self.assertEqual(
            self._loaded_launcher_labels(admin_reviewer), expected_admin
        )
        self.assertEqual(
            self._visible_launcher_labels(operations), expected_operations
        )
        self.assertEqual(
            self._loaded_launcher_labels(operations), expected_operations
        )
        self.assertEqual(
            self._visible_launcher_labels(operations_reviewer),
            expected_operations,
        )
        self.assertEqual(
            self._loaded_launcher_labels(operations_reviewer),
            expected_operations,
        )

        non_trucalc = self._launcher_user("non-trucalc")
        menu_model = self.env["ir.ui.menu"].with_user(non_trucalc)
        upstream_ids = super(IrUiMenu, menu_model)._visible_menu_ids(False)
        self.assertEqual(menu_model._visible_menu_ids(False), upstream_ids)
        upstream_labels = {
            label for label, menu_id in self._launcher_ids().items()
            if menu_id in upstream_ids
        }
        self.assertNotIn("TruCalc", upstream_labels)
        self.assertEqual(
            self._visible_launcher_labels(non_trucalc),
            upstream_labels,
        )
        self.assertEqual(
            self._loaded_launcher_labels(non_trucalc),
            upstream_labels,
        )

        reviewer_only = self.env["res.users"].with_context(
            no_reset_password=True
        ).create({
            "name": "Internal UX launcher reviewer-only",
            "login": "internal-ux-launcher-reviewer-only@example.test",
            "email": "internal-ux-launcher-reviewer-only@example.test",
            "company_id": self.company.id,
            "company_ids": [Command.set(self.company.ids)],
            "group_ids": [Command.set([
                self.env.ref("base.group_user").id,
            ])],
        })
        self.env.cr.execute(
            "INSERT INTO res_groups_users_rel (uid, gid) VALUES (%s, %s) "
            "ON CONFLICT DO NOTHING",
            (
                reviewer_only.id,
                self.env.ref("trucalc_orders.group_trucalc_reviewer").id,
            ),
        )
        self.env.invalidate_all()
        self.assertEqual(
            self._loaded_launcher_labels(reviewer_only), set()
        )

        malformed = self._launcher_user("malformed", "admin")
        self.env.cr.execute(
            "INSERT INTO res_groups_users_rel (uid, gid) VALUES (%s, %s) "
            "ON CONFLICT DO NOTHING",
            (
                malformed.id,
                self.env.ref("trucalc_orders.group_trucalc_operations").id,
            ),
        )
        self.env.invalidate_all()
        self.assertEqual(
            self._visible_launcher_labels(malformed),
            expected_operations,
        )

    def test_launcher_visibility_refreshes_after_internal_role_change(self):
        user = self._launcher_user("role-change", "admin", reviewer=True)
        available = set(self._launcher_ids())
        expected_admin = available.difference({"To-Do", "Contacts", "Project"})
        expected_operations = expected_admin.difference({"Apps", "Settings"})
        self.assertEqual(
            self._visible_launcher_labels(user),
            expected_admin,
        )
        self.assertEqual(
            self._loaded_launcher_labels(user),
            expected_admin,
        )
        user.write({
            "group_ids": [
                Command.unlink(
                    self.env.ref("trucalc_orders.group_trucalc_admin").id
                ),
                Command.link(
                    self.env.ref("trucalc_orders.group_trucalc_operations").id
                ),
            ],
        })
        self.assertEqual(
            self._visible_launcher_labels(user), expected_operations
        )
        self.assertEqual(
            self._loaded_launcher_labels(user), expected_operations
        )

    def test_default_queue_is_recoverable_and_due_date_first(self):
        action = self.env.ref("trucalc_orders.action_trucalc_orders")
        context = literal_eval(action.context)
        self.assertEqual(context["search_default_open_orders"], 1)
        base_domain = literal_eval(action.domain)
        open_domain = self._filter_domain("open_orders")
        expected_open = {
            "new", "accepted", "bid_requested", "assigned", "engaged",
            "report_received", "reviewer_assigned", "under_review",
        }
        self.assertEqual(set(open_domain[0][2]), expected_open)

        today = fields.Date.today()
        early = self._order("Early", "engaged", today + timedelta(days=1))
        later = self._order("Later", "new", today + timedelta(days=3))
        open_orders = {
            status: self._order(
                "Open %s" % status,
                status,
                today + timedelta(days=index + 4),
            )
            for index, status in enumerate(sorted(expected_open))
        }
        terminal = [
            self._order("Terminal %s" % status, status, today + timedelta(days=2))
            for status in ("completed", "cancelled", "declined")
        ]
        internal_draft = self.env["trucalc.order"].with_user(
            self.admin
        ).with_context(
            default_status="draft", trucalc_internal_draft_intake=True,
        ).create({})
        model = self.env["trucalc.order"].with_user(self.admin)
        queue = model.search(
            Domain.AND([base_domain, open_domain]),
            order="due_date asc, order_number asc",
        )
        self.assertLess(queue.ids.index(early.id), queue.ids.index(later.id))
        self.assertTrue(all(order in queue for order in open_orders.values()))
        self.assertFalse(any(order in queue for order in terminal))
        self.assertNotIn(internal_draft, queue)
        all_orders = model.search(base_domain)
        self.assertTrue(all(order in all_orders for order in terminal))
        self.assertIn(internal_draft, all_orders)
        completed = model.search(
            Domain.AND([base_domain, self._filter_domain("completed")])
        )
        self.assertIn(terminal[0], completed)
        self.assertNotIn(terminal[1], completed)
        self.assertNotIn(terminal[2], completed)

        list_arch = etree.fromstring(self.env.ref(
            "trucalc_orders.view_trucalc_order_list"
        ).arch_db.encode())
        self.assertEqual(
            list_arch.get("default_order"),
            "due_date asc, order_number asc",
        )

    def test_list_columns_attention_and_status_badge(self):
        arch = etree.fromstring(self.env.ref(
            "trucalc_orders.view_trucalc_order_list"
        ).arch_db.encode())
        fields_by_name = {
            node.get("name"): node for node in arch.xpath("./field")
        }
        default_fields = [
            node.get("name") for node in arch.xpath(
                "./field[not(@column_invisible='True') and not(@optional='hide')]"
            )
        ]
        self.assertEqual(default_fields, [
            "order_number", "company_id", "borrower", "property_address",
            "service_type", "due_date", "status",
        ])
        for name in (
            "assigned_vendor_id", "requestor_id", "loan_number",
            "current_agreed_fee", "reviewer_user_id", "city", "state", "zip_code",
            "county", "order_date", "vendor_engaged_at",
            "vendor_delivery_date", "review_due_date", "property_type",
        ):
            self.assertEqual(fields_by_name[name].get("optional"), "hide")
        self.assertNotIn("engagement_action_required_reason", fields_by_name)
        self.assertEqual(
            fields_by_name["order_number"].get("widget"),
            "trucalc_order_number_attention",
        )
        self.assertEqual(
            fields_by_name["requestor_id"].get("string"), "Requester"
        )
        self.assertEqual(fields_by_name["due_date"].get("string"), "Due Date")
        self.assertEqual(
            fields_by_name["status"].get("widget"),
            "trucalc_order_status_badge",
        )
        self.assertEqual(
            fields_by_name["internal_fee_change_outcome"].get(
                "column_invisible"
            ),
            "True",
        )
        self.assertNotIn("internal_fee_change_outcome", default_fields)
        addon_root = Path(__file__).resolve().parents[1]
        component = (
            addon_root / "static/src/js/order_status_badge_field.js"
        ).read_text()
        template = etree.parse(str(
            addon_root / "static/src/xml/order_status_badge_field.xml"
        ))
        self.assertIn('_t("Fee Change Approved")', component)
        self.assertIn('_t("Fee Change Declined")', component)
        self.assertIn('"text-bg-success"', component)
        self.assertIn('"text-bg-danger"', component)
        outcome = template.xpath(
            "//span[contains(concat(' ', normalize-space(@class), ' '), "
            "' o_trucalc_fee_change_outcome ')]"
        )
        self.assertEqual(len(outcome), 1)
        self.assertEqual(outcome[0].get("t-if"), "outcome")
        self.assertEqual(outcome[0].get("t-esc"), "outcomeLabel")
        for decoration in (
            "decoration-info", "decoration-warning",
            "decoration-success", "decoration-danger",
        ):
            self.assertTrue(fields_by_name["status"].get(decoration))
        self.assertEqual(
            fields_by_name["engagement_action_required_label"].get(
                "column_invisible"
            ),
            "True",
        )
        self.assertFalse(arch.xpath(
            "./field[@name='engagement_action_required_label' "
            "and not(@column_invisible='True')]"
        ))
        self.assertEqual(arch.get("class"), "o_trucalc_order_list")

    def test_orders_action_uses_scoped_twenty_record_limit(self):
        action = self.env.ref("trucalc_orders.action_trucalc_orders")
        support = self.env.ref("trucalc_orders.action_trucalc_draft_support")
        self.assertEqual(action.limit, 20)
        self.assertEqual(support.limit, 80)

        records = self.env["trucalc.order"].with_user(self.admin)
        created = records.create([{
            "borrower": "Pagination %02d" % index,
            "property_address": "%d Paging Way" % index,
            "company_id": self.company.id,
            "service_type": "evaluation",
            "due_date": fields.Date.add(fields.Date.today(), days=index + 1),
        } for index in range(21)])
        domain = [("id", "in", created.ids)]
        first_page = records.search(domain, order="due_date asc", limit=action.limit)
        second_page = records.search(
            domain, order="due_date asc", limit=action.limit, offset=action.limit,
        )
        self.assertEqual(len(first_page), 20)
        self.assertEqual(len(second_page), 1)
        self.assertFalse(first_page & second_page)

    def test_order_form_pass_b_architecture(self):
        arch = etree.fromstring(self.env.ref(
            "trucalc_orders.view_trucalc_order_form"
        ).arch_db.encode())
        self.assertIn("o_trucalc_order_form", arch.get("class", ""))
        self.assertEqual(arch.get("duplicate"), "false")
        self.assertEqual(arch.get("delete"), "false")
        self.assertFalse(arch.xpath("//div[contains(@class, 'oe_title')]"))
        identity = arch.xpath(
            "./header/div[contains(@class, 'o_trucalc_order_identity')]"
        )
        self.assertEqual(len(identity), 1)
        self.assertFalse(arch.xpath(
            "./sheet//div[contains(@class, 'o_trucalc_order_identity')]"
        ))
        self.assertEqual(
            [node.get("name") for node in identity[0].xpath("./field")],
            ["order_number", "borrower", "property_address_summary"],
        )
        self.assertEqual(
            [page.get("string") for page in arch.xpath("//notebook[1]/page")],
            [
                "Request Details", "Vendor Responses", "Engaged Vendor",
                "Fee History", "Review & Deliverables", "History",
            ],
        )
        self.assertFalse(arch.xpath(
            "//div[contains(@class, 'o_trucalc_workflow_row')]"
        ))

        pages = {
            page.get("string"): page for page in arch.xpath("//notebook[1]/page")
        }
        request = pages["Request Details"]
        request_columns = request.xpath(
            ".//div[contains(@class, 'o_trucalc_request_details')]/div"
        )
        self.assertEqual(len(request_columns), 3)
        identity = request.xpath(
            ".//div[contains(@class, 'o_trucalc_request_identity')]"
            "/div/group/field"
        )
        self.assertEqual(
            [field.get("name") for field in identity],
            ["borrower", "loan_number", "loan_purpose"],
        )
        self.assertTrue(all(
            "col-12" in field.getparent().getparent().get("class", "")
            and "col-md-4" in field.getparent().getparent().get("class", "")
            for field in identity
        ))
        self.assertTrue(all(
            "col-12" in node.get("class", "")
            and "col-lg-4" in node.get("class", "")
            for node in request_columns
        ))
        self.assertEqual(
            [node.get("string") for node in request.xpath(
                ".//div[contains(@class, 'o_trucalc_request_details')]"
                "/div/group"
            )],
            ["Order / Request Info", "Property / Service", "Contact"],
        )
        self.assertFalse(request.xpath(".//field[@name='order_number']"))
        self.assertFalse(request.xpath(".//group[@string='Operational State']"))
        decline_reason = request.xpath(
            ".//group[@string='Order / Request Info']"
            "/field[@name='decline_reason']"
        )
        self.assertEqual(len(decline_reason), 1)
        self.assertEqual(decline_reason[0].get("invisible"), "status != 'declined'")
        for field_name in ("company_id", "requestor_id"):
            node = request.xpath(".//field[@name='%s']" % field_name)[0]
            self.assertTrue(safe_eval(node.get("options"))["no_open"])
            self.assertEqual(
                node.get("widget"), "trucalc_order_context_profile_link",
            )
        self.assertEqual(
            safe_eval(request.xpath(".//field[@name='company_id']")[0].get("options"))[
                "profile_action"
            ],
            "action_open_bank_profile",
        )
        self.assertEqual(
            safe_eval(request.xpath(".//field[@name='requestor_id']")[0].get("options"))[
                "profile_action"
            ],
            "action_open_requestor_profile",
        )
        self.assertFalse(request.xpath(
            ".//button[@name='action_open_bank_profile' or "
            "@name='action_open_requestor_profile']"
        ))
        self.assertNotIn("View Bank", etree.tostring(request, encoding="unicode"))
        self.assertNotIn("View Requestor", etree.tostring(request, encoding="unicode"))
        bank_notes_group = request.xpath(
            ".//group[@string='Bank Request Notes']"
        )
        self.assertEqual(len(bank_notes_group), 1)
        self.assertEqual(
            bank_notes_group[0].get("class"),
            "o_trucalc_bank_request_notes",
        )
        bank_notes = bank_notes_group[0].xpath("./field[@name='notes']")
        self.assertEqual(len(bank_notes), 1)
        self.assertEqual(bank_notes[0].get("readonly"), "1")
        self.assertEqual(bank_notes[0].get("nolabel"), "1")
        self.assertEqual(bank_notes[0].get("colspan"), "2")

        vendor_responses = pages["Vendor Responses"]
        submitted = vendor_responses.xpath(
            "./field[@name='bid_ids']"
        )
        self.assertEqual(len(submitted), 1)
        self.assertEqual(
            len(vendor_responses.xpath("./separator[@string='Submitted Bids']")),
            1,
        )
        self.assertTrue(submitted[0].xpath(
            ".//button[@name='action_select_bid']"
        ))
        declines = vendor_responses.xpath(
            ".//group[@string='Declined Responses']"
            "/field[@name='declined_invitation_ids']"
        )
        self.assertEqual(len(declines), 1)
        self.assertEqual(
            [node.get("name") for node in declines[0].xpath("./list/field")],
            [
                "round_number", "vendor_id", "state", "declined_at",
                "decline_reason",
            ],
        )
        self.assertFalse(declines[0].xpath(".//button"))

        engaged = pages["Engaged Vendor"]
        self.assertTrue(engaged.xpath(".//group[@string='Current Engagement']"))
        vendor_field = engaged.xpath(".//field[@name='assigned_vendor_id']")[0]
        self.assertEqual(vendor_field.get("readonly"), "1")
        self.assertEqual(
            vendor_field.get("widget"), "trucalc_order_context_profile_link",
        )
        self.assertEqual(
            safe_eval(vendor_field.get("options"))["profile_action"],
            "action_open_vendor_profile",
        )
        self.assertTrue(engaged.xpath(".//field[@name='engagement_response_state']"))
        self.assertEqual(len(arch.xpath(
            "//group[@string='Current Engagement']"
        )), 1)

        review = pages["Review & Deliverables"]
        reviewer = review.xpath(".//group[@string='Reviewer Information']")[0]
        self.assertEqual(
            [node.get("name") for node in reviewer.xpath("./field")],
            [
                "reviewer_user_id", "reviewer_assigned_at", "review_due_date",
                "valuation_approved_at", "review_action",
            ],
        )
        self.assertEqual(len(arch.xpath(
            "//group[@string='Reviewer Information']"
        )), 1)
        deliverables = review.xpath(".//div[@name='deliverables_display']")[0]
        valuation = deliverables.xpath("./div[@name='valuation_display']")[0]
        invoice = deliverables.xpath("./div[@name='vendor_invoice_display']")[0]
        self.assertEqual(
            [node.get("name") for node in valuation.xpath("./field")],
            [
                "valuation_filename_link", "valuation_submitted_at",
                "valuation_deliverable_status", "valuation_version",
            ],
        )
        self.assertEqual(
            [node.get("name") for node in invoice.xpath("./field")],
            [
                "vendor_invoice_filename_link", "vendor_invoice_submitted_at",
                "vendor_invoice_deliverable_status",
            ],
        )
        bank_invoice = deliverables.xpath(
            "./div[@name='bank_invoice_display']"
        )[0]
        self.assertEqual(
            [node.get("name") for node in bank_invoice.xpath(".//field")],
            [
                "bank_invoice_filename_link", "bank_invoice_issued_at",
                "bank_invoice_status",
            ],
        )
        self.assertIn("Not yet generated", bank_invoice.itertext())

        fee_history = pages["Fee History"]
        pricing_fields = {
            node.get("name") for node in fee_history.xpath(
                ".//group[@string='Pricing Summary']/field"
            )
        }
        self.assertTrue({
            "agreed_fee", "current_agreed_fee", "fee_source",
            "original_service_area_id", "service_area_id", "vendor_fee",
            "trucalc_fee",
        }.issubset(pricing_fields))
        self.assertNotIn("review_fee", pricing_fields)
        self.assertFalse(fee_history.xpath(".//field[@name='bank_invoice_ids']"))

        history = pages["History"]
        self.assertFalse(history.xpath(".//field[@name='notes']"))
        lifecycle = history.xpath(
            ".//div[contains(@class, 'o_trucalc_lifecycle_history')]"
            "/field[@name='lifecycle_event_ids']"
        )
        self.assertEqual(len(lifecycle), 1)
        self.assertEqual(lifecycle[0].get("readonly"), "1")

        documents = arch.xpath(
            "./sheet/details[contains(@class, 'o_trucalc_documents_section')]"
        )
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0].get("open"), "open")
        self.assertEqual(
            documents[0].xpath("./summary")[0].text.strip(), "Documents",
        )
        self.assertEqual(len(documents[0].xpath(".//field[@name='document_ids']")), 1)
        self.assertEqual(len(arch.xpath("//field[@name='document_ids']")), 1)
        self.assertFalse(arch.xpath("//notebook//page[@string='Documents']"))
        self.assertEqual(len(arch.xpath("./sheet/chatter")), 1)
        self.assertFalse(arch.xpath("//notebook//chatter"))

        status = arch.xpath("./header/field[@name='status'][@widget='statusbar']")
        self.assertEqual(len(status), 1)
        self.assertEqual(
            status[0].get("statusbar_visible"),
            "new,accepted,bid_requested,engaged,report_received,reviewer_assigned,under_review,completed",
        )

        stylesheet = (
            Path(__file__).resolve().parents[1]
            / "static/src/scss/internal_backend.scss"
        ).read_text()
        self.assertIn(".o_trucalc_order_form", stylesheet)
        self.assertIn("> .o_form_view_container > .o_control_panel", stylesheet)
        self.assertIn(".o_form_statusbar", stylesheet)
        self.assertIn("position: sticky", stylesheet)
        self.assertIn(".o_trucalc_order_tab_navigation", stylesheet)
        self.assertIn(".o_trucalc_order_tab", stylesheet)
        self.assertIn('[data-trucalc-native-tabs="true"]', stylesheet)
        self.assertIn("--trucalc-order-sticky-header-height", stylesheet)
        self.assertIn("background-color: #022f5b", stylesheet)
        self.assertIn("background-color: #d7e0ea", stylesheet)
        self.assertIn("background-color: #b9c9db", stylesheet)
        self.assertIn(".o_trucalc_documents_section", stylesheet)
        self.assertIn(".o_trucalc_lifecycle_history", stylesheet)
        self.assertIn('&[aria-selected="true"]', stylesheet)
        self.assertIn(
            ".o_dialog:has(.o_trucalc_readonly_profile)", stylesheet,
        )
        self.assertIn("width: calc(100% - 2rem)", stylesheet)
        self.assertIn("max-width: 32rem", stylesheet)
        self.assertNotIn("\n.modal-dialog {", stylesheet)

        expected_profile_fields = {
            "view_trucalc_order_bank_profile_form": {
                "bank_profile_name", "bank_profile_state",
                "bank_profile_email", "bank_profile_phone",
            },
            "view_trucalc_order_requestor_profile_form": {
                "requestor_profile_name", "requestor_profile_bank",
                "requestor_profile_email", "requestor_profile_phone",
            },
            "view_trucalc_order_vendor_profile_form": {
                "vendor_profile_name", "vendor_profile_email",
                "vendor_profile_phone",
            },
        }
        for view_xmlid, expected_fields in expected_profile_fields.items():
            profile = etree.fromstring(
                self.env.ref("trucalc_orders.%s" % view_xmlid)
                .arch_db.encode()
            )
            self.assertEqual(profile.get("create"), "false")
            self.assertEqual(profile.get("edit"), "false")
            self.assertEqual(profile.get("delete"), "false")
            self.assertEqual(profile.get("duplicate"), "false")
            self.assertEqual(
                {node.get("name") for node in profile.xpath("//field")},
                expected_fields,
            )
            self.assertEqual(len(profile.xpath(
                "//footer/button[@special='cancel'][@string='Close']"
            )), 1)

    def test_declined_response_projection_excludes_other_invitation_states(self):
        vendors = self.env["trucalc.vendor"].create([
            {"name": "Internal UX Declined Vendor"},
            {"name": "Internal UX Unanswered Vendor"},
            {"name": "Internal UX Expired Vendor"},
            {"name": "Internal UX Revoked Vendor"},
        ])
        self.env["trucalc.vendor.fee"].create([{
            "vendor_id": vendor.id,
            "service_type": "evaluation",
            "fee": 125,
        } for vendor in vendors])
        declining_user = self.env["res.users"].with_context(
            no_reset_password=True
        ).create({
            "name": "Internal UX Declining Vendor",
            "login": "internal-ux-declining-vendor@example.test",
            "email": "internal-ux-declining-vendor@example.test",
            "group_ids": [Command.set([
                self.env.ref("trucalc_orders.group_vendor_portal").id,
            ])],
            "trucalc_vendor_id": vendors[0].id,
        })
        order = self._order("Declined Responses")
        order.with_user(self.admin).action_accept_request()
        order.with_user(self.admin).action_request_vendor_bids(
            vendors, fields.Datetime.now() + timedelta(days=2),
        )
        invitations = order.invitation_ids
        declined = invitations.filtered(lambda item: item.vendor_id == vendors[0])
        unanswered = invitations.filtered(lambda item: item.vendor_id == vendors[1])
        expired = invitations.filtered(lambda item: item.vendor_id == vendors[2])
        revoked = invitations.filtered(lambda item: item.vendor_id == vendors[3])
        declined.with_user(declining_user).action_vendor_decline(
            "Explicitly unavailable for this assignment"
        )
        expired._controlled_write({"response_deadline": fields.Datetime.now() - timedelta(minutes=1)})
        self.env["trucalc.order.vendor.authorization"]._update_invitation_expiry(expired)
        expired._expire_locked(fields.Datetime.now())
        revoked.with_user(self.admin).action_revoke()
        order.invalidate_recordset([
            "invitation_ids", "declined_invitation_ids",
        ])
        self.assertEqual(declined.state, "declined")
        self.assertEqual(unanswered.state, "invited")
        self.assertEqual(expired.state, "expired")
        self.assertEqual(revoked.state, "revoked")
        self.assertEqual(order.declined_invitation_ids, declined)

    def test_trucalc_fee_is_current_total_less_vendor_fee(self):
        order = self.env["trucalc.order"].new({
            "current_agreed_fee": 625.0,
            "vendor_fee": 400.0,
        })
        order._compute_trucalc_fee()
        self.assertEqual(order.trucalc_fee, 225.0)

    def test_readonly_order_profile_phone_projection_uses_shared_formatting(self):
        self.company.phone = "3125550123 ext 8"
        requestor = self._user("a4-requestor", ["group_trucalc_operations"])
        requestor.phone = "+44 20 7946 0958"
        order = self.env["trucalc.order"].new({
            "company_id": self.company.id,
            "requestor_id": requestor.id,
        })
        order._compute_order_context_profiles()
        self.assertEqual(order.bank_profile_phone, "(312) 555-0123 ext. 8")
        self.assertEqual(order.requestor_profile_phone, "+44 20 7946 0958")
        self.assertEqual(self.company.phone, "3125550123 ext 8")
        self.assertEqual(requestor.phone, "+44 20 7946 0958")

    def test_engaged_vendor_profile_is_order_scoped_and_readonly(self):
        vendor, unrelated = self.env["trucalc.vendor"].create([
            {
                "name": "Engaged Profile Vendor",
                "email": "engaged@example.test",
                "phone": "3125550199",
            },
            {
                "name": "Unrelated Profile Vendor",
                "email": "unrelated@example.test",
                "phone": "3125550188",
            },
        ])
        order = self._order("Vendor Profile")
        order._controlled_lifecycle_write({"assigned_vendor_id": vendor.id})
        order._compute_order_context_profiles()
        self.assertEqual(order.vendor_profile_name, vendor.name)
        self.assertEqual(order.vendor_profile_email, vendor.email)
        self.assertNotEqual(order.vendor_profile_name, unrelated.name)

        action = order.with_user(self.admin).action_open_vendor_profile()
        self.assertEqual(action["res_model"], "trucalc.order")
        self.assertEqual(action["res_id"], order.id)
        self.assertEqual(action["target"], "new")
        profile = etree.fromstring(
            self.env.ref("trucalc_orders.view_trucalc_order_vendor_profile_form")
            .arch_db.encode()
        )
        self.assertEqual(profile.get("edit"), "false")
        self.assertFalse(profile.xpath("//field[@name='assigned_vendor_id']"))
        self.assertFalse(profile.xpath("//button[@name]"))

        empty = self._order("No Vendor Profile")
        with self.assertRaisesRegex(AccessError, "no engaged Vendor"):
            empty.with_user(self.admin).action_open_vendor_profile()

    def test_submitted_service_location_is_server_protected_without_fee_lock(self):
        order = self._order("Legacy Missing Fee Lock")
        self.assertFalse(order.fee_locked_at)
        for actor in (self.admin, self.ops):
            for values in (
                {"state": "XX"},
                {"county": "Changed"},
                {"service_type": "appraisal"},
                {"service_area_id": False},
                {"pricing_state_id": False},
                {"pricing_county_area_id": False},
            ):
                with self.assertRaisesRegex(AccessError, "after submission"):
                    order.with_user(actor).write(values)

        draft = self.env["trucalc.order"].with_user(self.admin).with_context(
            trucalc_internal_draft_intake=True,
            default_company_id=False,
        ).create({})
        draft.with_user(self.admin).write({
            "state": "TN", "county": "Draft County",
            "service_type": "evaluation",
        })
        self.assertEqual(
            (draft.state, draft.county, draft.service_type),
            ("TN", "Draft County", "evaluation"),
        )

    def test_internal_home_action_and_backend_brand_contract(self):
        home_action = self.env.ref("trucalc_orders.action_trucalc_orders")
        for user in (
            self.admin, self.ops, self.admin_reviewer, self.ops_reviewer,
        ):
            self.assertEqual(user.action_id.id, home_action.id)
            self.assertTrue(user._trucalc_uses_orders_home_action())

        normal = self.env["res.users"].with_context(
            no_reset_password=True
        ).create({
            "name": "Internal UX normal Odoo user",
            "login": "internal-ux-normal@example.test",
            "email": "internal-ux-normal@example.test",
            "group_ids": [Command.set([self.env.ref("base.group_user").id])],
        })
        self.assertFalse(normal.action_id)
        self.assertFalse(normal._trucalc_uses_orders_home_action())

        self.admin.sudo().with_context(trucalc_home_action_sync=True).write({
            "action_id": False,
        })
        self.env["res.users"]._trucalc_sync_all_home_actions()
        self.assertEqual(self.admin.action_id.id, home_action.id)
        self.assertFalse(normal.action_id)

        root = Path(__file__).resolve().parents[1]
        manifest = literal_eval((root / "__manifest__.py").read_text())
        backend = manifest["assets"]["web.assets_backend"]
        backend_lazy = manifest["assets"]["web.assets_backend_lazy"]
        frontend = manifest["assets"]["web.assets_frontend"]
        brand_asset = (
            "trucalc_orders/static/src/scss/backend_brand_variables.scss"
        )
        brand_directive = ("prepend", brand_asset)
        self.assertIn(brand_directive, backend)
        self.assertIn(brand_directive, backend_lazy)
        for bundle, assets in manifest["assets"].items():
            if bundle not in ("web.assets_backend", "web.assets_backend_lazy"):
                self.assertNotIn(brand_asset, assets)
                self.assertNotIn(brand_directive, assets)
        self.assertNotIn("web._assets_primary_variables", manifest["assets"])
        self.assertNotIn("web._assets_backend_helpers", manifest["assets"])
        for asset in (
            "trucalc_orders/static/src/js/order_context_profile_link_field.js",
            "trucalc_orders/static/src/js/order_sticky_tabs.js",
            "trucalc_orders/static/src/js/order_number_attention_field.js",
            "trucalc_orders/static/src/xml/order_context_profile_link_field.xml",
            "trucalc_orders/static/src/xml/order_number_attention_field.xml",
            "trucalc_orders/static/src/scss/internal_backend.scss",
        ):
            self.assertIn(asset, backend)
            self.assertNotIn(asset, frontend)
        variables = (
            root / "static/src/scss/backend_brand_variables.scss"
        ).read_text()
        self.assertEqual(variables.splitlines(), [
            "$o-brand-odoo: #022f5b;",
            "$o-brand-primary: #022f5b;",
        ])
        for forbidden in (
            "$o-success", "$o-info", "$o-warning", "$o-danger",
            "$theme-colors",
        ):
            self.assertNotIn(forbidden, variables)
        styles = (root / "static/src/scss/internal_backend.scss").read_text()
        for required in (
            ".o_trucalc_order_number_cell",
            ".o_trucalc_order_number_value",
            ".o_trucalc_order_attention",
            ".o_trucalc_bank_request_notes",
            "overflow-wrap: anywhere",
            "$o-brand-primary",
        ):
            self.assertIn(required, styles)
        for forbidden in (
            ".o_trucalc_internal", ".o_action_manager", ".o_main_navbar",
            ".o_web_client", ":root", ".btn-primary",
            ".btn-warning", ".btn-success", ".btn-danger",
        ):
            self.assertNotIn(forbidden, styles)

        backend_js = "\n".join(
            (root / asset.removeprefix("trucalc_orders/")).read_text()
            for asset in backend
            if isinstance(asset, str) and asset.endswith(".js")
        )
        for forbidden in (
            "o_trucalc_internal", "o_action_manager", "classList.add",
            "classList.toggle",
        ):
            self.assertNotIn(forbidden, backend_js)

        widget = (
            root / "static/src/xml/order_number_attention_field.xml"
        ).read_text()
        self.assertIn("o_trucalc_order_number_value", widget)
        self.assertIn('t-if="attentionLabel"', widget)
        self.assertIn("o_trucalc_order_attention", widget)

    def test_search_fields_filters_groupings_and_semantics(self):
        arch = self._search_arch()
        self.assertEqual(
            [node.get("name") for node in arch.xpath("./field")],
            [
                "order_number", "borrower", "loan_number", "company_id",
                "requestor_id", "assigned_vendor_id", "service_type",
                "property_address", "city", "state", "zip_code", "status",
            ],
        )
        expected_filters = {
            "intake", "bidding", "assigned_engaged", "report_received",
            "review_queue", "under_review", "completed",
            "fee_change_pending", "overdue", "action_required",
        }
        self.assertTrue(expected_filters.issubset(set(arch.xpath("./filter/@name"))))
        self.assertEqual(
            set(self._filter_domain("review_queue")[0][2]),
            {"report_received", "reviewer_assigned", "under_review"},
        )
        grouping = {
            node.get("name"): literal_eval(node.get("context"))["group_by"]
            for node in arch.xpath("./filter[@context]")
        }
        self.assertEqual(grouping, {
            "group_bank": "company_id",
            "group_status": "status",
            "group_service_type": "service_type",
            "group_vendor": "assigned_vendor_id",
            "group_reviewer": "reviewer_user_id",
            "group_due_month": "due_date:month",
        })

        today = fields.Date.today()
        past = self._order("Past", "new", today - timedelta(days=1))
        due_today = self._order("Today", "engaged", today)
        future = self._order("Future", "under_review", today + timedelta(days=1))
        terminal = [
            self._order("Past %s" % status, status, today - timedelta(days=1))
            for status in ("completed", "cancelled", "declined")
        ]
        missing_due = self.env["trucalc.order"].with_user(self.admin).with_context(
            default_status="draft", trucalc_internal_draft_intake=True,
        ).create({})
        overdue = self.env["trucalc.order"].with_user(self.admin).search(
            self._filter_domain("overdue")
        )
        self.assertIn(past, overdue)
        for order in [due_today, future, missing_due] + terminal:
            self.assertNotIn(order, overdue)


@tagged("post_install", "-at_install", "trucalc_internal_ux_browser")
class TestInternalUXPassABrowser(HttpCase):
    def test_expired_bidding_attention_opens_same_wizard_from_list_and_detail(self):
        vendor = self.env["trucalc.vendor"].create({"name": "CM-01 Browser Vendor"})
        self.env["trucalc.vendor.fee"].create({
            "vendor_id": vendor.id, "service_type": "evaluation", "fee": 350,
        })
        order = self._order("CM-01 Browser No Bids", "1999-01-01").with_user(self.admin)
        order.action_accept_request()
        now = fields.Datetime.now()
        with patch.object(fields.Datetime, "now", return_value=now - timedelta(hours=2)):
            order.action_request_vendor_bids(vendor, now - timedelta(hours=1))
        self.env["trucalc.bid.invitation"]._cron_expire_vendor_order_authorizations()
        action_url = "/odoo/action-trucalc_orders.action_trucalc_orders"
        check_dialog = """
            const box = await waitFor(".modal input[type=checkbox]");
            const dialog = box.closest(".modal");
            if (box.checked || !dialog.textContent.includes("Allow previously invited Vendors to bid")
                || !dialog.textContent.includes("Extend Bid Deadline")) {
                throw Error("Deadline wizard or unchecked reactivation control missing");
            }
            console.log("test successful");
        """
        wait_for = """
            const waitFor = async selector => {
                for (let attempt = 0; attempt < 100; attempt += 1) {
                    const node = document.querySelector(selector);
                    if (node) return node;
                    await new Promise(resolve => setTimeout(resolve, 50));
                }
                throw Error("Missing " + selector);
            };
        """
        self.browser_js(action_url, "(async () => {" + wait_for + """
            const button = await waitFor(".o_trucalc_order_number_cell button");
            const row = button.closest("tr");
            if (!row.textContent.includes(%s) || button.innerText.trim() !== "No Bids Received"
                || document.querySelector("th[data-name=loan_purpose]")) {
                throw Error("Attention button placement or default column visibility is incorrect");
            }
            button.focus();
            if (document.activeElement !== button) throw Error("Attention button cannot receive focus");
            button.click();
        """ % json.dumps(order.order_number) + check_dialog + "})();",
            login=self.admin.login, ready="!!document.querySelector('.o_trucalc_order_list')",
        )
        self.browser_js(f"{action_url}/{order.id}", "(async () => {" + wait_for + """
            const button = await waitFor("button[name=action_open_no_bids_received_wizard]");
            button.click();
        """ + check_dialog + "})();", login=self.admin.login,
            ready="!!document.querySelector('.o_trucalc_order_form')",
        )

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.password = "internal-ux-browser"
        cls.admin = cls.env["res.users"].with_context(
            no_reset_password=True
        ).create({
            "name": "Internal UX Browser Admin",
            "login": "internal-ux-browser-admin",
            "email": "internal-ux-browser-admin@example.test",
            "password": cls.password,
            "tz": "America/Chicago",
            "company_id": cls.env.company.id,
            "company_ids": [Command.set(cls.env.company.ids)],
            "group_ids": [Command.set([
                cls.env.ref("trucalc_orders.group_trucalc_admin").id,
                cls.env.ref("base.group_system").id,
            ])],
        })
        cls.operations = cls.env["res.users"].with_context(
            no_reset_password=True
        ).create({
            "name": "Internal UX Browser Operations",
            "login": "internal-ux-browser-operations",
            "email": "internal-ux-browser-operations@example.test",
            "password": cls.password,
            "tz": "America/Chicago",
            "company_id": cls.env.company.id,
            "company_ids": [Command.set(cls.env.company.ids)],
            "group_ids": [Command.set([
                cls.env.ref("trucalc_orders.group_trucalc_operations").id,
                cls.env.ref("base.group_system").id,
            ])],
        })
        cls.reviewer_company = cls.env["res.company"].create({
            "name": "Internal UX Reviewer Company",
        })
        cls.reviewer = cls.env["res.users"].with_context(
            no_reset_password=True
        ).create({
            "name": "Internal UX Browser Reviewer",
            "login": "internal-ux-browser-reviewer",
            "email": "internal-ux-browser-reviewer@example.test",
            "password": cls.password,
            "tz": "America/Chicago",
            "company_id": cls.reviewer_company.id,
            "company_ids": [Command.set(cls.reviewer_company.ids)],
            "group_ids": [Command.set([
                cls.env.ref("trucalc_orders.group_trucalc_operations").id,
                cls.env.ref("trucalc_orders.group_trucalc_reviewer").id,
            ])],
        })
        cls.first = cls._order("Browser First", "2000-01-01")
        cls.second = cls._order("Browser Second", "2000-01-02")
        cls.notes_order = cls._order("Browser Bank Notes", "2030-01-04")
        cls.notes_order.with_user(cls.admin).write({
            "notes": (
                "First synthetic paragraph for the R6 layout regression.\n\n"
                "Second synthetic paragraph followed by an unbroken token: "
                + ("R6UNBROKEN" + "X" * 420)
            ),
        })
        cls.document_order = cls._order("Browser Documents", "2030-01-03")
        cls.document_tag = cls.env["trucalc.document.tag"].with_user(
            cls.admin
        ).create({"name": "Internal UX Browser Document"})
        cls.document = cls.env["trucalc.document"].with_user(cls.admin).create({
            "order_id": cls.document_order.id,
            "tag_id": cls.document_tag.id,
            "filename": "Browser Supporting Document.pdf",
            "attachment": base64.b64encode(b"phase 2.3 browser document"),
        })
        cls.attention = cls._attention_order()
        cls.fee_outcome = cls._fee_outcome_order()
        cls.reviewer_order = cls._order("Browser Reviewer", "2030-01-01")
        cls.reviewer_order._controlled_lifecycle_write({
            "reviewer_user_id": cls.reviewer.id,
            "status": "report_received",
        })
        cls.reviewer_order.with_user(cls.admin).action_assign_reviewer(
            review_due_date=fields.Date.add(fields.Date.today(), days=5),
        )
        cls.date_single = cls._date_order(
            "Browser Date Single Digit", "2026-12-15", {
                "order_date": fields.Date.to_date("2026-12-05"),
                "vendor_engaged_at": fields.Datetime.to_datetime(
                    "2026-12-06 23:30:00"
                ),
                "vendor_delivery_date": fields.Date.to_date("2026-12-12"),
                "review_due_date": fields.Date.to_date("2026-12-14"),
            },
        )
        cls.date_boundary = cls._date_order(
            "Browser Date Year Boundary", "2027-01-03", {
                "order_date": fields.Date.to_date("2026-12-31"),
                # America/Chicago is still 12/31/2026 for this UTC timestamp.
                "vendor_engaged_at": fields.Datetime.to_datetime(
                    "2027-01-01 00:30:00"
                ),
                "vendor_delivery_date": fields.Date.to_date("2027-01-02"),
                "review_due_date": fields.Date.to_date("2027-01-04"),
            },
        )
        cls.date_reviewer_boundary = cls._date_order(
            "Browser Reviewer Date Boundary", "2027-01-03", {
                "order_date": fields.Date.to_date("2026-12-31"),
                "vendor_engaged_at": fields.Datetime.to_datetime(
                    "2027-01-01 00:30:00"
                ),
                "vendor_delivery_date": fields.Date.to_date("2027-01-02"),
                "review_due_date": fields.Date.to_date("2027-01-04"),
                "reviewer_user_id": cls.reviewer.id,
                "status": "reviewer_assigned",
            },
        )
        cls.date_dst = cls._date_order(
            "Browser Date DST Boundary", "2027-01-02", {
                "order_date": fields.Date.to_date("2026-03-07"),
                # 01:30 CST, immediately before the 2026 spring transition.
                "vendor_engaged_at": fields.Datetime.to_datetime(
                    "2026-03-08 07:30:00"
                ),
                "vendor_delivery_date": fields.Date.to_date("2026-03-10"),
                "review_due_date": fields.Date.to_date("2026-03-11"),
            },
        )
        cls.date_null = cls.env["trucalc.order"].with_user(
            cls.admin
        ).with_context(trucalc_internal_draft_intake=True).create({
            "borrower": "Browser Date Null",
            "property_address": "Browser Date Null Way",
            "company_id": False,
            "service_type": "evaluation",
            "due_date": False,
        })
        cls.date_completed = cls._date_order(
            "Browser Date Completed", "2027-01-05", {
                "status": "completed",
                # America/Chicago displays the prior calendar date.
                "completed_at": fields.Datetime.to_datetime(
                    "2027-01-01 00:30:00"
                ),
            },
        )

    @classmethod
    def _order(cls, label, due_date):
        return cls.env["trucalc.order"].with_user(cls.admin).create({
            "borrower": label,
            "property_address": "%s Way" % label,
            "company_id": cls.env.company.id,
            "service_type": "evaluation",
            "due_date": fields.Date.to_date(due_date),
        })

    @classmethod
    def _date_order(cls, label, due_date, values):
        order = cls._order(label, due_date)
        order._controlled_lifecycle_write(values)
        return order

    @classmethod
    def _attention_order(cls):
        vendor = cls.env["trucalc.vendor"].create({
            "name": "Internal UX Browser Vendor",
        })
        cls.env["trucalc.vendor.fee"].create({
            "vendor_id": vendor.id,
            "service_type": "evaluation",
            "fee": 100,
        })
        vendor_user = cls.env["res.users"].with_context(
            no_reset_password=True
        ).create({
            "name": "Internal UX Browser Vendor",
            "login": "internal-ux-browser-vendor",
            "email": "internal-ux-browser-vendor@example.test",
            "group_ids": [Command.set([
                cls.env.ref("trucalc_orders.group_vendor_portal").id,
            ])],
            "trucalc_vendor_id": vendor.id,
        })
        delivery = fields.Date.add(fields.Date.today(), days=7)
        order = cls.env["trucalc.order"].with_user(cls.admin).create({
            "borrower": "Browser Attention",
            "property_address": "3 Attention Way",
            "company_id": cls.env.company.id,
            "service_type": "evaluation",
            "due_date": delivery,
            "inspection_contact_name": "Browser Contact",
            "inspection_contact_phone": "+1 901 555 0101",
            "inspection_contact_email": "browser-contact@example.test",
        })
        order.with_user(cls.admin).action_accept_request()
        order.with_user(cls.admin).action_request_vendor_bids(
            vendor, fields.Datetime.now() + timedelta(days=2),
        )
        bid = order.invitation_ids.with_user(
            vendor_user
        ).action_vendor_submit_response("standard_terms_accepted")
        bid.with_user(cls.admin)._action_confirm_engagement()
        cls.env.flush_all()
        cls.env["trucalc.vendor.order"].invalidate_model()
        projection = cls.env["trucalc.vendor.order"].with_user(
            vendor_user
        ).search([("order_number", "=", order.order_number)])
        projection.action_vendor_request_delivery_change(
            fields.Date.add(order.vendor_delivery_date, days=1),
            "Browser attention fixture",
        )
        order._controlled_lifecycle_write({
            "due_date": fields.Date.to_date("2000-01-03"),
        })
        return order

    @classmethod
    def _fee_outcome_order(cls):
        state = cls.env["res.country.state"].search([
            ("code", "=", "MS"),
            ("country_id", "=", cls.env.ref("base.us").id),
        ], limit=1)
        area = cls.env["trucalc.service.area"].with_user(cls.admin).create({
            "state_id": state.id,
            "county": "Internal UX Fee Outcome County",
            "service_type": "evaluation",
            "base_fee": 200,
        })
        order = cls.second
        order._controlled_lifecycle_write({
            "status": "accepted",
            "service_area_id": area.id,
            "original_service_area_id": area.id,
            "agreed_fee": 200,
            "current_agreed_fee": 200,
            "fee_currency_id": area.currency_id.id,
            "fee_locked_at": fields.Datetime.now(),
            "fee_source": "base",
        })
        Request = cls.env["trucalc.fee.change.request"].sudo()
        approved = super(FeeChangeRequest, Request).create({
            "order_id": order.id,
            "company_id": order.company_id.id,
            "currency_id": order.fee_currency_id.id,
            "requester_id": cls.admin.id,
            "requested_at": fields.Datetime.now(),
            "prior_fee": 200,
            "proposed_fee": 250,
            "reason": "Internal list outcome fixture",
            "state": "approved",
            "decision_actor_id": cls.admin.id,
            "decision_at": fields.Datetime.now(),
        })
        order._controlled_lifecycle_write({
            "current_agreed_fee": 250,
            "current_fee_change_request_id": approved.id,
            "fee_workflow_revision": 1,
        })
        return order

    def test_orders_list_responsive_defaults_and_optional_columns(self):
        first_number = json.dumps(self.first.order_number)
        second_number = json.dumps(self.second.order_number)
        attention_number = json.dumps(self.attention.order_number)
        fee_outcome_number = json.dumps(self.fee_outcome.order_number)
        code = """
            (async () => {
                const wait = () => new Promise(resolve => setTimeout(resolve, 500));
                let view = document.querySelector(
                    '.o_list_view.o_trucalc_order_list'
                );
                let table = view && view.querySelector('.o_list_table');
                if (!view || !table) throw Error('Orders list did not load');
                let headerNodes = [...table.querySelectorAll('thead th')];
                const headers = headerNodes.map(node => node.innerText.trim()).filter(Boolean);
                for (const label of [
                    'Order Number', 'Bank', 'Borrower', 'Property Address',
                    'Service Type', 'Due Date', 'Order Status',
                ]) {
                    if (!headers.includes(label)) throw Error(`Missing default column: ${label}`);
                }
                if (headers.includes('Operational Attention')) throw Error('Standalone attention column remains');
                const orderedHeaders = headers.filter(label => [
                    'Order Number', 'Bank', 'Borrower', 'Property Address',
                    'Service Type', 'Due Date', 'Order Status',
                ].includes(label));
                if (orderedHeaders.join('|') !== [
                    'Order Number', 'Bank', 'Borrower', 'Property Address',
                    'Service Type', 'Due Date', 'Order Status',
                ].join('|')) throw Error('Default column order');
                for (const label of [
                    'Requester', 'Loan Number', 'Current Fee', 'Assigned Reviewer',
                    'Date Completed',
                ]) {
                    if (headers.includes(label)) throw Error(`Optional column visible by default: ${label}`);
                }
                const facet = document.querySelector('.o_searchview_facet');
                if (!facet || !facet.innerText.includes('Open Orders')) throw Error('Open Orders is not the default queue');
                const defaultRows = [...table.querySelectorAll('tbody tr.o_data_row')];
                if (!defaultRows.some(row => row.innerText.includes(%s))) {
                    throw Error('Accepted Order with Fee Change Approved badge is missing from Open Orders');
                }
                facet.querySelector('.o_facet_remove')?.click();
                await wait();
                view = document.querySelector('.o_list_view.o_trucalc_order_list');
                table = view && view.querySelector('.o_list_table');
                headerNodes = [...table.querySelectorAll('thead th')];
                const rows = [...table.querySelectorAll('tbody tr.o_data_row')];
                if (rows.length < 2) throw Error('Expected operational rows');
                if (!rows[0].innerText.includes(%s) || !rows[1].innerText.includes(%s)) {
                    throw Error(`Due-date-first ordering is not visible: ${rows.map(row => row.innerText).join(' || ')}`);
                }
                const attentionRow = rows.find(row => row.innerText.includes(%s));
                const ordinaryRow = rows.find(row => row.innerText.includes(%s));
                const feeOutcomeRow = rows.find(row => row.innerText.includes(%s));
                if (!attentionRow?.querySelector(
                    '.o_trucalc_order_number_cell .o_trucalc_order_attention'
                )) throw Error('Attention is not beneath Order Number');
                if (ordinaryRow?.querySelector('.o_trucalc_order_attention')) {
                    throw Error('Attention rendered for an ordinary Order');
                }
                const addressIndex = headerNodes.findIndex(
                    node => node.innerText.trim() === 'Property Address'
                );
                const addressCell = attentionRow?.cells[addressIndex];
                if (!addressCell || !addressCell.innerText.includes('3 Attention Way')) {
                    throw Error('Property Address is not readable');
                }
                const statusIndex = headerNodes.findIndex(
                    node => node.innerText.trim() === 'Order Status'
                );
                const statusCell = feeOutcomeRow?.cells[statusIndex];
                const statusBadges = statusCell?.querySelectorAll(
                    '.o_trucalc_order_status_cell .badge'
                );
                if (!statusBadges || statusBadges.length !== 2) {
                    throw Error(`Fee Change outcome is not beneath Order Status: expected=%s; rows=${rows.map(row => row.innerText).join(' || ')}; status=${statusCell?.innerHTML}`);
                }
                if (statusBadges[0].innerText.trim() !== 'Accepted'
                    || statusBadges[1].innerText.trim() !== 'Fee Change Approved') {
                    throw Error('Fee Change outcome labels are incorrect');
                }
                if (getComputedStyle(statusBadges[1]).backgroundColor !== 'rgb(40, 167, 69)') {
                    throw Error('Approved Fee Change lost success semantics');
                }
                if (!table.querySelector('.badge')) throw Error('Status badge missing');
                const navbar = document.querySelector('.o_main_navbar');
                if (!navbar || getComputedStyle(navbar).backgroundColor !== 'rgb(2, 47, 91)') {
                    throw Error('Backend navbar is not TruCalc blue');
                }
                const primary = document.querySelector('.o_control_panel .btn-primary');
                if (!primary || getComputedStyle(primary).backgroundColor !== 'rgb(2, 47, 91)') {
                    throw Error('Backend primary action is not TruCalc blue');
                }
                const orderNumber = table.querySelector('.o_trucalc_order_number_value');
                if (!orderNumber || getComputedStyle(orderNumber).color !== 'rgb(2, 47, 91)') {
                    throw Error('Backend action/link accent is not TruCalc blue');
                }
                const attention = attentionRow.querySelector('.o_trucalc_order_attention');
                if (getComputedStyle(attention).backgroundColor !== 'rgb(220, 53, 69)') {
                    throw Error('Operational Attention lost danger semantics');
                }
                const fixture = document.createElement('div');
                fixture.style.cssText = 'position:fixed;left:-10000px;top:0';
                fixture.innerHTML = `
                    <button class="btn btn-warning">Warning</button>
                    <button class="btn btn-danger">Danger</button>
                    <button class="btn btn-success">Success</button>
                    <input class="form-check-input" type="checkbox" checked>
                `;
                document.body.append(fixture);
                for (const [kind, expected] of [
                    ['warning', 'rgb(255, 172, 0)'],
                    ['danger', 'rgb(220, 53, 69)'],
                    ['success', 'rgb(40, 167, 69)'],
                ]) {
                    if (getComputedStyle(fixture.querySelector(`.btn-${kind}`)).backgroundColor !== expected) {
                        throw Error(`${kind} semantic color changed`);
                    }
                }
                if (getComputedStyle(fixture.querySelector('.form-check-input')).backgroundColor !== 'rgb(2, 47, 91)') {
                    throw Error('Selected control accent is not TruCalc blue');
                }
                fixture.remove();
                const toggle = table.querySelector('.o_optional_columns_dropdown_toggle');
                if (!toggle) throw Error('Optional columns control missing');
                toggle.click(); await wait();
                const optionalItems = [...document.querySelectorAll(
                    '.o-dropdown-item, .o_trucalc_column_order_item'
                )]
                    .filter(node => node.offsetParent !== null)
                    .map(node => node.innerText.trim());
                if (!optionalItems.length) throw Error('Optional columns menu did not open');
                for (const label of [
                    'Requester', 'Loan Number', 'Current Fee', 'Assigned Reviewer',
                    'Date Completed', 'ZIP', 'Reset Column Widths', 'Reset Column Order',
                    'Restore Defaults',
                ]) {
                    if (!optionalItems.includes(label)) throw Error(`Optional column unavailable: ${label}`);
                }
                toggle.click(); await wait();
                if (document.documentElement.scrollWidth > document.documentElement.clientWidth + 1) {
                    throw Error('Page-level horizontal overflow');
                }
                console.log('test successful');
            })();
        """ % (
            fee_outcome_number,
            first_number, second_number, attention_number, second_number,
            fee_outcome_number, fee_outcome_number,
        )
        action_url = "/odoo/action-trucalc_orders.action_trucalc_orders"
        self.browser_size = "1366x768"
        self.browser_js(
            "/odoo", code, login=self.admin.login,
            ready="!!document.querySelector('.o_trucalc_order_list .o_list_table')",
            timeout=90,
        )
        for size in ("1366x768", "1024x768", "768x1024"):
            with self.subTest(size=size):
                self.browser_size = size
                self.browser_js(
                    action_url, code, login=self.admin.login,
                    ready="!!document.querySelector('.o_list_view .o_list_table')",
                    timeout=90,
                )
        self.browser_size = "1366x768"
        self.browser_js(
            action_url,
            "document.documentElement.style.zoom = '2';" + code,
            login=self.admin.login,
            ready="!!document.querySelector('.o_list_view .o_list_table')",
            timeout=90,
        )

        self.browser_js(
            "/odoo/discuss",
            """
                const navbar = document.querySelector('.o_main_navbar');
                if (!navbar || getComputedStyle(navbar).backgroundColor !== 'rgb(2, 47, 91)') {
                    throw Error('Discuss did not inherit the global backend brand');
                }
                console.log('test successful');
            """,
            login=self.admin.login,
            ready="!!document.querySelector('.o_action_manager')",
            timeout=90,
        )

    def test_orders_column_preferences_persist_by_account(self):
        action_url = "/odoo/action-trucalc_orders.action_trucalc_orders"
        self.browser_size = "1366x768"
        customize = """
            (async () => {
                const wait = (ms = 500) => new Promise(resolve => setTimeout(resolve, ms));
                const visibleItems = () => [...document.querySelectorAll(
                    '.o-dropdown-item, .o_trucalc_column_order_item'
                )]
                    .filter(node => node.offsetParent !== null);
                const openMenu = async () => {
                    document.querySelector('.o_optional_columns_dropdown_toggle').click();
                    await wait();
                };
                const selectItem = async (label) => {
                    let item = visibleItems().find(node => node.innerText.trim() === label);
                    if (!item) throw Error(`Missing column action: ${label}`);
                    const checkbox = item.querySelector('input[type="checkbox"]');
                    if (checkbox) checkbox.click();
                    else item.click();
                    await wait(900);
                };

                await openMenu();
                await selectItem('Restore Defaults');
                if (document.querySelector('th[data-name="county"]')) {
                    throw Error('County remained visible after restoring defaults');
                }
                const zipMoveUp = document.querySelector(
                    '.o_trucalc_column_order_item[data-name="zip_code"] '
                    + 'button[aria-label="Move ZIP up"]'
                );
                if (!zipMoveUp || zipMoveUp.disabled) {
                    throw Error('Hidden ZIP move control unavailable');
                }
                zipMoveUp.click();
                await wait(900);
                const menuOrder = [...document.querySelectorAll(
                    '.o_trucalc_column_order_item'
                )].map(node => node.dataset.name);
                if (menuOrder.indexOf('zip_code') >= menuOrder.indexOf('state')) {
                    throw Error(`Hidden ZIP keyboard reorder failed: ${menuOrder}`);
                }
                if (document.querySelector('th[data-name="zip_code"]')) {
                    throw Error('Moving hidden ZIP unexpectedly made it visible');
                }
                if (!visibleItems().length) await openMenu();
                await selectItem('County');
                let header = document.querySelector('th[data-name="county"]');
                if (!header) throw Error('County did not become visible');
                for (let index = 0; index < 4; index++) {
                    const moveUp = document.querySelector(
                        '.o_trucalc_column_order_item[data-name="county"] '
                        + 'button[aria-label="Move County up"]'
                    );
                    if (!moveUp || moveUp.disabled) throw Error('County move-up unavailable');
                    moveUp.click();
                    await wait(350);
                }
                const headerNames = [...document.querySelectorAll('thead th[data-name]')]
                    .map(node => node.dataset.name);
                if (headerNames.indexOf('county') > headerNames.indexOf('service_type')) {
                    throw Error(`Keyboard reorder did not update table: ${headerNames}`);
                }
                header = document.querySelector('th[data-name="county"]');
                const handle = header.querySelector('.o_resize');
                const startX = header.getBoundingClientRect().right - 2;
                handle.dispatchEvent(new PointerEvent('pointerdown', {
                    bubbles: true, button: 0, buttons: 1, pointerId: 41,
                    clientX: startX,
                }));
                window.dispatchEvent(new PointerEvent('pointermove', {
                    bubbles: true, buttons: 1, pointerId: 41,
                    clientX: startX + 160,
                }));
                window.dispatchEvent(new PointerEvent('pointerup', {
                    bubbles: true, button: 0, buttons: 0, pointerId: 41,
                    clientX: startX + 160,
                }));
                await wait(1600);
                header = document.querySelector('th[data-name="county"]');
                if (header.getBoundingClientRect().width < 200) {
                    throw Error(`County resize did not apply: ${header.getBoundingClientRect().width}`);
                }
                console.log('test successful');
            })();
        """
        self.browser_js(
            action_url, customize, login=self.admin.login,
            ready="!!document.querySelector('.o_trucalc_order_list .o_list_table')",
            timeout=90,
        )

        isolated = """
            (() => {
                if (document.querySelector('th[data-name="county"]')) {
                    throw Error('Another account inherited the customized County column');
                }
                console.log('test successful');
            })();
        """
        self.browser_js(
            action_url, isolated, login=self.operations.login,
            ready="!!document.querySelector('.o_trucalc_order_list .o_list_table')",
            timeout=90,
        )

        verify_and_restore = """
            (async () => {
                const wait = (ms = 500) => new Promise(resolve => setTimeout(resolve, ms));
                await wait(800);
                let county = document.querySelector('th[data-name="county"]');
                if (!county) throw Error('Saved County column did not load in a fresh profile');
                if (county.getBoundingClientRect().width < 190) {
                    throw Error(`Saved County width did not load: ${county.getBoundingClientRect().width}`);
                }
                document.querySelector('.o_optional_columns_dropdown_toggle').click();
                await wait();
                const restore = [...document.querySelectorAll('.o-dropdown-item')]
                    .filter(node => node.offsetParent !== null)
                    .find(node => node.innerText.trim() === 'Restore Defaults');
                if (!restore) throw Error('Restore Defaults action is unavailable');
                restore.click();
                await wait(1200);
                county = document.querySelector('th[data-name="county"]');
                if (county) throw Error('Restore Defaults did not hide County');
                console.log('test successful');
            })();
        """
        self.browser_js(
            action_url, verify_and_restore, login=self.admin.login,
            ready="!!document.querySelector('.o_trucalc_order_list .o_list_table')",
            timeout=90,
        )

        restored_fresh = """
            (() => {
                if (document.querySelector('th[data-name="county"]')) {
                    throw Error('Restored defaults did not persist to a fresh profile');
                }
                console.log('test successful');
            })();
        """
        self.browser_js(
            action_url, restored_fresh, login=self.admin.login,
            ready="!!document.querySelector('.o_trucalc_order_list .o_list_table')",
            timeout=90,
        )

    def test_orders_list_dates_use_exact_us_format_and_native_sorting(self):
        action_url = "/odoo/action-trucalc_orders.action_trucalc_orders"
        boundary_number = json.dumps(self.date_boundary.order_number)
        single_number = json.dumps(self.date_single.order_number)
        dst_number = json.dumps(self.date_dst.order_number)
        null_number = json.dumps(self.date_null.order_number)
        reviewer_boundary_number = json.dumps(
            self.date_reviewer_boundary.order_number
        )
        completed_number = json.dumps(self.date_completed.order_number)

        def code(include_extended, primary_number=boundary_number):
            return """
                (async () => {
                    const wait = (ms = 500) => new Promise(
                        resolve => setTimeout(resolve, ms)
                    );
                    const dateFields = [
                        'order_date', 'due_date', 'vendor_engaged_at',
                        'vendor_delivery_date', 'review_due_date', 'completed_at',
                    ];
                    const boundaryEngagedDate = luxon.DateTime.fromSQL(
                        '2027-01-01 00:30:00', {zone: 'utc'}
                    ).setZone('default').toFormat('MM/dd/yyyy');
                    const boundaryCompletedDate = luxon.DateTime.fromSQL(
                        '2027-01-01 00:30:00', {zone: 'utc'}
                    ).setZone('default').toFormat('MM/dd/yyyy');
                    const toggle = document.querySelector(
                        '.o_optional_columns_dropdown_toggle'
                    );
                    toggle.click();
                    await wait();

                    // The action starts Due Date ascending.  Descending puts the
                    // controlled future fixtures on the first page and exercises
                    // native chronological sorting on the underlying Date field.
                    document.querySelector('th[data-name="due_date"]').click();
                    await wait(800);
                    for (const fieldName of dateFields) {
                        const item = document.querySelector(
                            `.o_trucalc_column_order_item[data-name="${fieldName}"]`
                        );
                        if (!item) throw Error(`Missing date column: ${fieldName}`);
                        const checkbox = item.querySelector('input[type="checkbox"]');
                        if (!checkbox.checked) {
                            checkbox.click();
                            await wait(350);
                        }
                    }
                    toggle.click();
                    await wait();

                    const rowFor = (number) => [...document.querySelectorAll(
                        'tbody tr.o_data_row'
                    )].find(row => row.innerText.includes(number));
                    const cellText = (row, name) => {
                        const headers = [...document.querySelectorAll('thead th')];
                        const index = headers.findIndex(
                            header => header.dataset.name === name
                        );
                        if (index < 0) throw Error(`Missing header: ${name}`);
                        return row?.cells[index]?.innerText.trim() ?? null;
                    };
                    const assertDates = (number, expected) => {
                        const row = rowFor(number);
                        if (!row) throw Error(`Missing date fixture: ${number}`);
                        for (const [fieldName, display] of Object.entries(expected)) {
                            const actual = cellText(row, fieldName);
                            if (actual !== display) {
                                throw Error(
                                    `${fieldName} format mismatch for ${number}: `
                                    + `${actual} !== ${display}`
                                );
                            }
                        }
                    };

                    if (!%s) {
                        assertDates(%s, {
                            order_date: '12/31/2026',
                            due_date: '01/03/2027',
                            vendor_engaged_at: boundaryEngagedDate,
                            vendor_delivery_date: '01/02/2027',
                            review_due_date: '01/04/2027',
                        });
                    }

                    if (%s) {
                        assertDates(%s, {
                            order_date: '12/05/2026',
                            due_date: '12/15/2026',
                            vendor_engaged_at: '12/06/2026',
                            vendor_delivery_date: '12/12/2026',
                            review_due_date: '12/14/2026',
                        });
                        assertDates(%s, {
                            order_date: '03/07/2026',
                            due_date: '01/02/2027',
                            vendor_engaged_at: '03/08/2026',
                            vendor_delivery_date: '03/10/2026',
                            review_due_date: '03/11/2026',
                        });
                        assertDates(%s, {
                            order_date: '12/31/2026',
                            due_date: '01/03/2027',
                            vendor_engaged_at: boundaryEngagedDate,
                            vendor_delivery_date: '01/02/2027',
                            review_due_date: '01/04/2027',
                        });

                        const rows = [...document.querySelectorAll('tbody tr.o_data_row')];
                        let boundaryIndex = rows.findIndex(
                            row => row.innerText.includes(%s)
                        );
                        const dstIndex = rows.findIndex(
                            row => row.innerText.includes(%s)
                        );
                        const singleIndex = rows.findIndex(
                            row => row.innerText.includes(%s)
                        );
                        if (boundaryIndex < 0 || dstIndex < 0 || singleIndex < 0
                            || boundaryIndex >= dstIndex || dstIndex >= singleIndex) {
                            throw Error('Descending Due Date sort is not chronological');
                        }

                        document.querySelector(
                            '.o_searchview_facet .o_facet_remove'
                        )?.click();
                        await wait(800);
                        const nullRow = rowFor(%s);
                        if (!nullRow) throw Error('Null date fixture is unavailable');
                        for (const fieldName of dateFields) {
                            if (cellText(nullRow, fieldName) !== '') {
                                throw Error(`${fieldName} fabricated a null display`);
                            }
                        }
                        assertDates(%s, {
                            completed_at: boundaryCompletedDate,
                        });
                    }
                    console.log('test successful');
                })();
            """ % (
                json.dumps(include_extended),
                primary_number,
                json.dumps(include_extended),
                single_number,
                dst_number,
                boundary_number,
                boundary_number,
                dst_number,
                single_number,
                null_number,
                completed_number,
            )

        for user, size, extended, primary_number in (
            (self.admin, "1366x768", True, boundary_number),
            (self.admin, "768x1024", True, boundary_number),
            (self.operations, "1366x768", True, boundary_number),
            (self.reviewer, "1366x768", False, reviewer_boundary_number),
        ):
            with self.subTest(login=user.login, size=size):
                self.browser_size = size
                self.browser_js(
                    action_url, code(extended, primary_number), login=user.login,
                    ready="!!document.querySelector("
                          "'.o_trucalc_order_list .o_list_table')",
                    timeout=90,
                )
        self.browser_size = "1366x768"

    def test_app_launcher_visibility_by_internal_role(self):
        cases = (
            (
                self.admin,
                {
                    "trucalc_orders.menu_trucalc_root",
                    "mail.menu_root_discuss",
                    "base.menu_management",
                    "base.menu_administration",
                },
            ),
            (
                self.operations,
                {
                    "trucalc_orders.menu_trucalc_root",
                    "mail.menu_root_discuss",
                },
            ),
        )
        for user, expected in cases:
            expected_json = json.dumps(sorted(expected))
            self.browser_size = "1366x768"
            self.browser_js(
                "/odoo",
                """
                    (async () => {
                        const wait = () => new Promise(
                            resolve => setTimeout(resolve, 500)
                        );
                        if (!document.querySelector('.o_trucalc_order_list')) {
                            throw Error('TruCalc Orders landing changed');
                        }
                        const navbar = document.querySelector('.o_main_navbar');
                        if (!navbar || getComputedStyle(navbar).backgroundColor !== 'rgb(2, 47, 91)') {
                            throw Error('Global backend branding changed');
                        }
                        const toggle = document.querySelector(
                            '.o_navbar_apps_menu button.dropdown-toggle'
                        );
                        if (!toggle) throw Error('App launcher toggle missing');
                        toggle.click();
                        await wait();
                        const apps = [...document.querySelectorAll(
                            '.o-dropdown--menu .o_app'
                        )].filter(node => node.offsetParent !== null);
                        if (!apps.length) throw Error('App launcher did not open');
                        if (apps.some(node => !node.innerText.trim())) {
                            throw Error('Blank app launcher tile');
                        }
                        const xmlids = apps.map(
                            node => node.dataset.menuXmlid
                        );
                        if (new Set(xmlids).size !== xmlids.length) {
                            throw Error('Duplicate app launcher tile');
                        }
                        const expected = %s;
                        if (JSON.stringify([...xmlids].sort()) !== JSON.stringify(expected)) {
                            throw Error(`Unexpected launcher apps: ${xmlids.join(', ')}`);
                        }
                        if (!apps.some(node => node.dataset.menuXmlid === 'mail.menu_root_discuss')) {
                            throw Error('Discuss is not reachable');
                        }
                        toggle.click();
                        await wait();
                        if ([...document.querySelectorAll('.o-dropdown--menu .o_app')]
                            .some(node => node.offsetParent !== null)) {
                            throw Error('App launcher did not close');
                        }
                        console.log('test successful');
                    })();
                """ % expected_json,
                login=user.login,
                ready="!!document.querySelector('.o_trucalc_order_list .o_list_table')",
                timeout=90,
            )

    def test_order_form_primary_and_statusbar_brand(self):
        self.browser_size = "1366x768"
        self.browser_js(
            "/odoo/action-trucalc_orders.action_trucalc_orders/%s" % self.first.id,
            """
                const navbar = document.querySelector('.o_main_navbar');
                if (!navbar || getComputedStyle(navbar).backgroundColor !== 'rgb(2, 47, 91)') {
                    throw Error('Order form navbar is not TruCalc blue');
                }
                const primary = document.querySelector('.o_form_statusbar .btn-primary:not(.d-none)');
                if (!primary || getComputedStyle(primary).backgroundColor !== 'rgb(2, 47, 91)') {
                    throw Error('Order form primary action is not TruCalc blue');
                }
                const current = document.querySelector('.o_arrow_button_current');
                if (!current) throw Error('Current statusbar state missing');
                if (getComputedStyle(current, '::before').backgroundColor !== 'rgb(2, 47, 91)') {
                    throw Error('Current statusbar border does not derive from TruCalc blue');
                }
                if (getComputedStyle(current).backgroundColor === 'rgb(113, 99, 158)') {
                    throw Error('Current statusbar still uses Odoo purple');
                }
                if (document.documentElement.scrollWidth > document.documentElement.clientWidth + 1) {
                    throw Error('Order form page-level horizontal overflow');
                }
                console.log('test successful');
            """,
            login=self.admin.login,
            ready="!!document.querySelector('.o_form_view .o_arrow_button_current')",
            timeout=90,
        )

    def test_order_form_pass_b_responsive_shell(self):
        url = "/odoo/action-trucalc_orders.action_trucalc_orders/%s" % self.first.id
        code = """
            (async () => {
                const pause = () => new Promise(resolve => setTimeout(resolve, 250));
                const form = document.querySelector('.o_form_view.o_trucalc_order_form');
                if (!form) throw Error('Scoped TruCalc Order form class missing');

                const controlPanel = form.querySelector('.o_control_panel');
                if (controlPanel && (
                    getComputedStyle(controlPanel).display !== 'none'
                    || controlPanel.getBoundingClientRect().height > 1
                )) {
                    throw Error('Blank Order detail control-panel band remains visible');
                }

                const identity = form.querySelector('.o_trucalc_order_identity');
                if (!identity || !identity.innerText.includes(%s)
                    || !identity.innerText.includes('Browser First')
                    || !identity.innerText.includes('Browser First Way')) {
                    throw Error(`Compact identity is incomplete: ${identity?.innerText}`);
                }
                const statusbar = identity.closest('.o_form_statusbar');
                if (!statusbar) throw Error('Identity is not in the sticky status shell');
                if (getComputedStyle(statusbar).position !== 'sticky') {
                    throw Error('Order status shell is not sticky');
                }
                if (!statusbar.querySelector('.o_arrow_button_current')) {
                    throw Error('Current workflow status is not usable');
                }

                const navigation = form.querySelector(
                    '.o_trucalc_order_tab_navigation'
                );
                if (!navigation || !statusbar.contains(navigation)) {
                    throw Error('Order tab navigation is not inside the sticky header');
                }
                const tabLinks = [...navigation.querySelectorAll('[role="tab"]')];
                const tabs = tabLinks.map(node => node.innerText.trim());
                const expectedTabs = [
                    'Request Details', 'Vendor Responses', 'Engaged Vendor',
                    'Fee History', 'Review & Deliverables', 'History',
                ];
                if (JSON.stringify(tabs) !== JSON.stringify(expectedTabs)) {
                    throw Error(`Unexpected tabs: ${tabs.join('|')}`);
                }
                const activeTab = tabLinks.find(node => node.getAttribute('aria-selected') === 'true');
                const inactiveTab = tabLinks.find(node => node.getAttribute('aria-selected') !== 'true');
                const activeStyle = getComputedStyle(activeTab);
                const inactiveStyle = getComputedStyle(inactiveTab);
                if (activeStyle.color !== 'rgb(255, 255, 255)'
                    || activeStyle.backgroundColor !== 'rgb(2, 47, 91)'
                    || inactiveStyle.color !== 'rgb(2, 47, 91)'
                    || inactiveStyle.backgroundColor !== 'rgb(215, 224, 234)'
                    || activeStyle.fontWeight < 600) {
                    throw Error('TruCalc tab colors are not applied');
                }
                const nativeHeaders = form.querySelector('.o_notebook_headers');
                if (getComputedStyle(nativeHeaders).display !== 'none') {
                    throw Error('Native notebook navigation is still visibly duplicated');
                }
                if (form.innerText.includes('Operational State')) {
                    throw Error('Empty Operational State shell is still rendered');
                }
                if (tabs.includes('Documents')) {
                    throw Error('Documents remains a notebook tab');
                }
                const documentsSection = form.querySelector(
                    '.o_trucalc_documents_section'
                );
                const chatter = form.querySelector('.o-mail-Form-chatter, .o-mail-Chatter');
                if (!documentsSection || !chatter
                    || !(documentsSection.compareDocumentPosition(chatter)
                        & Node.DOCUMENT_POSITION_FOLLOWING)) {
                    throw Error('Persistent Documents section is not immediately before native chatter');
                }
                if (!documentsSection.dataset.trucalcDocumentsReady || documentsSection.open) {
                    throw Error('Empty Documents section did not default collapsed');
                }

                const columns = [...form.querySelectorAll(
                    '.o_trucalc_request_details > .col-12'
                )];
                if (columns.length !== 3) throw Error('Request Details columns missing');
                const tops = columns.map(node => node.getBoundingClientRect().top);
                if (window.innerWidth >= 992 && Math.max(...tops) - Math.min(...tops) > 2) {
                    throw Error('Request Details columns are not aligned on desktop');
                }
                if (window.innerWidth < 992 && !(tops[1] > tops[0] && tops[2] > tops[1])) {
                    throw Error('Request Details columns did not stack');
                }

                const engagedTab = tabLinks.find(
                    node => node.innerText.trim() === 'Engaged Vendor'
                );
                engagedTab.click();
                await pause();
                let activePage = form.querySelector('.tab-pane.active');
                if (!engagedTab.classList.contains('active') || !activePage
                    || !activePage.querySelector('[name="assigned_vendor_id"]')) {
                    throw Error('Engaged Vendor content is not isolated in its tab');
                }
                const reviewTab = tabLinks.find(
                    node => node.innerText.trim() === 'Review & Deliverables'
                );
                reviewTab.click();
                await pause();
                activePage = form.querySelector('.tab-pane.active');
                if (!reviewTab.classList.contains('active') || !activePage
                    || !activePage.querySelector('[name="reviewer_user_id"]')) {
                    throw Error('Reviewer Information is not in Review & Deliverables');
                }
                if (activePage.querySelectorAll('.o_trucalc_deliverable_row').length !== 3) {
                    throw Error('Compact deliverable rows are not in Review & Deliverables');
                }
                const bankInvoice = activePage.querySelector(
                    '[name="bank_invoice_display"]'
                );
                if (!bankInvoice?.innerText.includes('Bank Invoice')
                    || !bankInvoice.innerText.includes('Not yet generated')) {
                    throw Error('Permanent empty Bank Invoice row is missing');
                }

                const spacer = document.createElement('div');
                spacer.style.height = '1200px';
                documentsSection.after(spacer);
                let scrollHost = statusbar.parentElement;
                while (scrollHost && scrollHost !== document.body) {
                    const style = getComputedStyle(scrollHost);
                    if (scrollHost.scrollHeight > scrollHost.clientHeight + 2
                        && /(auto|scroll)/.test(style.overflowY)) break;
                    scrollHost = scrollHost.parentElement;
                }
                if (!scrollHost || scrollHost === document.body) {
                    throw Error('Order form scroll container was not found');
                }
                const beforeTop = statusbar.getBoundingClientRect().top;
                scrollHost.scrollTop += 500;
                await pause();
                const afterTop = statusbar.getBoundingClientRect().top;
                if (Math.abs(afterTop - beforeTop) > 2) {
                    throw Error(`Identity did not remain sticky: ${beforeTop} -> ${afterTop}`);
                }
                if (!identity.getClientRects().length) {
                    throw Error('Identity is not visible after vertical scroll');
                }
                if (!navigation.getClientRects().length
                    || !statusbar.contains(navigation)) {
                    throw Error('Order tab navigation is not visible in the sticky header');
                }
                if (!statusbar.querySelector('.o_arrow_button_current')?.getClientRects().length) {
                    throw Error('Workflow/status controls are not reachable after scroll');
                }
                spacer.remove();

                for (const tabLink of tabLinks) {
                    tabLink.click();
                    await pause();
                    const selected = form.querySelector('.tab-pane.active');
                    if (tabLink.getAttribute('aria-selected') !== 'true' || !selected
                        || !identity.getClientRects().length
                        || !statusbar.querySelector('.o_arrow_button_current')?.getClientRects().length
                        || !documentsSection.getClientRects().length) {
                        throw Error(`Protected persistent shell disappeared on ${tabLink.innerText}`);
                    }
                    const selectedStyle = getComputedStyle(tabLink);
                    if (selectedStyle.backgroundColor !== 'rgb(2, 47, 91)'
                        || selectedStyle.color !== 'rgb(255, 255, 255)') {
                        throw Error(`Active colors failed on ${tabLink.innerText}`);
                    }
                }

                if (document.documentElement.scrollWidth > document.documentElement.clientWidth + 1) {
                    throw Error('Order form page-level horizontal overflow');
                }
                console.log('test successful');
            })();
        """ % json.dumps(self.first.order_number)
        for size in ("1366x768", "1024x768", "768x1024"):
            with self.subTest(size=size):
                self.browser_size = size
                self.browser_js(
                    url, code, login=self.admin.login,
                    ready="!!document.querySelector('.o_trucalc_order_identity')",
                    timeout=90,
                )
        self.browser_size = "1366x768"
        self.browser_js(
            url, "document.documentElement.style.zoom = '2';" + code,
            login=self.admin.login,
            ready="!!document.querySelector('.o_trucalc_order_identity')",
            timeout=90,
        )

    def test_bank_request_notes_use_full_width_and_wrap_safely(self):
        url = "/odoo/action-trucalc_orders.action_trucalc_orders/%s" % (
            self.notes_order.id,
        )
        code = """
            const form = document.querySelector('.o_trucalc_order_form');
            const section = form.querySelector('.o_trucalc_bank_request_notes');
            const field = section?.querySelector('.o_field_text');
            const cell = field?.closest('.o_cell');
            if (!section || !field || !cell) {
                throw Error('Bank Request Notes field is missing');
            }
            const sectionWidth = section.getBoundingClientRect().width;
            const fieldWidth = field.getBoundingClientRect().width;
            if (fieldWidth < sectionWidth - 2) {
                throw Error(`Notes field is not full width: ${fieldWidth}/${sectionWidth}`);
            }
            const style = getComputedStyle(field);
            if (style.whiteSpace !== 'pre-wrap' || style.overflowWrap !== 'anywhere') {
                throw Error('Notes wrapping contract changed');
            }
            if (!field.innerText.includes('First synthetic paragraph')
                || !field.innerText.includes('Second synthetic paragraph')
                || !field.textContent.includes('\\n\\n')
                || !field.innerText.includes('R6UNBROKEN')) {
                throw Error('Synthetic notes content or paragraph structure changed');
            }
            if (field.querySelector('textarea, input, [contenteditable="true"]')) {
                throw Error('Bank Request Notes became editable');
            }
            if (section.scrollWidth > section.clientWidth + 1
                || document.documentElement.scrollWidth
                    > document.documentElement.clientWidth + 1) {
                throw Error('Bank Request Notes cause horizontal overflow');
            }
            console.log('test successful');
        """
        for size in ("1366x768", "768x1024"):
            with self.subTest(size=size):
                self.browser_size = size
                self.browser_js(
                    url, code, login=self.admin.login,
                    ready="!!document.querySelector("
                          "'.o_trucalc_bank_request_notes .o_field_text')",
                    timeout=90,
                )

    def test_order_documents_persistent_defaults(self):
        empty_url = "/odoo/action-trucalc_orders.action_trucalc_orders/%s" % self.first.id
        self.browser_size = "1366x768"
        self.browser_js(
            empty_url,
            """
                (async () => {
                    const pause = () => new Promise(resolve => setTimeout(resolve, 250));
                    const form = document.querySelector('.o_trucalc_order_form');
                    const section = form.querySelector('.o_trucalc_documents_section');
                    if (!section || section.open) {
                        throw Error('Empty Documents section is not collapsed');
                    }
                    section.querySelector('summary').click();
                    await pause();
                    if (!section.open || !section.querySelector(
                        'button[name="action_add_document"]'
                    )?.getClientRects().length) {
                        throw Error('Empty Documents section cannot expose upload action');
                    }
                    const header = form.querySelector('.o_form_statusbar');
                    const vendorTab = [...form.querySelectorAll('[role="tab"]')].find(
                        node => node.innerText.trim() === 'Vendor Responses'
                    );
                    vendorTab.click();
                    await pause();
                    if (!section.open || !section.getClientRects().length
                        || !header.querySelector('.o_arrow_button_current')) {
                        throw Error('Documents or protected header did not persist across tabs');
                    }
                    console.log('test successful');
                })();
            """,
            login=self.admin.login,
            ready="!!document.querySelector('.o_trucalc_documents_section[data-trucalc-documents-ready]')",
            timeout=90,
        )

        document_url = "/odoo/action-trucalc_orders.action_trucalc_orders/%s" % self.document_order.id
        self.browser_js(
            document_url,
            """
                const section = document.querySelector('.o_trucalc_documents_section');
                if (!section?.open) throw Error('Populated Documents section is not expanded');
                if (!section.innerText.includes('Browser Supporting Document.pdf')) {
                    throw Error('Supporting document is not visible');
                }
                if (document.querySelectorAll('.o_trucalc_documents_section').length !== 1) {
                    throw Error('Documents interface is duplicated');
                }
                console.log('test successful');
            """,
            login=self.admin.login,
            ready="!!document.querySelector('.o_trucalc_documents_section[data-trucalc-documents-ready]')",
            timeout=90,
        )

    def test_reviewer_detail_and_readonly_order_context_profiles(self):
        url = "/odoo/action-trucalc_orders.action_trucalc_orders/%s" % (
            self.reviewer_order.id,
        )
        code = """
                (async () => {
                    const pause = () => new Promise(resolve => setTimeout(resolve, 350));
                    const form = document.querySelector('.o_form_view.o_trucalc_order_form');
                    if (!form) throw Error('Assigned Reviewer could not open Order detail');
                    if (document.body.innerText.includes('Failed to write field')) {
                        throw Error('Reviewer Bank selector access failure remains');
                    }
                    if (form.innerText.includes('View Bank') || form.innerText.includes('View Requestor')) {
                        throw Error('Separate Bank or Requestor action text remains');
                    }
                    for (const [fieldName, actionName] of [
                        ['company_id', 'action_open_bank_profile'],
                        ['requestor_id', 'action_open_requestor_profile'],
                    ]) {
                        const field = form.querySelector(`[name="${fieldName}"]`);
                        const link = field?.querySelector('.o_trucalc_context_profile_link');
                        if (!link || !link.innerText.trim()) {
                            throw Error(`${fieldName} name is not the profile link`);
                        }
                        if (field.querySelector('a[href]')) {
                            throw Error(`${fieldName} still links to a standard Odoo profile`);
                        }
                        link.click();
                        await pause();
                        const modal = document.querySelector(
                            '.o_dialog .o_form_view.o_trucalc_readonly_profile'
                        );
                        if (!modal) throw Error(`${actionName} did not open a modal`);
                        const dialog = modal.closest('.o_dialog');
                        const dialogBox = dialog.querySelector('.modal-dialog');
                        const bounds = dialogBox.getBoundingClientRect();
                        const viewportWidth = document.documentElement.clientWidth;
                        const zoom = parseFloat(
                            getComputedStyle(document.documentElement).zoom
                        ) || 1;
                        if (bounds.width / zoom > 514) {
                            throw Error(`${actionName} modal is not compact: ${bounds.width}px`);
                        }
                        if (bounds.left < -1 || bounds.right > viewportWidth + 1) {
                            throw Error(`${actionName} modal overflows the viewport`);
                        }
                        const leftSpace = bounds.left;
                        const rightSpace = viewportWidth - bounds.right;
                        if (Math.abs(leftSpace - rightSpace) > 2) {
                            throw Error(`${actionName} modal is not centered`);
                        }
                        if (dialogBox.scrollWidth > dialogBox.clientWidth + 1) {
                            throw Error(`${actionName} modal content is clipped horizontally`);
                        }
                        if (dialog.querySelector(
                            '.o_form_button_edit, .o_form_button_create, '
                            + '.o_form_button_save, .o_form_button_cancel'
                        )) {
                            throw Error(`${actionName} exposes maintenance controls`);
                        }
                        const close = [...dialog.querySelectorAll('button')].find(
                            node => node.innerText.trim() === 'Close'
                        );
                        if (!close) throw Error(`${actionName} modal has no Close action`);
                        close.click();
                        await pause();
                    }
                    console.log('test successful');
                })();
            """
        for size in ("1366x768", "1024x768", "768x1024"):
            with self.subTest(size=size):
                self.browser_size = size
                self.browser_js(
                    url, code, login=self.reviewer.login,
                    ready="!!document.querySelector('.o_trucalc_order_identity')",
                    timeout=90,
                )
        self.browser_size = "1366x768"
        self.browser_js(
            url, "document.documentElement.style.zoom = '2';" + code,
            login=self.reviewer.login,
            ready="!!document.querySelector('.o_trucalc_order_identity')",
            timeout=90,
        )

    def test_engaged_vendor_opens_readonly_profile_modal(self):
        url = "/odoo/action-trucalc_orders.action_trucalc_orders/%s" % (
            self.attention.id,
        )
        self.browser_js(
            url,
            """
                (async () => {
                    const pause = () => new Promise(resolve => setTimeout(resolve, 300));
                    const form = document.querySelector('.o_form_view.o_trucalc_order_form');
                    const tab = [...form.querySelectorAll('.o_trucalc_order_tab_navigation [role="tab"]')]
                        .find(node => node.innerText.trim() === 'Engaged Vendor');
                    tab.click();
                    await pause();
                    const field = form.querySelector('[name="assigned_vendor_id"]');
                    const link = field?.querySelector('.o_trucalc_context_profile_link');
                    if (!link || link.innerText.trim() !== 'Internal UX Browser Vendor') {
                        throw Error('Exact engaged Vendor is not the profile link');
                    }
                    if (field.querySelector('a[href]')) {
                        throw Error('Engaged Vendor still navigates to a maintenance form');
                    }
                    const beforeUrl = window.location.href;
                    link.click();
                    await pause();
                    const modal = document.querySelector(
                        '.o_dialog .o_form_view.o_trucalc_readonly_profile'
                    );
                    if (!modal || !modal.innerText.includes('Internal UX Browser Vendor')) {
                        throw Error('Vendor profile modal did not open');
                    }
                    if (modal.querySelector(
                        '.o_form_button_edit, .o_form_button_create, '
                        + '.o_form_button_save, .o_form_button_cancel'
                    )) {
                        throw Error('Vendor profile exposes a write path');
                    }
                    const dialog = modal.closest('.o_dialog');
                    const close = [...dialog.querySelectorAll('button')].find(
                        node => node.innerText.trim() === 'Close'
                    );
                    if (!close) throw Error('Vendor profile has no Close action');
                    close.click();
                    await pause();
                    if (window.location.href !== beforeUrl || !tab.classList.contains('active')) {
                        throw Error('Closing Vendor profile did not preserve Order context');
                    }
                    console.log('test successful');
                })();
            """,
            login=self.admin.login,
            ready="!!document.querySelector('.o_trucalc_order_identity')",
            timeout=90,
        )


@tagged("post_install", "-at_install", "trucalc_internal_company_selector")
class TestInternalCompanySelectorBrowser(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.password = "internal-company-selector"
        cls.main = cls.env.ref("base.main_company")
        cls.bank = cls.env["res.company"].with_context(
            trucalc_test_bank_fixture=True
        ).create({
            "name": "Internal Company Selector Bank",
            "currency_id": cls.main.currency_id.id,
            "trucalc_is_bank": True,
            "trucalc_bank_active": True,
        })
        cls.companies = cls.main | cls.env["res.company"].with_context(
            active_test=False
        ).search([("trucalc_is_bank", "=", True)])
        cls.clean_users = [
            cls._user("admin", ["group_trucalc_admin"]),
            cls._user("operations", ["group_trucalc_operations"]),
            cls._user(
                "admin-reviewer",
                ["group_trucalc_admin", "group_trucalc_reviewer"],
            ),
            cls._user(
                "operations-reviewer",
                ["group_trucalc_operations", "group_trucalc_reviewer"],
            ),
        ]
        cls.generic = cls._user("generic", [], generic=True)
        cls.system = cls._user(
            "system",
            ["group_trucalc_admin"],
            system=True,
        )

    @classmethod
    def _user(cls, suffix, group_names, generic=False, system=False):
        group_ids = [
            cls.env.ref("trucalc_orders.%s" % name).id
            for name in group_names
        ]
        if generic:
            group_ids.append(cls.env.ref("base.group_user").id)
        if system:
            group_ids.append(cls.env.ref("base.group_system").id)
        return cls.env["res.users"].with_context(
            no_reset_password=True
        ).create({
            "name": "Internal Company Selector %s" % suffix,
            "login": "internal-company-selector-%s" % suffix,
            "email": "internal-company-selector-%s@example.test" % suffix,
            "password": cls.password,
            "company_id": cls.main.id,
            "company_ids": [Command.set(cls.companies.ids)],
            "group_ids": [Command.set(group_ids)],
        })

    def _assert_desktop_selector(self, user, expected):
        self.browser_size = "1366x768"
        self.browser_js(
            "/odoo",
            """
                (async () => {
                    await new Promise(resolve => setTimeout(resolve, 500));
                    const visible = !!document.querySelector('.o_switch_company_menu');
                    if (visible !== %s) {
                        throw Error(`Unexpected desktop company-selector state: ${visible}`);
                    }
                    console.log('test successful');
                })();
            """ % json.dumps(expected),
            login=user.login,
            ready="!!document.querySelector('.o_main_navbar')",
            timeout=90,
        )

    def _assert_mobile_selector(self, user, expected):
        self.browser_size = "390x844"
        self.browser_js(
            "/odoo",
            """
                (async () => {
                    document.querySelector('.o_mobile_menu_toggle').click();
                    await new Promise(resolve => setTimeout(resolve, 500));
                    const visible = !!document.querySelector('.o_burger_menu_companies');
                    if (visible !== %s) {
                        throw Error(`Unexpected mobile company-selector state: ${visible}`);
                    }
                    console.log('test successful');
                })();
            """ % json.dumps(expected),
            login=user.login,
            ready="!!document.querySelector('.o_mobile_menu_toggle')",
            timeout=90,
        )

    def test_selector_visibility_is_scoped_by_persona_on_desktop(self):
        for user in self.clean_users:
            with self.subTest(user=user.login):
                self._assert_desktop_selector(user, False)
        for user in (self.generic, self.system):
            with self.subTest(user=user.login):
                self._assert_desktop_selector(user, True)

    def test_selector_visibility_is_scoped_on_mobile(self):
        self._assert_mobile_selector(self.clean_users[-1], False)
