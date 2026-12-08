from lxml import etree

from odoo import Command, fields
from odoo.exceptions import AccessError
from odoo.tests import HttpCase, tagged


@tagged("post_install", "-at_install", "trucalc_vendor_order_portal")
class TestVendorOrderPortal(HttpCase):
    password = "4B2B-portal-test"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin = cls.env["res.users"].with_context(no_reset_password=True).create({
            "name": "4B2B Admin",
            "login": "4b2b-admin",
            "password": cls.password,
            "group_ids": [Command.set([
                cls.env.ref("trucalc_orders.group_trucalc_admin").id
            ])],
        })
        cls.vendor_a = cls.env["trucalc.vendor"].create({
            "name": "4B2B Vendor A", "vendor_type": "appraiser",
        })
        cls.vendor_b = cls.env["trucalc.vendor"].create({
            "name": "4B2B Vendor B", "vendor_type": "appraiser",
        })
        cls.env["trucalc.vendor.fee"].create([
            {"vendor_id": cls.vendor_a.id, "service_type": "evaluation", "fee": 500},
            {"vendor_id": cls.vendor_b.id, "service_type": "evaluation", "fee": 600},
        ])
        cls.vendor_user_a = cls._create_vendor_user("a", cls.vendor_a)
        cls.vendor_user_b = cls._create_vendor_user("b", cls.vendor_b)
        cls.unmapped_vendor_user = cls._create_vendor_user("unmapped", cls.vendor_a)
        cls.env.cr.execute(
            "UPDATE res_users SET trucalc_vendor_id = NULL WHERE id = %s",
            (cls.unmapped_vendor_user.id,),
        )
        cls.unmapped_vendor_user.invalidate_recordset(["trucalc_vendor_id"])
        cls.plain_portal_user = cls.env["res.users"].with_context(
            no_reset_password=True
        ).create({
            "name": "4B2B Plain Portal",
            "login": "4b2b-plain-portal",
            "password": cls.password,
            "group_ids": [Command.set([cls.env.ref("base.group_portal").id])],
        })

    @classmethod
    def _create_vendor_user(cls, suffix, vendor):
        return cls.env["res.users"].with_context(no_reset_password=True).create({
            "name": f"4B2B Vendor User {suffix.upper()}",
            "login": f"4b2b-vendor-{suffix}",
            "password": cls.password,
            "group_ids": [Command.set([
                cls.env.ref("trucalc_orders.group_vendor_portal").id
            ])],
            "trucalc_vendor_id": vendor.id,
        })

    @classmethod
    def _authorized_order(cls, vendor, address, **overrides):
        order = cls.env["trucalc.order"].with_user(cls.admin).create({
            "borrower": f"Forbidden Borrower {address}",
            "loan_number": "FORBIDDEN-LOAN-NUMBER-%s" % address,
            "loan_purpose": "refinance",
            "loan_amount": 987654.32,
            "property_address": address,
            "city": "Memphis",
            "state": "TN",
            "zip_code": "38103",
            "company_id": cls.env.company.id,
            "service_type": "evaluation",
            "property_type": "single_family",
            "due_date": fields.Date.today(),
            "inspection_contact_name": "Authorized Contact",
            "inspection_contact_phone": "+1 901 555 0166 ext. 4",
            "inspection_contact_email": "authorized@example.test",
            **overrides,
        })
        order.with_user(cls.admin).action_accept_request()
        order.with_user(cls.admin).action_bid_requested()
        invitation = cls.env["trucalc.bid.invitation"].with_user(cls.admin).create({
            "order_id": order.id,
            "vendor_id": vendor.id,
            "response_deadline": fields.Datetime.add(fields.Datetime.now(), days=1),
        })
        projection = cls.env["trucalc.vendor.order"].sudo().search([
            ("order_number", "=", order.order_number),
            ("vendor_id", "=", vendor.id),
        ])
        return order, invitation, projection

    @classmethod
    def _engaged_order(cls, vendor, vendor_user, address):
        order, invitation, _projection = cls._authorized_order(vendor, address)
        bid = invitation.with_user(vendor_user).action_vendor_submit_response(
            "standard_terms_accepted"
        )
        bid.with_user(cls.admin)._action_confirm_engagement()
        cls.env.flush_all()
        cls.env["trucalc.vendor.order"].invalidate_model()
        projection = cls.env["trucalc.vendor.order"].with_user(vendor_user).search([
            ("order_number", "=", order.order_number),
        ])
        return order, projection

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

    def test_vendor_directory_rpc_is_tenant_isolated(self):
        fields_to_read = ["name", "email", "phone", "active", "vendor_type"]
        self._login(self.vendor_user_a)
        response = self._rpc(
            "trucalc.vendor", "search_read", [[], fields_to_read],
        )
        self.assertNotIn("error", response)
        self.assertEqual(
            [record["id"] for record in response["result"]], [self.vendor_a.id],
        )
        response = self._rpc(
            "trucalc.vendor", "search_read",
            [[("id", "=", self.vendor_b.id)], fields_to_read],
        )
        self.assertEqual(response.get("result"), [])
        response = self._rpc(
            "trucalc.vendor", "name_search", [self.vendor_b.name],
        )
        self.assertEqual(response.get("result"), [])
        self.assertIn(
            "error",
            self._rpc(
                "trucalc.vendor", "read", [[self.vendor_b.id], fields_to_read],
            ),
        )

        self._login(self.unmapped_vendor_user)
        response = self._rpc(
            "trucalc.vendor", "search_read", [[], fields_to_read],
        )
        self.assertEqual(response.get("result"), [])

    def test_anonymous_and_non_vendor_fail_closed(self):
        order, invitation, projection = self._authorized_order(
            self.vendor_a, "401 Vendor A Street"
        )
        self.authenticate(None, None)
        response = self.url_open("/my/trucalc/orders", allow_redirects=False)
        self.assertIn(response.status_code, (302, 303))

        self._login(self.plain_portal_user)
        self.assertEqual(self.url_open("/my/trucalc/orders").status_code, 404)
        self.assertEqual(
            self.url_open(f"/my/trucalc/orders/{order.order_number}").status_code,
            404,
        )

    def test_vendor_home_list_detail_and_cross_vendor_idor(self):
        order_a, invitation_a, projection_a = self._authorized_order(
            self.vendor_a, "411 Vendor A Street"
        )
        order_b, invitation_b, projection_b = self._authorized_order(
            self.vendor_b, "422 Vendor B Street"
        )

        self._login(self.vendor_user_a)
        home = self.url_open("/my").text
        self.assertIn("My TruCalc Orders", home)
        self.assertNotIn("o_trucalc_bank_portal", home)
        self.assertNotIn("o_trucalc_bank_shell", home)
        listing_a = self.url_open("/my/trucalc/orders").text
        self.assertNotIn("o_trucalc_bank_portal", listing_a)
        self.assertNotIn("o_trucalc_bank_shell", listing_a)
        self.assertIn(order_a.order_number, listing_a)
        self.assertIn("411 Vendor A Street", listing_a)
        self.assertIn("Forbidden Borrower 411 Vendor A Street", listing_a)
        self.assertNotIn(order_b.order_number, listing_a)
        self.assertNotIn("422 Vendor B Street", listing_a)
        detail_a = self.url_open(
            f"/my/trucalc/orders/{order_a.order_number}"
        ).text
        self.assertNotIn("o_trucalc_bank_portal", detail_a)
        self.assertNotIn("o_trucalc_bank_shell", detail_a)
        self.assertIn(order_a.order_number, detail_a)
        self.assertIn("411 Vendor A Street", detail_a)
        self.assertIn("Forbidden Borrower 411 Vendor A Street", detail_a)
        self.assertEqual(
            self.url_open(f"/my/trucalc/orders/{order_b.order_number}").status_code,
            404,
        )

        self._login(self.vendor_user_b)
        listing_b = self.url_open("/my/trucalc/orders").text
        self.assertIn(order_b.order_number, listing_b)
        self.assertNotIn(order_a.order_number, listing_b)
        self.assertEqual(
            self.url_open(f"/my/trucalc/orders/{order_a.order_number}").status_code,
            404,
        )

    def test_empty_missing_mapping_and_forged_context_fail_closed(self):
        order_b, invitation_b, projection_b = self._authorized_order(
            self.vendor_b, "433 Vendor B Street"
        )
        self._login(self.vendor_user_a)
        empty = self.url_open(
            "/my/trucalc/orders?default_vendor_id=%s&default_order_id=%s"
            "&allowed_company_ids=%s"
            % (self.vendor_b.id, order_b.id, order_b.company_id.id)
        ).text
        self.assertIn(
            "No active TruCalc Orders require current Vendor work.", empty,
        )
        self.assertNotIn(order_b.order_number, empty)
        self.assertNotIn("433 Vendor B Street", empty)

        projection_model = self.env["trucalc.vendor.order"].with_user(
            self.vendor_user_a
        )
        self.env.cr.execute(
            "UPDATE res_users SET trucalc_vendor_id = NULL WHERE id = %s",
            [self.vendor_user_a.id],
        )
        self.vendor_user_a.invalidate_recordset(["trucalc_vendor_id"])
        self.assertFalse(projection_model.search([]))

    def test_revocation_expiration_legacy_and_raw_model_denial(self):
        order, invitation, projection = self._authorized_order(
            self.vendor_a, "444 Revoked Street"
        )
        self._login(self.vendor_user_a)
        self.assertEqual(
            self.url_open(f"/my/trucalc/orders/{order.order_number}").status_code,
            200,
        )

        invitation.with_user(self.admin).action_revoke()
        self.assertEqual(
            self.url_open(f"/my/trucalc/orders/{order.order_number}").status_code,
            404,
        )
        self.assertNotIn(order.order_number, self.url_open("/my/trucalc/orders").text)

        expired_order, expired_invitation, expired_projection = self._authorized_order(
            self.vendor_a, "455 Expired Street"
        )
        expired_invitation.with_user(self.admin).action_set_response_deadline(
            fields.Datetime.add(fields.Datetime.now(), seconds=-1)
        )
        self.assertNotIn(
            expired_order.order_number, self.url_open("/my/trucalc/orders").text
        )
        self.assertFalse(self.env["trucalc.vendor.order"].with_user(
            self.vendor_user_a
        ).search([("order_number", "=", "TC-00005")]))
        self.assertFalse(self.env["trucalc.order"].with_user(
            self.vendor_user_a
        ).check_access_rights("read", raise_exception=False))
        self.assertFalse(self.env["trucalc.document"].with_user(
            self.vendor_user_a
        ).check_access_rights("read", raise_exception=False))

    def test_projection_is_read_only_and_rendered_output_is_safe(self):
        order, invitation, projection = self._authorized_order(
            self.vendor_a, "466 Safe Output Street"
        )
        vendor_projection = projection.with_user(self.vendor_user_a)
        with self.assertRaises(AccessError):
            vendor_projection.create({"order_number": "forged"})
        with self.assertRaises(AccessError):
            vendor_projection.write({"property_address": "forged"})
        with self.assertRaises(AccessError):
            vendor_projection.unlink()

        self._login(self.vendor_user_a)
        rendered = self.url_open(
            f"/my/trucalc/orders/{order.order_number}"
        ).text
        self.assertIn("466 Safe Output Street", rendered)
        self.assertIn("Loan Purpose", rendered)
        self.assertIn("Refinance", rendered)
        labels = {
            label.strip()
            for label in etree.HTML(rendered).xpath("//dt/text()")
            if label.strip()
        }
        self.assertFalse({"Bidding round", "Phase", "Assigned"} & labels)
        self.assertTrue({
            "Service", "Property type", "Property address",
            "Status", "Response deadline", "Standard fee",
        } <= labels)
        self.assertNotIn("Due date", labels)
        identity = etree.HTML(rendered).xpath(
            "//div[contains(@class, 'o_trucalc_vendor_request_identity')]/div"
        )
        self.assertEqual([
            " ".join(node.xpath("./div[1]//text()")).strip()
            for node in identity
        ], ["Borrower", "Loan Purpose"])
        self.assertIn("500", rendered)
        for forbidden in (
            "order_id",
            "vendor_id",
            "company_id",
            "invitation_id",
            "authorization_id",
            "attachment_ids",
            "message_ids",
            "activity_ids",
            self.vendor_b.name,
            "FORBIDDEN-LOAN-NUMBER",
            "987654.32",
        ):
            self.assertNotIn(forbidden, rendered)

    def test_list_separates_order_and_response_status_and_formats_currency(self):
        order, invitation, projection = self._authorized_order(
            self.vendor_a, "477 Response Status Street"
        )
        self._login(self.vendor_user_a)
        listing = self.url_open("/my/trucalc/orders").text
        document = etree.HTML(listing)
        headers = [" ".join(node.itertext()).strip() for node in document.xpath("//th")]
        self.assertIn("Status", headers)
        self.assertIn("Response", headers)
        self.assertNotIn("Your Response", headers)
        row = document.xpath(
            "//a[contains(@href, '%s')]/ancestor::tr[1]" % order.order_number
        )[0]
        row_text = " ".join(row.itertext())
        self.assertIn("Open for Bid", row_text)
        self.assertIn("Open for Response", row_text)

        detail = self.url_open(
            f"/my/trucalc/orders/{order.order_number}?filterby=submitted"
        ).text
        currency = order.company_id.currency_id
        self.assertIn(currency.symbol, detail)
        self.assertIn("500.00", detail)

    def test_engaged_list_detail_disclosure_actions_and_date_format(self):
        order, projection = self._engaged_order(
            self.vendor_a, self.vendor_user_a, "488 Engagement Portal Street"
        )
        self._login(self.vendor_user_a)
        listing = self.url_open("/my/trucalc/orders").text
        row = etree.HTML(listing).xpath(
            "//a[contains(@href, '%s')]/ancestor::tr[1]" % order.order_number
        )[0]
        row_text = " ".join(row.itertext())
        self.assertIn("Engaged", row_text)
        self.assertIn("Awaiting Acceptance", row_text)
        self.assertIn(order.vendor_delivery_date.strftime("%m/%d/%Y"), row_text)

        detail = self.url_open(f"/my/trucalc/orders/{order.order_number}").text
        labels = {
            label.strip()
            for label in etree.HTML(detail).xpath("//dt/text()")
            if label.strip()
        }
        self.assertTrue({
            "Vendor Engaged Date", "Vendor Delivery Date", "Agreed fee",
            "Engagement Response",
        } <= labels)
        self.assertIn(order.vendor_engaged_at.strftime("%m/%d/%Y"), detail)
        self.assertIn(order.vendor_delivery_date.strftime("%m/%d/%Y"), detail)
        self.assertIn("Accept Assignment", detail)
        self.assertIn("Request Delivery Change", detail)
        self.assertIn("Decline Assignment", detail)
        self.assertNotIn("(901) 555-0166", detail)
        for forbidden in (
            "Client Due Date", "FORBIDDEN-LOAN-NUMBER", "987654.32",
        ):
            self.assertNotIn(forbidden, detail)

        self.assertEqual(projection.engagement_response_state, "awaiting_acceptance")
        self.env.invalidate_all()
        engagement = order.sudo().engagement_ids.filtered("active")
        self.assertEqual(engagement.response_state, "awaiting_acceptance")
        self.assertFalse(engagement.event_ids)
        self.assertEqual(engagement.agreed_vendor_fee, order.vendor_fee)

        projection.action_vendor_request_delivery_change(
            fields.Date.add(order.vendor_delivery_date, days=1),
            "Focused action-preservation fixture",
        )
        projection.invalidate_recordset()
        pending_detail = self.url_open(
            f"/my/trucalc/orders/{order.order_number}?filterby=all"
        ).text
        self.assertIn(
            "TruCalc is reviewing your conditional acceptance request.",
            pending_detail,
        )
        engagement.with_user(self.admin).action_reject_delivery_change(
            "Return to the original commitment",
        )
        projection.invalidate_recordset()

        projection.action_vendor_accept_engagement()
        self.env.flush_all()
        projection.invalidate_recordset()
        accepted_detail = self.url_open(
            f"/my/trucalc/orders/{order.order_number}"
        ).text
        self.assertIn("Authorized Contact", accepted_detail)
        self.assertIn("(901) 555-0166 ext. 4", accepted_detail)
        self.assertIn('name="valuation_file"', accepted_detail)
        self.assertIn("Submit Valuation", accepted_detail)
        self.assertIn('name="vendor_invoice_file"', accepted_detail)
        self.assertIn("Submit Vendor Invoice", accepted_detail)


@tagged("post_install", "-at_install", "trucalc_vendor_bank_information")
class TestVendorBankInformation(TestVendorOrderPortal):
    def _bank_information_fixture(self):
        bank = self.env["res.company"].with_context(trucalc_test_bank_fixture=True).create({
            "name": "Phase 2.6C <Synthetic Bank>",
            "trucalc_is_bank": True,
            "trucalc_bank_active": True,
            "street": "26 Synthetic Mailing Lane",
            "street2": "Suite 600",
            "city": "Memphis",
            "state_id": self.env.ref("base.state_us_43").id,
            "zip": "38103",
            "country_id": self.env.ref("base.us").id,
        })
        self.admin.sudo().write({"company_ids": [Command.link(bank.id)]})
        requester = self.env["res.users"].with_context(no_reset_password=True).create({
            "name": "Phase 2.6C <Bank Requester>",
            "login": "phase26c-bank-requester",
            "email": f"{'long-requester' * 11}@example.test",
            "phone": "9015550198",
            "company_id": bank.id,
            "company_ids": [Command.set(bank.ids)],
            "trucalc_bank_company_id": bank.id,
            "group_ids": [Command.set([
                self.env.ref("trucalc_orders.group_bank_requestor").id,
            ])],
        })
        order, invitation, projection = self._authorized_order(
            self.vendor_a, "26 Synthetic Property Lane", company_id=bank.id,
            requestor_company_id=bank.id, requestor_id=requester.id,
        )
        return bank, requester, order, invitation, projection

    def _select_bank_information_vendor(self, order, invitation, actor):
        bid = invitation.with_user(actor).action_vendor_submit_response(
            "standard_terms_accepted"
        )
        bid.with_user(self.admin)._action_confirm_engagement()
        return self._bank_information_projection(order, actor)

    def _bank_information_projection(self, order, actor):
        self.env.flush_all()
        model = self.env["trucalc.vendor.order"].with_user(actor)
        model.invalidate_model()
        return model.search([("order_number", "=", order.order_number)], limit=1)

    def test_bank_information_order_detail_and_rpc_boundaries(self):
        bank, requester, order, invitation, _ = self._bank_information_fixture()
        route = f"/my/trucalc/orders/{order.order_number}"
        markers = (bank.name, bank.street, requester.name, requester.phone, requester.email)
        self._login(self.vendor_user_a)

        def assert_hidden(path, status=200):
            response = self.url_open(path)
            self.assertEqual(response.status_code, status)
            self.assertNotIn('id="trucalc-vendor-bank-information-title"', response.text)
            for marker in markers:
                self.assertNotIn(marker, response.text)
                self.assertNotIn(marker.replace("<", "&lt;").replace(">", "&gt;"), response.text)

        assert_hidden(route)
        projection = self._select_bank_information_vendor(order, invitation, self.vendor_user_a)
        assert_hidden(route)
        projection.action_vendor_accept_engagement()
        projection = self._bank_information_projection(order, self.vendor_user_a)
        self.assertEqual(set(projection._vendor_bank_information()), {
            "bank_name", "bank_address", "requester_name", "requester_phone", "requester_email",
        })
        html = self.url_open(route).text
        self.assertIn("Phase 2.6C &lt;Synthetic Bank&gt;", html)
        self.assertIn("Phase 2.6C &lt;Bank Requester&gt;", html)
        self.assertNotIn(bank.name, html)
        card = etree.HTML(html).xpath('//section[@aria-labelledby="trucalc-vendor-bank-information-title"]')[0]
        address = card.xpath('.//dd[contains(@class, "o_trucalc_vendor_bank_address")]')[0].text
        self.assertIn(f"{bank.street}\nSuite 600\nMemphis, {bank.state_id.code} 38103", address)
        self.assertIn(requester.email, card.xpath('.//dd')[-1].text)
        self.assertIn("Inspection Contact Person", html)
        assert_hidden("/my/trucalc/orders")

        result = self._rpc("trucalc.vendor.order", "read", [[projection.id]])
        self.assertIn("result", result)
        self.assertFalse(any(marker in str(result) for marker in markers))
        self.assertIn("error", self._rpc(
            "trucalc.vendor.order", "_vendor_bank_information", [[projection.id]],
        ))
        self.assertIn("error", self._rpc("trucalc.order", "read", [[order.id]]))
        self._login(self.vendor_user_b)
        assert_hidden(route, 404)
        self.assertFalse(projection.with_user(self.vendor_user_b)._vendor_bank_information())

    def test_bank_information_lifecycle_and_requester_provenance(self):
        bank, requester, order, invitation, _ = self._bank_information_fixture()
        actor = self.vendor_user_a
        projection = self._select_bank_information_vendor(order, invitation, actor)
        projection.action_vendor_accept_engagement()
        for status in ("engaged", "report_received", "reviewer_assigned", "under_review", "completed"):
            with self.subTest(status=status):
                order._controlled_lifecycle_write({"status": status})
                row = self._bank_information_projection(order, actor)
                self.assertEqual(row._vendor_bank_information()["requester_name"], requester.name)

        order._controlled_lifecycle_write({"status": "engaged"})
        self.env.cr.execute(
            "UPDATE trucalc_order SET requestor_id=%s, requestor_company_id=%s WHERE id=%s",
            (self.admin.id, self.admin.company_id.id, order.id),
        )
        order.invalidate_recordset(["requestor_id", "requestor_company_id"])
        row = self._bank_information_projection(order, actor)
        self.assertEqual(row._vendor_bank_information()["requester_name"], self.admin.name)
        self.assertEqual(row._vendor_bank_information()["bank_name"], bank.name)
        self.env.cr.execute(
            "UPDATE trucalc_order SET requestor_id=%s WHERE id=%s",
            (requester.id, order.id),
        )
        order.invalidate_recordset(["requestor_id"])
        self.assertFalse(row._vendor_bank_information())

        order.with_user(self.admin).action_reopen_bidding()
        self.assertFalse(self._bank_information_projection(order, actor))
        self.env.cr.execute(
            "UPDATE trucalc_order SET requestor_company_id=%s WHERE id=%s", (bank.id, order.id),
        )
        order.invalidate_recordset(["requestor_company_id"])
        replacement_invitation = self.env["trucalc.bid.invitation"].with_user(self.admin).create({
            "order_id": order.id, "vendor_id": self.vendor_b.id,
            "response_deadline": fields.Datetime.add(fields.Datetime.now(), days=1),
        })
        replacement = self._select_bank_information_vendor(
            order, replacement_invitation, self.vendor_user_b,
        )
        self.assertFalse(replacement._vendor_bank_information())
        replacement.action_vendor_accept_engagement()
        replacement = self._bank_information_projection(order, self.vendor_user_b)
        self.assertEqual(replacement._vendor_bank_information()["bank_name"], bank.name)
        self.assertFalse(self._bank_information_projection(order, actor))

    def test_bank_information_denies_cancelled_stale_and_revoked_assignments(self):
        _, _, order, invitation, _ = self._bank_information_fixture()
        actor = self.vendor_user_a
        projection = self._select_bank_information_vendor(order, invitation, actor)
        engagement = order.sudo().engagement_ids.filtered("active")
        projection.action_vendor_request_delivery_change(
            fields.Date.add(engagement.vendor_delivery_date, days=1), "Synthetic request",
        )
        self.assertFalse(projection._vendor_bank_information())
        # An authorized delivery-date decision precedes acceptance when a request is pending.
        engagement.with_user(self.admin).action_reject_delivery_change("Synthetic decision")
        projection.action_vendor_accept_engagement()
        projection = self._bank_information_projection(order, actor)
        round_number = order.bidding_round
        order._controlled_lifecycle_write({"bidding_round": round_number + 1})
        self.assertFalse(self._bank_information_projection(order, actor)._vendor_bank_information())
        order._controlled_lifecycle_write({"bidding_round": round_number})
        order._controlled_lifecycle_write({"status": "cancelled"})
        self.assertFalse(self._bank_information_projection(order, actor))
        order._controlled_lifecycle_write({"status": "engaged"})
        self.env["trucalc.order.vendor.authorization"]._deactivate(
            [("id", "=", projection.id)], "revoked",
        )
        self.assertFalse(self._bank_information_projection(order, actor))

    def test_bank_information_denies_declined_order(self):
        _, _, order, invitation, _ = self._bank_information_fixture()
        actor = self.vendor_user_a
        projection = self._select_bank_information_vendor(order, invitation, actor)
        projection.action_vendor_accept_engagement()
        self.assertTrue(self._bank_information_projection(order, actor)._vendor_bank_information())
        order.with_user(self.admin).action_decline_after_acceptance(
            "inspection_findings", "Synthetic decline", "Synthetic contact log",
        )
        self.assertFalse(self._bank_information_projection(order, actor))

    def test_bank_information_browser(self):
        bank, requester, order, invitation, _ = self._bank_information_fixture()
        route = f"/my/trucalc/orders/{order.order_number}"
        login = self.vendor_user_a.login
        hidden = """
            if (document.querySelector('.o_trucalc_vendor_bank_information')
                || document.documentElement.innerHTML.includes('26 Synthetic Mailing Lane')) {
                throw Error('Bank information disclosed before acceptance');
            }
            console.log('test successful');
        """
        for size in ("1366x768", "390x844"):
            self.browser_size = size
            self.browser_js(route, hidden, login=login)
        projection = self._select_bank_information_vendor(order, invitation, self.vendor_user_a)
        projection.action_vendor_accept_engagement()
        visible = """
            const card = document.querySelector('.o_trucalc_vendor_bank_information');
            const values = [...card.querySelectorAll('dd')];
            const labels = [...card.querySelectorAll('dt')];
            const below = values[0].getBoundingClientRect().top > labels[0].getBoundingClientRect().top;
            if (values.length !== 5 || below !== (innerWidth < 576)
                || document.documentElement.scrollWidth > innerWidth + 1
                || values.some(node => node.scrollWidth > node.clientWidth + 1)) {
                throw Error('Bank Information does not fit the viewport');
            }
            if (getComputedStyle(values[1]).whiteSpace !== 'pre-line') {
                throw Error('Bank mailing address must preserve line breaks');
            }
            card.scrollIntoView({block: 'center'});
            console.log('test successful');
        """
        for size in ("1366x768", "768x1024", "390x844"):
            with self.subTest(size=size):
                self.browser_size = size
                self.browser_js(route, visible, login=login)
        requester.write({"phone": False, "email": False})
        bank.write({"street": False, "street2": False, "city": False, "zip": False,
                    "state_id": False, "country_id": False})
        self.browser_js(route, """
            const values = [...document.querySelectorAll('.o_trucalc_vendor_bank_information dd')];
            if ([1, 3, 4].some(index => values[index]?.textContent.trim() !== 'Not provided')) {
                throw Error('Missing Bank Information values are not identified');
            }
            console.log('test successful');
        """, login=login)

    def test_vendor_bid_and_engagement_controls_browser(self):
        _, _, order, invitation, _ = self._bank_information_fixture()
        route = f"/my/trucalc/orders/{order.order_number}"
        login = self.vendor_user_a.login
        bid_code = """
            const forms = [...document.querySelectorAll('form[action$="/response"], form[action$="/decline"]')];
            if (forms.length !== 4 || document.documentElement.scrollWidth > innerWidth + 1) {
                throw Error('Bid form missing or page overflows');
            }
            for (const form of forms) {
                const submit = form.querySelector('button[type=submit]');
                submit.focus();
                if (document.activeElement !== submit || submit.getBoundingClientRect().right > innerWidth) {
                    throw Error('Bid action is unreachable');
                }
            }
            console.log('test successful');
        """
        assignment_code = """
            (async () => {
                const transition = (node, event, action) => new Promise((resolve, reject) => {
                    const timeout = setTimeout(() => reject(Error(event + ' did not fire')), 4000);
                    node.addEventListener(event, () => {
                        clearTimeout(timeout);
                        resolve();
                    }, {once: true});
                    action();
                });
                for (const id of ['accept-engagement-modal', 'delivery-change-modal', 'decline-engagement-modal']) {
                    const modal = document.getElementById(id);
                    const toggle = document.querySelector('[data-bs-target="#' + id + '"]');
                    toggle.scrollIntoView({block: 'center'});
                    await transition(modal, 'shown.bs.modal', () => toggle.click());
                    const button = modal.querySelector('button[type=submit]');
                    const bounds = modal.querySelector('.modal-dialog').getBoundingClientRect();
                    if (!modal.classList.contains('show') || !modal.contains(document.activeElement)
                        || bounds.left < -1 || bounds.right > innerWidth + 1 || !button) {
                        throw Error(id + ' is not usable');
                    }
                    await transition(modal, 'hidden.bs.modal',
                        () => modal.querySelector('[data-bs-dismiss="modal"]').click());
                }
                console.log('test successful');
            })();
        """
        sizes = ("1366x768", "768x1024", "390x844")
        for size in sizes:
            with self.subTest(size=size, phase="bid"):
                self.browser_size = size
                self.browser_js(route, bid_code, login=login)
        self._select_bank_information_vendor(order, invitation, self.vendor_user_a)
        for size in sizes:
            with self.subTest(size=size, phase="assignment"):
                self.browser_size = size
                self.browser_js(route, assignment_code, login=login, ready="document.readyState === 'complete'")
