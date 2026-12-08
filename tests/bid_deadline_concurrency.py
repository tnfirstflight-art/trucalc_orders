"""Independent-transaction CM-01C checks for a disposable local database.

Run via odoo-bin shell on trucalc_cm01_concurrency. The harness commits synthetic data.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from unittest.mock import patch

from psycopg2.errors import SerializationFailure

from odoo import Command, api, fields
from odoo.exceptions import ValidationError


assert env.cr.dbname == "trucalc_cm01_concurrency"
registry = env.registry
stamp = fields.Datetime.now().strftime("%Y%m%d%H%M%S")
manager = env["res.users"].with_context(no_reset_password=True).create({
    "name": "CM-01 Race Manager",
    "login": f"cm01-race-manager-{stamp}",
    "group_ids": [Command.set([env.ref("trucalc_orders.group_trucalc_admin").id])],
})
vendor = env["trucalc.vendor"].create({"name": f"CM-01 Race Vendor {stamp}"})
vendor_user = env["res.users"].with_context(no_reset_password=True).create({
    "name": "CM-01 Race Vendor",
    "login": f"cm01-race-vendor-{stamp}",
    "trucalc_vendor_id": vendor.id,
    "group_ids": [Command.set([env.ref("trucalc_orders.group_vendor_portal").id])],
})
env["trucalc.vendor.fee"].create({
    "vendor_id": vendor.id, "service_type": "evaluation", "fee": 350,
})
manager_id = manager.id
vendor_uid = vendor_user.id
now = fields.Datetime.now()
future = now + timedelta(days=2)
extended = future + timedelta(days=2)


def fixture(label, deadline, *, response=False, at=now):
    with patch.object(fields.Datetime, "now", return_value=at):
        order = env["trucalc.order"].with_user(manager).create({
            "borrower": f"CM-01 synthetic {label}",
            "property_address": "1 Synthetic Race Road",
            "service_type": "evaluation",
            "due_date": fields.Date.today() + timedelta(days=14),
        })
        order.action_accept_request()
        order.action_request_vendor_bids(vendor, deadline)
        invitation = order.invitation_ids
        bid = invitation.with_user(vendor_user).action_vendor_submit_response(
            "standard_terms_accepted"
        ) if response else None
    return order.id, invitation.id, bid.id if bid else None


def race(order_id, winner, contender):
    locked = Event()
    snapshot_read = Event()

    def wait(event):
        if not event.wait(15):
            raise AssertionError("Timed out coordinating local test transactions")

    def worker(operation, first):
        retries = 0
        while True:
            with registry.cursor() as cr:
                cr.execute("SET LOCAL lock_timeout = '12s'")
                local = api.Environment(cr, manager_id, {})
                order = local["trucalc.order"].browse(order_id)
                try:
                    if first:
                        order._lock_for_bid_lifecycle()
                        locked.set()
                        wait(snapshot_read)
                    elif not retries:
                        wait(locked)
                        order.read(["bidding_round", "bid_response_deadline"])
                        snapshot_read.set()
                    operation(local, order)
                    cr.commit()
                    return "ok", retries
                except SerializationFailure:
                    cr.rollback()
                    if first or retries:
                        raise
                    retries += 1
                except ValidationError:
                    cr.rollback()
                    return "rejected", retries

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(worker, winner, True)
        second = pool.submit(worker, contender, False)
        result = first.result(), second.result()
    env.cr.rollback()
    env.invalidate_all()
    return result


def extend(local, order):
    order.action_extend_bid_deadline(extended)


def verify(order_id, invitation_id, deadline, state):
    order = env["trucalc.order"].browse(order_id)
    invitation = env["trucalc.bid.invitation"].browse(invitation_id)
    assert order.bidding_round == 1
    assert order.bid_response_deadline == deadline
    assert invitation.state == state
    return order, invitation


extend_round = fixture("concurrent extensions", future)
expired = fixture("cron overlap", now - timedelta(minutes=1), at=now - timedelta(hours=1))
submit_round = fixture("response overlap", future)
award_round = fixture("award overlap", future, response=True)
env.cr.commit()

order_id, invitation_id, _ = extend_round
def stale(local, order):
    order.action_extend_bid_deadline(extended + timedelta(days=1),
                                     expected_round=1, expected_deadline=future)

results = race(order_id, extend, stale)
assert tuple(outcome for outcome, _ in results) == ("ok", "rejected"), results
_, invitation = verify(order_id, invitation_id, extended, "invited")
assert invitation._matching_bid_authorization().expires_at == extended
print("Extension versus stale extension:", results)

order_id, invitation_id, _ = expired
def cron(local, order):
    local["trucalc.bid.invitation"]._cron_expire_vendor_order_authorizations()

results = race(order_id, extend, cron)
assert tuple(outcome for outcome, _ in results) == ("ok", "ok"), results
_, invitation = verify(order_id, invitation_id, extended, "expired")
assert not invitation._matching_bid_authorization().active
assert env["trucalc.bid.audit"].search_count([
    ("invitation_id", "=", invitation_id), ("action", "=", "invitation_expired"),
]) == 1
print("Extension versus expiration cron:", results)

order_id, invitation_id, _ = submit_round
def submit(local, order):
    local["trucalc.bid.invitation"].browse(invitation_id).with_user(
        vendor_uid,
    ).action_vendor_submit_response("standard_terms_accepted")

results = race(order_id, extend, submit)
assert tuple(outcome for outcome, _ in results) == ("ok", "ok"), results
order, _ = verify(order_id, invitation_id, extended, "invited")
assert len(order.bid_ids) == 1 and order.bid_ids.status == "submitted"
print("Extension versus Vendor response:", results)

order_id, invitation_id, bid_id = award_round
def award(local, order):
    local["trucalc.bid"].browse(bid_id)._action_confirm_engagement()

results = race(order_id, award, extend)
assert tuple(outcome for outcome, _ in results) == ("ok", "rejected"), results
order, _ = verify(order_id, invitation_id, future, "closed")
assert order.status == "engaged" and order.bid_ids.status == "selected"
assert len(order.engagement_ids.filtered("active")) == 1
print("Award versus extension:", results)
