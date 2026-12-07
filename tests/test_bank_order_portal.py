import base64
import json

from lxml import etree

from odoo import Command, fields, http
from odoo.exceptions import AccessError
from odoo.tests import Form, HttpCase, tagged


@tagged("post_install", "-at_install", "trucalc_bank_order_portal")
class TestBankOrderPortal(HttpCase):
    password = "4C2-bank-portal-test"
    rpc_restricted_order_fields = (
        "assigned_vendor_id", "vendor_fee", "trucalc_fee", "review_fee",
        "fee_override", "vendor_delivery_date", "vendor_engaged_at",
        "bidding_round", "engagement_ids", "current_engagement_id",
        "engagement_response_state", "engagement_requested_delivery_date",
        "engagement_request_reason", "engagement_decline_reason",
        "current_round_has_solicitation", "can_request_vendor_bids",
        "reviewer_id", "reviewer_user_id", "review_due_date",
        "reviewer_assigned_at", "review_action", "declined_at",
        "declined_by_id", "fee_source", "negotiated_fee_id",
        "current_fee_change_request_id", "fee_workflow_revision",
        "fee_change_pending", "can_request_fee_change",
        "document_ids", "lifecycle_event_ids", "invitation_ids", "bid_ids",
        "vendor_authorization_ids",
    )

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin = cls._user("admin", "group_trucalc_admin")
        Companies = cls.env["res.company"].with_context(trucalc_test_bank_fixture=True)
        cls.bank_a = Companies.create({"name": "4C2 Portal Bank A", "trucalc_is_bank": True, "trucalc_bank_active": True})
        cls.bank_b = Companies.create({"name": "4C2 Portal Bank B", "trucalc_is_bank": True, "trucalc_bank_active": True})
        cls.admin.write({
            "company_ids": [Command.set((cls.env.company | cls.bank_a | cls.bank_b).ids)]
        })
        cls.bank_admin = cls._user("bank-admin", "group_bank_admin", cls.bank_a)
        cls.bank_requestor = cls._user(
            "bank-requestor", "group_bank_requestor", cls.bank_a
        )
        cls.bank_requestor_b = cls._user(
            "bank-requestor-b", "group_bank_requestor", cls.bank_a
        )
        cls.bank_viewer = cls._user(
            "bank-viewer", "group_bank_view_only", cls.bank_a
        )
        cls.other_bank_user = cls._user(
            "other-bank", "group_bank_admin", cls.bank_b
        )
        cls.service_state = cls.env["res.country.state"].create({
            "name": "4D1 Portal State", "code": "DP",
            "country_id": cls.env.ref("base.us").id,
        })
        cls.service_area = cls.env["trucalc.service.area"].with_user(cls.admin).create({
            "state_id": cls.service_state.id, "county": "Portal County",
            "service_type": "evaluation", "base_fee": 500,
        })
        cls.inactive_service_area = cls.env[
            "trucalc.service.area"
        ].with_user(cls.admin).create({
            "state_id": cls.service_state.id, "county": "Portal County",
            "service_type": "appraisal", "active": False,
        })
        cls.plain_portal = cls.env["res.users"].with_context(
            no_reset_password=True
        ).create({
            "name": "4C2 Plain Portal",
            "login": "4c2-plain-portal",
            "password": cls.password,
            "group_ids": [Command.set([cls.env.ref("base.group_portal").id])],
        })
        cls.legacy_internal_bank_user = cls.env["res.users"].with_context(
            no_reset_password=True
        ).create({
            "name": "4C2 Legacy Internal Bank User",
            "login": "4c2-legacy-internal-bank",
            "password": cls.password,
            "company_id": cls.bank_a.id,
            "company_ids": [Command.set([cls.bank_a.id])],
            "group_ids": [Command.set([cls.env.ref("base.group_user").id])],
        })
        cls.order_a = cls._order(cls.bank_a, "Approved Bank Borrower", "101 Bank A Way")
        cls.order_b = cls._order(cls.bank_b, "Foreign Bank Borrower", "202 Bank B Way")
        cls.tag = cls.env["trucalc.document.tag"].with_user(cls.admin).create({
            "name": "4C2 Bank Portal Supporting",
        })
        cls.bank_document = cls.env["trucalc.document"].with_user(
            cls.bank_requestor
        )._create_bank_document(
            cls.order_a, cls.tag, "Bank Supporting.pdf",
            base64.b64encode(b"bank supporting"), cls.bank_requestor,
        )
        cls.internal_document = cls.env["trucalc.document"].with_user(cls.admin).create({
            "order_id": cls.order_a.id,
            "tag_id": cls.tag.id,
            "filename": "Internal Only.pdf",
            "attachment": base64.b64encode(b"internal"),
        })

    @classmethod
    def _user(cls, suffix, group, bank=False):
        return cls.env["res.users"].with_context(no_reset_password=True).create({
            "name": "4C2 Portal %s" % suffix,
            "login": "4c2-portal-%s" % suffix,
            "password": cls.password,
            "group_ids": [Command.set([cls.env.ref("trucalc_orders.%s" % group).id])],
            "trucalc_bank_company_id": bank.id if bank else False,
            "company_id": bank.id if bank else cls.env.company.id,
            "company_ids": [Command.set(bank.ids if bank else cls.env.company.ids)],
        })

    @classmethod
    def _order(cls, bank, borrower, address):
        return cls.env["trucalc.order"].with_user(cls.admin).create({
            "borrower": borrower,
            "property_address": address,
            "company_id": bank.id,
            "service_type": "evaluation",
            "due_date": fields.Date.add(fields.Date.today(), days=14),
        })

    def _login(self, user):
        self.authenticate(user.login, self.password)

    def _rpc(self, model, method, args=None, kwargs=None):
        response = self.url_open(
            "/web/dataset/call_kw/%s/%s" % (model, method),
            json={
                "jsonrpc": "2.0", "method": "call", "id": 1,
                "params": {
                    "model": model, "method": method, "args": args or [],
                    "kwargs": kwargs or {},
                },
            },
        )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def _csrf_token(self):
        return http.Request.csrf_token(self)

    def _document_artifact_counts(self, order):
        documents = self.env["trucalc.document"].sudo().with_context(
            active_test=False
        ).search([("order_id", "=", order.id)])
        return (
            len(documents),
            self.env["trucalc.document.event"].sudo().search_count([
                ("order_id", "=", order.id),
            ]),
            self.env["ir.attachment"].sudo().search_count([
                ("res_model", "=", "trucalc.document"),
                ("res_id", "in", documents.ids),
                ("res_field", "=", "attachment"),
            ]),
        )

    def _portal_upload(self, user, order, tag_id, filename, content):
        self._login(user)
        return self.url_open(
            "/my/trucalc/bank/orders/%s/documents/upload" % order.order_number,
            data={
                "csrf_token": self._csrf_token(), "draft_action": "upload",
                "tag_id": tag_id,
            },
            files={"document_file": (filename, content, "application/octet-stream")},
        )

    def _complete_draft_values(self, **overrides):
        values = {
            "borrower": "Action Isolation Borrower",
            "property_address": "44 Isolated Action Way",
            "city": "Tupelo", "zip_code": "38801",
            "loan_number": "ACTION-44",
            "loan_purpose": "purchase",
            "service_area_id": str(self.service_area.id),
            "service_state_id": str(self.service_state.id),
            "service_county": self.service_area.county,
            "service_type": self.service_area.service_type,
            "property_type": "single_family",
            "due_date": fields.Date.to_string(
                fields.Date.add(fields.Date.today(), days=7)
            ),
            "inspection_contact_name": "Action Contact",
            "inspection_contact_phone": "+1 662 555 0144",
            "inspection_contact_email": "action@example.test",
            "notes": "Action-isolated values",
        }
        values.update(overrides)
        return values

    def test_bank_home_list_detail_and_cross_bank_idor(self):
        for user in (
            self.bank_admin, self.bank_requestor, self.bank_viewer,
        ):
            self._login(user)
            home = self.url_open("/my").text
            self.assertIn("My TruCalc Requests", home)
            self.assertIn("o_trucalc_bank_portal", home)
            listing = self.url_open("/my/trucalc/bank/orders").text
            self.assertIn("o_trucalc_bank_portal", listing)
            self.assertIn(self.order_a.order_number, listing)
            self.assertIn("Approved Bank Borrower", listing)
            self.assertIn("101 Bank A Way", listing)
            self.assertNotIn(self.order_b.order_number, listing)
            self.assertNotIn("Foreign Bank Borrower", listing)
            detail = self.url_open(
                "/my/trucalc/bank/orders/%s/documents" % self.order_a.order_number
            ).text
            self.assertIn("o_trucalc_bank_portal", detail)
            self.assertIn("Approved Bank Borrower", detail)
            self.assertIn("101 Bank A Way", detail)
            self.assertEqual(
                self.url_open(
                    "/my/trucalc/bank/orders/%s/documents" % self.order_b.order_number
                ).status_code,
                404,
            )

    def test_controlled_draft_creation_send_and_prg(self):
        for user in (self.bank_admin, self.bank_requestor):
            self._login(user)
            listing = self.url_open("/my/trucalc/bank/orders").text
            self.assertIn("New Request", listing)
            snapshot_count = self.env["trucalc.order"].sudo().search_count([
                ("fee_locked_at", "!=", False),
            ])
            event_count = self.env[
                "trucalc.order.lifecycle.event"
            ].sudo().search_count([])
            form = self.url_open("/my/trucalc/bank/orders/new")
            self.assertEqual(form.status_code, 200)
            self.assertEqual(
                self.env["trucalc.order"].sudo().search_count([
                    ("fee_locked_at", "!=", False),
                ]),
                snapshot_count,
            )
            self.assertEqual(
                self.env["trucalc.order.lifecycle.event"].sudo().search_count([]),
                event_count,
            )
            self.assertIn("o_trucalc_bank_portal", form.text)
            self.assertIn("Inspection Contact Person", form.text)
            self.assertIn("Loan Number", form.text)
            self.assertIn("Loan Purpose", form.text)
            self.assertIn("Select a State", form.text)
            self.assertIn("data-service-areas", form.text)
            form_node = etree.HTML(form.text).xpath(
                "//form[contains(@class, 'o_trucalc_bank_draft_form')]"
            )[0]
            property_options = form_node.xpath(
                ".//select[@name='property_type']/option"
            )
            self.assertEqual([
                (option.get("value"), " ".join(option.itertext()).strip())
                for option in property_options
            ], [("single_family", "Single Family")])
            self.assertEqual(property_options[0].get("selected"), "True")
            identity_names = form_node.xpath(
                "./div[contains(@class, 'row')][1]/div[position() <= 3]"
                "/*[self::input or self::select]/@name"
            )
            self.assertEqual(identity_names, [
                "borrower", "loan_number", "loan_purpose",
            ])
            self.assertEqual([
                (option.get("value"), " ".join(option.itertext()).strip())
                for option in form_node.xpath(
                    ".//select[@name='loan_purpose']/option"
                )
            ], [
                ("", "Select a Loan Purpose"),
                ("new_loan", "New Loan"),
                ("refinance", "Refinance"),
                ("purchase", "Purchase"),
                ("other", "Other"),
            ])
            matrix = json.loads(form_node.get("data-service-areas"))
            expected_area = {
                "id": self.service_area.id,
                "state_id": self.service_state.id,
                "state_name": self.service_state.name,
                "county": self.service_area.county,
                "service_type": "evaluation",
                "service_label": "Evaluation",
                "service_fee": "500.00",
            }
            self.assertIn(expected_area, matrix)
            self.assertNotIn(self.inactive_service_area.id, {
                area["id"] for area in matrix
            })
            self.assertEqual(
                {area["id"] for area in matrix},
                set(self.env["trucalc.service.area"].sudo().search([
                    ("active", "=", True),
                ]).ids),
            )
            self.assertNotIn("Loan Amount", form.text)
            response = self.url_open(
                "/my/trucalc/bank/orders/new",
                data={
                    "csrf_token": self._csrf_token(),
                    "borrower": "Portal Submitted Borrower",
                    "property_address": "401 Portal Way", "city": "Memphis",
                    "zip_code": "38103", "loan_number": "PORTAL-401",
                    "loan_purpose": "purchase",
                    "service_type": "evaluation", "property_type": "single_family",
                    "due_date": fields.Date.to_string(fields.Date.today()),
                    "inspection_contact_name": "Portal Contact",
                    "inspection_contact_phone": "+1 901 555 0141 x9",
                    "inspection_contact_email": "portal.contact@example.test",
                    "notes": "Portal instructions",
                    "service_area_id": str(self.service_area.id),
                    "service_state_id": str(self.service_state.id),
                    "service_county": self.service_area.county,
                },
                allow_redirects=False,
            )
            self.assertIn(response.status_code, (302, 303))
            order = self.env["trucalc.order"].sudo().search([
                ("loan_number", "=", "PORTAL-401"), ("requestor_id", "=", user.id),
            ])
            self.assertEqual(len(order), 1)
            self.assertEqual(order.status, "draft")
            self.assertFalse(order.order_date)
            self.assertEqual(
                (
                    order.city, order.state, order.zip_code, order.county,
                    order.pricing_state_id, order.pricing_county_area_id,
                    order.service_area_id,
                ),
                (
                    "Memphis", self.service_state.code, "38103",
                    self.service_area.county, self.service_state,
                    self.service_area, self.service_area,
                ),
            )
            self.assertIn(order.order_number, response.headers["Location"])
            detail = self.url_open(response.headers["Location"]).text
            self.assertIn("Draft created", detail)
            self.assertIn("Save Draft", detail)
            self.assertIn("Send Request", detail)
            self.assertIn("Portal Contact", detail)
            self.assertIn("(901) 555-0141 ext. 9", detail)
            self.assertNotIn("Loan Amount", detail)
            send = self.url_open(
                "/my/trucalc/bank/orders/%s/draft/send" % order.order_number,
                data={
                    "csrf_token": self._csrf_token(),
                    "draft_action": "send",
                    "borrower": "Portal Submitted Borrower",
                    "property_address": "401 Portal Way", "city": "Memphis",
                    "zip_code": "38103", "loan_number": "PORTAL-401",
                    "loan_purpose": "purchase",
                    "service_type": "evaluation", "property_type": "single_family",
                    "due_date": fields.Date.to_string(fields.Date.today()),
                    "inspection_contact_name": "Portal Contact",
                    "inspection_contact_phone": "+1 901 555 0141 x9",
                    "inspection_contact_email": "portal.contact@example.test",
                    "notes": "Portal instructions",
                    "service_area_id": str(self.service_area.id),
                    "service_state_id": str(self.service_state.id),
                    "service_county": self.service_area.county,
                },
                allow_redirects=False,
            )
            self.assertIn(send.status_code, (302, 303))
            self.assertEqual(order.status, "new")
            self.assertEqual(order.loan_purpose, "purchase")
            self.assertTrue(order.order_date)
            self.assertEqual(
                (
                    order.city, order.state, order.zip_code, order.county,
                    order.pricing_state_id, order.pricing_county_area_id,
                    order.service_area_id, order.service_type,
                ),
                (
                    "Memphis", self.service_state.code, "38103",
                    self.service_area.county, self.service_state,
                    self.service_area, self.service_area, "evaluation",
                ),
            )
            self.assertEqual(
                (
                    order.agreed_fee, order.current_agreed_fee,
                    order.fee_source, order.fee_currency_id,
                ),
                (500, 500, "base", self.service_area.currency_id),
            )
            self.assertTrue(order.fee_locked_at)
            submitted = self.url_open(send.headers["Location"]).text
            self.assertIn("submitted successfully", submitted)
            submitted_tree = etree.HTML(submitted)
            submitted_details = {
                " ".join(dt.itertext()).strip():
                    " ".join(dt.getnext().itertext()).strip()
                for dt in submitted_tree.xpath("//dt")
            }
            self.assertEqual(submitted_details["City"], "Memphis")
            self.assertEqual(submitted_details["State"], self.service_state.code)
            self.assertEqual(submitted_details["ZIP"], "38103")
            self.assertEqual(
                submitted_details["County"], self.service_area.county,
            )
            self.assertIn("(901) 555-0141 ext. 9", submitted)
            self.assertNotIn("Save Draft", submitted)

            internal_form = Form(
                order.with_user(self.admin),
                view="trucalc_orders.view_trucalc_order_form",
            )
            self.assertEqual(internal_form.city, "Memphis")
            self.assertEqual(internal_form.state, self.service_state.code)
            self.assertEqual(internal_form.zip_code, "38103")
            self.assertEqual(internal_form.county, self.service_area.county)
            with self.assertRaises(AccessError):
                order.with_user(self.admin).write({"state": "FORGED"})
            with self.assertRaises(AccessError):
                order.with_user(self.admin).write({"county": "FORGED"})

        for user in (self.bank_viewer, self.plain_portal):
            self._login(user)
            self.assertEqual(
                self.url_open("/my/trucalc/bank/orders/new").status_code, 404
            )

    def test_tampered_non_single_family_submission_fails_closed(self):
        self._login(self.bank_requestor)
        before = self.env["trucalc.order"].sudo().search_count([])
        values = self._complete_draft_values(property_type="commercial")
        values["csrf_token"] = self._csrf_token()
        rejected_create = self.url_open(
            "/my/trucalc/bank/orders/new", data=values,
        )
        self.assertEqual(rejected_create.status_code, 200)
        self.assertIn(
            "Bank New Requests currently support Single Family only",
            rejected_create.text,
        )
        self.assertEqual(
            self.env["trucalc.order"].sudo().search_count([]), before,
        )

        draft = self.env["trucalc.order"].with_user(
            self.bank_requestor
        )._create_bank_draft({
            "borrower": "Tamper Boundary",
            "property_address": "77 Tamper Way",
        }, self.bank_requestor)
        values.update({
            "csrf_token": self._csrf_token(), "draft_action": "send",
        })
        rejected_send = self.url_open(
            "/my/trucalc/bank/orders/%s/draft/send" % draft.order_number,
            data=values,
        )
        self.assertEqual(rejected_send.status_code, 200)
        self.assertIn(
            "Bank New Requests currently support Single Family only",
            rejected_send.text,
        )
        draft.invalidate_recordset()
        self.assertEqual(draft.status, "draft")
        self.assertEqual(draft.property_type, "single_family")

    def test_draft_portal_visibility_is_creator_and_same_bank_admin_only(self):
        draft = self.env["trucalc.order"].with_user(
            self.bank_requestor
        )._create_bank_draft({
            "borrower": "Private Draft", "property_address": "1 Draft Way",
        }, self.bank_requestor)
        for user, visible in (
            (self.bank_requestor, True),
            (self.bank_admin, True),
            (self.bank_requestor_b, False),
            (self.bank_viewer, False),
            (self.other_bank_user, False),
        ):
            self._login(user)
            listing = self.url_open("/my/trucalc/bank/orders").text
            self.assertEqual(draft.order_number in listing, visible)
            detail = self.url_open(
                "/my/trucalc/bank/orders/%s/documents" % draft.order_number
            )
            self.assertEqual(detail.status_code, 200 if visible else 404)

    def test_minimal_draft_can_be_created_without_service_selection(self):
        self._login(self.bank_requestor)
        form = self.url_open("/my/trucalc/bank/orders/new")
        self.assertIn("Create Draft", form.text)
        response = self.url_open(
            "/my/trucalc/bank/orders/new",
            data={
                "csrf_token": self._csrf_token(),
                "borrower": "Minimal Portal Draft",
                "property_address": "3 Minimal Draft Way",
            },
            allow_redirects=False,
        )
        self.assertIn(response.status_code, (302, 303))
        draft = self.env["trucalc.order"].sudo().search([
            ("borrower", "=", "Minimal Portal Draft"),
            ("requestor_id", "=", self.bank_requestor.id),
        ])
        self.assertEqual(len(draft), 1)
        self.assertEqual(draft.status, "draft")
        self.assertFalse(draft.service_area_id)

    def test_surface_disclosure_and_role_controls(self):
        forbidden = (
            "Assigned Vendor", "Vendor Fee", "Review Fee", "TruCalc Fee",
            "Bidding", "Engagement", "Reviewer", "Internal Notes",
            "Vendor Delivery",
        )
        for user, can_upload in (
            (self.bank_admin, True),
            (self.bank_requestor, True),
            (self.bank_viewer, False),
        ):
            self._login(user)
            detail = self.url_open(
                "/my/trucalc/bank/orders/%s/documents" % self.order_a.order_number
            ).text
            labels = {
                " ".join(node.itertext()).strip()
                for node in etree.HTML(detail).xpath("//dt")
            }
            self.assertEqual(labels, {
                "Order Number", "Property Address", "City", "State",
                "ZIP", "County", "Service Type", "Client Due Date", "Status",
                "Inspection Contact Person", "Inspection Contact Phone",
                "Inspection Contact Email",
            })
            tree = etree.HTML(detail)
            identity = tree.xpath(
                "//div[contains(@class, 'o_trucalc_bank_request_identity')]/div"
            )
            self.assertEqual([
                " ".join(node.xpath("./div[1]//text()")).strip()
                for node in identity
            ], ["Borrower", "Loan Number", "Loan Purpose"])
            self.assertEqual(bool(tree.xpath(
                "//button[@data-bs-target='#bank-document-upload-modal']"
            )), can_upload)
            self.assertEqual(bool(tree.xpath(
                "//form[@enctype='multipart/form-data']"
                "//input[@name='document_file']"
            )), can_upload)
            for value in forbidden:
                self.assertNotIn(value, detail)

    def test_document_filtering_and_controlled_download(self):
        self._login(self.bank_viewer)
        detail = self.url_open(
            "/my/trucalc/bank/orders/%s/documents" % self.order_a.order_number
        ).text
        self.assertIn("Bank Supporting.pdf", detail)
        self.assertNotIn("Internal Only.pdf", detail)
        allowed = self.url_open(
            "/my/trucalc/bank/orders/%s/documents/%s/download"
            % (self.order_a.order_number, self.bank_document.id)
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.content, b"bank supporting")
        self.assertEqual(
            self.url_open(
                "/my/trucalc/bank/orders/%s/documents/%s/download"
                % (self.order_a.order_number, self.internal_document.id)
            ).status_code,
            404,
        )

        attachment = self.env["ir.attachment"].sudo().search([
            ("res_model", "=", "trucalc.document"),
            ("res_id", "=", self.internal_document.id),
            ("res_field", "=", "attachment"),
        ], limit=1)
        self.assertTrue(attachment)
        self.assertEqual(self.url_open("/web/content/%s" % attachment.id).status_code, 404)

    def test_draft_documents_are_creator_admin_managed_and_soft_deleted(self):
        draft = self.env["trucalc.order"].with_user(
            self.bank_requestor
        )._create_bank_draft({
            "borrower": "Document Draft", "property_address": "2 Draft Way",
        }, self.bank_requestor)
        response = self._portal_upload(
            self.bank_requestor, draft, self.tag.id,
            "Draft Supporting.pdf", b"draft supporting",
        )
        self.assertEqual(response.status_code, 200)
        document = self.env["trucalc.document"].sudo().search([
            ("order_id", "=", draft.id), ("filename", "=", "Draft Supporting.pdf"),
        ])
        self.assertEqual(len(document), 1)
        self.assertEqual(document.originating_bank_id, self.bank_a)

        for user in (self.bank_requestor, self.bank_admin):
            self._login(user)
            inventory = self.url_open(
                "/my/trucalc/bank/orders/%s/documents" % draft.order_number
            ).text
            self.assertIn("Draft Supporting.pdf", inventory)
            self.assertIn(self.tag.name, inventory)
            self.assertIn("Uploaded By", inventory)
            self.assertIn("Bank", inventory)
            self.assertNotIn("<td>%s</td>" % self.bank_requestor.name, inventory)
            self.assertIn("Uploaded Date", inventory)
            self.assertIn("Download", inventory)
            self.assertIn("Remove", inventory)
            self.assertEqual(self.url_open(
                "/my/trucalc/bank/orders/%s/documents/%s/download"
                % (draft.order_number, document.id)
            ).status_code, 200)

        for user in (
            self.bank_requestor_b, self.bank_viewer, self.other_bank_user,
        ):
            self._login(user)
            self.assertEqual(self.url_open(
                "/my/trucalc/bank/orders/%s/documents" % draft.order_number
            ).status_code, 404)

        self._login(self.bank_requestor_b)
        self.assertEqual(self.url_open(
            "/my/trucalc/bank/orders/%s/documents/%s/delete"
            % (draft.order_number, document.id),
            data={"csrf_token": self._csrf_token()},
        ).status_code, 404)
        self._login(self.bank_admin)
        deleted = self.url_open(
            "/my/trucalc/bank/orders/%s/documents/%s/delete"
            % (draft.order_number, document.id),
            data={"csrf_token": self._csrf_token()},
            allow_redirects=False,
        )
        self.assertIn(deleted.status_code, (302, 303))
        self.assertFalse(document.active)
        self.assertFalse(document.attachment)
        self.assertEqual(document.deleted_by_id, self.bank_admin)
        self.assertEqual(document.event_ids.sorted("id")[-1].event_type, "deleted")
        self.assertNotIn("Draft Supporting.pdf", self.url_open(
            "/my/trucalc/bank/orders/%s/documents" % draft.order_number
        ).text)

    def test_draft_upload_saves_current_form_values_before_document_creation(self):
        draft = self.env["trucalc.order"].with_user(
            self.bank_requestor
        )._create_bank_draft({
            "borrower": "Before Upload", "property_address": "2 Draft Way",
        }, self.bank_requestor)
        self._login(self.bank_requestor)
        response = self.url_open(
            "/my/trucalc/bank/orders/%s/documents/upload" % draft.order_number,
            data={
                "csrf_token": self._csrf_token(), "draft_action": "upload",
                "tag_id": self.tag.id,
                "borrower": "Saved During Upload",
                "property_address": "22 Current Form Way",
                "city": "Tupelo", "zip_code": "38801",
                "loan_number": "UPLOAD-SAVE-22",
                "service_area_id": str(self.service_area.id),
                "service_state_id": str(self.service_state.id),
                "service_county": self.service_area.county,
                "service_type": self.service_area.service_type,
                "property_type": "single_family",
                "inspection_contact_name": "Current Contact",
                "inspection_contact_phone": "+1 662 555 0122",
                "inspection_contact_email": "current@example.test",
                "notes": "Current unsaved browser values",
            },
            files={
                "document_file": (
                    "Saved With Draft.pdf", b"draft and document",
                    "application/pdf",
                ),
            },
            allow_redirects=False,
        )
        self.assertIn(response.status_code, (302, 303))
        draft.invalidate_recordset()
        self.assertEqual(draft.borrower, "Saved During Upload")
        self.assertEqual(draft.property_address, "22 Current Form Way")
        self.assertEqual(draft.city, "Tupelo")
        self.assertEqual(draft.service_area_id, self.service_area)
        self.assertEqual(draft.notes, "Current unsaved browser values")
        self.assertEqual(draft.inspection_contact_phone, "6625550122")
        self.assertEqual(draft.status, "draft")
        document = self.env["trucalc.document"].sudo().search([
            ("order_id", "=", draft.id),
            ("filename", "=", "Saved With Draft.pdf"),
        ])
        self.assertEqual(len(document), 1)

    def test_draft_save_upload_and_send_actions_are_isolated(self):
        draft = self.env["trucalc.order"].with_user(
            self.bank_requestor
        )._create_bank_draft({
            "borrower": "Before Actions", "property_address": "4 Action Way",
        }, self.bank_requestor)
        self._login(self.bank_requestor)
        upload_values = self._complete_draft_values(draft_action="upload")
        upload_values.update({
            "csrf_token": self._csrf_token(), "tag_id": self.tag.id,
        })
        uploaded = self.url_open(
            "/my/trucalc/bank/orders/%s/documents/upload" % draft.order_number,
            data=upload_values,
            files={"document_file": (
                "Action Isolation.pdf", b"isolated", "application/pdf",
            )},
            allow_redirects=False,
        )
        self.assertIn(uploaded.status_code, (302, 303))
        document_domain = [
            ("order_id", "=", draft.id),
            ("filename", "=", "Action Isolation.pdf"),
        ]
        self.assertEqual(
            self.env["trucalc.document"].sudo().search_count(document_domain), 1,
        )

        save_values = self._complete_draft_values(
            draft_action="save", notes="Saved without upload",
        )
        save_values["csrf_token"] = self._csrf_token()
        saved = self.url_open(
            "/my/trucalc/bank/orders/%s/draft/save" % draft.order_number,
            data=save_values, allow_redirects=False,
        )
        self.assertIn(saved.status_code, (302, 303))
        self.assertEqual(
            self.env["trucalc.document"].sudo().search_count(document_domain), 1,
        )

        send_values = self._complete_draft_values(
            draft_action="send", inspection_contact_email="",
            notes="Unsaved send failure value",
        )
        send_values["csrf_token"] = self._csrf_token()
        rejected = self.url_open(
            "/my/trucalc/bank/orders/%s/draft/send" % draft.order_number,
            data=send_values,
        )
        self.assertEqual(rejected.status_code, 200)
        self.assertIn("Inspection Contact Email is required", rejected.text)
        self.assertNotIn("already exists", rejected.text)
        self.assertIn("Unsaved send failure value", rejected.text)
        self.assertIn("(662) 555-0144", rejected.text)
        self.assertEqual(draft.status, "draft")
        self.assertEqual(
            self.env["trucalc.document"].sudo().search_count(document_domain), 1,
        )

        send_values.update({
            "csrf_token": self._csrf_token(),
            "inspection_contact_email": "action@example.test",
        })
        sent = self.url_open(
            "/my/trucalc/bank/orders/%s/draft/send" % draft.order_number,
            data=send_values, allow_redirects=False,
        )
        self.assertIn(sent.status_code, (302, 303))
        self.assertEqual(draft.status, "new")
        self.assertEqual(
            self.env["trucalc.document"].sudo().search_count(document_domain), 1,
        )
        submitted_page = self.url_open(sent.headers["Location"]).text
        self.assertIn("Action Isolation.pdf", submitted_page)
        self.assertIn("Download", submitted_page)
        self.assertNotIn("Remove", submitted_page)

    def test_draft_action_discriminator_and_upload_failure_fail_closed(self):
        draft = self.env["trucalc.order"].with_user(
            self.bank_requestor
        )._create_bank_draft({
            "borrower": "Discriminator Before",
            "property_address": "8 Discriminator Way",
        }, self.bank_requestor)
        self._login(self.bank_requestor)
        for route in ("save", "send"):
            response = self.url_open(
                "/my/trucalc/bank/orders/%s/draft/%s"
                % (draft.order_number, route),
                data={
                    "csrf_token": self._csrf_token(),
                    "draft_action": "forged",
                    "borrower": "Forged Mutation",
                    "property_address": "9 Forged Way",
                },
            )
            self.assertEqual(response.status_code, 404)
        forged_upload = self.url_open(
            "/my/trucalc/bank/orders/%s/documents/upload" % draft.order_number,
            data={
                "csrf_token": self._csrf_token(), "draft_action": "send",
                "tag_id": self.tag.id, "borrower": "Forged Upload Mutation",
                "property_address": "10 Forged Way",
            },
            files={"document_file": ("Forged.pdf", b"forged", "application/pdf")},
        )
        self.assertEqual(forged_upload.status_code, 404)
        draft.invalidate_recordset()
        self.assertEqual(draft.borrower, "Discriminator Before")

        self._portal_upload(
            self.bank_requestor, draft, self.tag.id,
            "Duplicate Retention.pdf", b"original",
        )
        failed_values = self._complete_draft_values(
            draft_action="upload", borrower="Retained Browser Borrower",
        )
        failed_values.update({
            "csrf_token": self._csrf_token(), "tag_id": self.tag.id,
        })
        failed = self.url_open(
            "/my/trucalc/bank/orders/%s/documents/upload" % draft.order_number,
            data=failed_values,
            files={"document_file": (
                "Duplicate Retention.pdf", b"duplicate", "application/pdf",
            )},
        )
        self.assertEqual(failed.status_code, 200)
        self.assertIn("Duplicate Retention.pdf", failed.text)
        self.assertIn("Retained Browser Borrower", failed.text)
        draft.invalidate_recordset()
        self.assertEqual(draft.borrower, "Discriminator Before")

    def test_generic_order_attachment_bypass_is_blocked(self):
        self._login(self.bank_requestor)
        domain = [
            ("res_model", "=", "trucalc.order"),
            ("res_id", "=", self.order_a.id),
        ]
        before = self.env["ir.attachment"].sudo().search_count(domain)
        response = self.url_open(
            "/mail/attachment/upload",
            data={
                "csrf_token": self._csrf_token(),
                "thread_id": self.order_a.id,
                "thread_model": "trucalc.order",
            },
            files={"ufile": ("Bypass.pdf", b"bypass", "application/pdf")},
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.env["ir.attachment"].sudo().search_count(domain), before)

        response = self.url_open(
            "/web/binary/upload_attachment",
            data={
                "csrf_token": self._csrf_token(),
                "model": "trucalc.order",
                "id": self.order_a.id,
            },
            files={"ufile": ("Bypass.pdf", b"bypass", "application/pdf")},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("not allowed", response.text)
        self.assertEqual(self.env["ir.attachment"].sudo().search_count(domain), before)

        with self.assertRaises(AccessError):
            self.env["ir.attachment"].with_user(self.bank_requestor).create({
                "name": "Direct.pdf", "raw": b"direct",
                "res_model": "trucalc.order", "res_id": self.order_a.id,
            })
        controlled_attachment = self.env["ir.attachment"].sudo().search([
            ("res_model", "=", "trucalc.document"),
            ("res_id", "=", self.bank_document.id),
            ("res_field", "=", "attachment"),
        ], limit=1)
        with self.assertRaises(AccessError):
            controlled_attachment.with_user(self.bank_requestor).write({
                "res_model": "trucalc.order", "res_id": self.order_a.id,
            })
        self.assertEqual(self.env["ir.attachment"].sudo().search_count(domain), before)

    def test_internal_order_mail_attachment_remains_available(self):
        self._login(self.admin)
        domain = [
            ("res_model", "=", "trucalc.order"),
            ("res_id", "=", self.order_a.id),
            ("name", "=", "Internal Chatter.txt"),
        ]
        response = self.url_open(
            "/mail/attachment/upload",
            data={
                "csrf_token": self._csrf_token(),
                "thread_id": self.order_a.id,
                "thread_model": "trucalc.order",
            },
            files={"ufile": ("Internal Chatter.txt", b"internal", "text/plain")},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.env["ir.attachment"].sudo().search_count(domain), 1)

    def test_controlled_bank_multipart_upload(self):
        before = self._document_artifact_counts(self.order_a)
        status = self.order_a.status
        lifecycle_count = len(self.order_a.lifecycle_event_ids)
        response = self._portal_upload(
            self.bank_requestor, self.order_a, self.tag.id,
            "Portal Upload.pdf", b"portal upload",
        )
        self.assertEqual(response.status_code, 200)
        document = self.env["trucalc.document"].sudo().search([
            ("order_id", "=", self.order_a.id),
            ("filename", "=", "Portal Upload.pdf"),
        ])
        self.assertEqual(len(document), 1)
        self.assertEqual(document.tag_id, self.tag)
        self.assertEqual(document.order_id, self.order_a)
        self.assertEqual(document.origin, "bank")
        self.assertTrue(document.visible_to_bank)
        self.assertEqual(document.originating_bank_id, self.bank_a)
        self.assertEqual(document.uploaded_by, self.bank_requestor)
        self.assertFalse(document.visible_before_engagement)
        self.assertFalse(document.visible_after_engagement)
        self.assertTrue(document.active)
        self.assertEqual(document.attachment, base64.b64encode(b"portal upload"))
        self.assertEqual(len(document.event_ids), 1)
        self.assertEqual(document.event_ids.event_type, "uploaded")
        self.order_a.invalidate_recordset()
        self.assertEqual(self.order_a.status, status)
        self.assertEqual(len(self.order_a.lifecycle_event_ids), lifecycle_count)
        after = self._document_artifact_counts(self.order_a)
        self.assertEqual(after, tuple(value + 1 for value in before))

    def test_shared_trucalc_document_list_download_and_revocation(self):
        self._login(self.bank_requestor)
        path = "/my/trucalc/bank/orders/%s/documents" % self.order_a.order_number
        download = "%s/%s/download" % (path, self.internal_document.id)
        page = self.url_open(path)
        self.assertNotIn("Internal Only.pdf", page.text)
        self.assertEqual(self.url_open(download).status_code, 404)

        self.internal_document.with_user(self.admin).write({"visible_to_bank": True})
        page = self.url_open(path)
        self.assertIn("Internal Only.pdf", page.text)
        self.assertIn("TruCalc", page.text)
        self.assertNotIn(self.admin.name, page.text)
        self.assertEqual(self.url_open(download).status_code, 200)

        generic = self.url_open(
            "/web/content?model=trucalc.document&id=%s&field=attachment&download=true"
            % self.internal_document.id,
        )
        self.assertIn(generic.status_code, (403, 404))

        self._login(self.other_bank_user)
        self.assertEqual(self.url_open(download).status_code, 404)
        self._login(self.bank_requestor)
        self.internal_document.with_user(self.admin).write({"visible_to_bank": False})
        self.assertNotIn("Internal Only.pdf", self.url_open(path).text)
        self.assertEqual(self.url_open(download).status_code, 404)

    def test_controlled_bank_multipart_validation_failures_are_atomic(self):
        inactive_tag = self.env["trucalc.document.tag"].with_user(self.admin).create({
            "name": "4C2 Inactive Portal Tag", "active": False,
        })
        cases = (
            (self.bank_requestor, self.order_a, 0, "Missing Tag.pdf", b"file"),
            (self.bank_requestor, self.order_a, inactive_tag.id, "Inactive Tag.pdf", b"file"),
            (self.bank_requestor, self.order_a, 999999999, "Forged Tag.pdf", b"file"),
            (self.bank_requestor, self.order_a, self.tag.id, "Invalid#.pdf", b"file"),
            (self.bank_requestor, self.order_a, self.tag.id, "Extensionless", b"file"),
            (self.bank_requestor, self.order_a, self.tag.id, "Blocked.exe", b"file"),
            (self.bank_requestor, self.order_a, self.tag.id, "Empty.pdf", b""),
            (self.bank_requestor, self.order_a, self.tag.id, "Bank Supporting.pdf", b"duplicate"),
            (self.bank_requestor, self.order_b, self.tag.id, "Cross Bank.pdf", b"file"),
            (self.bank_viewer, self.order_a, self.tag.id, "Viewer.pdf", b"file"),
        )
        before_a = self._document_artifact_counts(self.order_a)
        before_b = self._document_artifact_counts(self.order_b)
        for user, order, tag_id, filename, content in cases:
            response = self._portal_upload(user, order, tag_id, filename, content)
            self.assertIn(response.status_code, (200, 404))
        self.assertEqual(self._document_artifact_counts(self.order_a), before_a)
        self.assertEqual(self._document_artifact_counts(self.order_b), before_b)

    def test_decline_reason_visibility_and_terminal_document_guards(self):
        declined = self.order_a
        declined._controlled_lifecycle_write({
            "status": "declined",
            "decline_category": "inspection_findings",
            "decline_reason": "Synthetic inspection findings require decline.",
        })
        before_declined = self._document_artifact_counts(declined)
        self._login(self.bank_admin)
        open_orders = self.url_open(
            "/my/trucalc/bank/orders?filterby=open"
        ).text
        all_orders = self.url_open(
            "/my/trucalc/bank/orders?filterby=all"
        ).text
        self.assertNotIn(declined.order_number, open_orders)
        self.assertIn(declined.order_number, all_orders)
        detail = self.url_open(
            "/my/trucalc/bank/orders/%s/documents" % declined.order_number
        ).text
        self.assertIn("Decline Category", detail)
        self.assertIn("Inspection Findings", detail)
        self.assertIn("Synthetic inspection findings require decline.", detail)
        self.assertNotIn("bank-document-upload-modal", detail)
        response = self._portal_upload(
            self.bank_admin, declined, self.tag.id,
            "Declined Late Upload.pdf", b"blocked",
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            self._document_artifact_counts(declined), before_declined,
        )

        cancelled = self._order(
            self.bank_a, "Cancelled Upload Guard", "303 Cancelled Way",
        )
        cancelled._controlled_lifecycle_write({"status": "cancelled"})
        before_cancelled = self._document_artifact_counts(cancelled)
        cancelled_detail = self.url_open(
            "/my/trucalc/bank/orders/%s/documents" % cancelled.order_number
        ).text
        self.assertNotIn("bank-document-upload-modal", cancelled_detail)
        response = self._portal_upload(
            self.bank_admin, cancelled, self.tag.id,
            "Cancelled Late Upload.pdf", b"blocked",
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            self._document_artifact_counts(cancelled), before_cancelled,
        )

    def test_non_bank_personas_fail_closed(self):
        self.authenticate(None, None)
        self.assertIn(
            self.url_open("/my/trucalc/bank/orders", allow_redirects=False).status_code,
            (302, 303),
        )
        self._login(self.plain_portal)
        self.assertEqual(self.url_open("/my/trucalc/bank/orders").status_code, 404)
        self.assertNotIn("My TruCalc Requests", self.url_open("/my").text)

    def test_authenticated_bank_rpc_cannot_retrieve_confidential_fields(self):
        legitimate = [
            "order_number", "borrower", "property_address", "status", "due_date",
            "agreed_fee", "current_agreed_fee", "decline_category",
            "decline_reason", "notes",
        ]
        for user in (self.bank_admin, self.bank_requestor, self.bank_viewer):
            self._login(user)
            with self.subTest(user=user.login, operation="fields_get"):
                response = self._rpc(
                    "trucalc.order", "fields_get",
                    [list(self.rpc_restricted_order_fields) + legitimate],
                )
                self.assertNotIn("error", response)
                visible = set(response["result"])
                self.assertFalse(visible & set(self.rpc_restricted_order_fields))
                self.assertTrue(set(legitimate) <= visible)

            for method, args in (
                ("read", [[self.order_a.id], list(self.rpc_restricted_order_fields)]),
                ("search_read", [
                    [("id", "=", self.order_a.id)],
                    list(self.rpc_restricted_order_fields),
                ]),
            ):
                with self.subTest(user=user.login, operation=method):
                    self.assertIn(
                        "error", self._rpc("trucalc.order", method, args),
                    )

            with self.subTest(user=user.login, operation="legitimate_search_read"):
                response = self._rpc(
                    "trucalc.order", "search_read",
                    [[("id", "=", self.order_a.id)], legitimate],
                )
                self.assertNotIn("error", response)
                self.assertEqual(response["result"][0]["borrower"], self.order_a.borrower)

    def test_legacy_internal_company_user_has_no_bank_authorization(self):
        user = self.legacy_internal_bank_user
        self.assertFalse(user.share)
        self.assertTrue(user.has_group("base.group_user"))
        self.assertFalse(user.has_group("base.group_portal"))
        self.assertFalse(user.trucalc_bank_company_id)
        self.assertFalse(user._trucalc_has_bank_role())
        with self.assertRaises(AccessError):
            user._trucalc_bank_identity()

        self._login(user)
        self.assertNotIn("My TruCalc Requests", self.url_open("/my").text)
        self.assertEqual(self.url_open("/my/trucalc/bank/orders").status_code, 404)
