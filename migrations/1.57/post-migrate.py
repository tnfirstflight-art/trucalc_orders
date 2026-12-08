import logging


_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    # Pre-1.57 extensions kept all current invitation deadlines identical.
    # A disagreement with the latest deadline audit is evidence to investigate.
    cr.execute("""
        SELECT o.id, o.order_number, o.bidding_round, count(i.id),
               count(i.response_deadline), count(DISTINCT i.response_deadline),
               min(i.response_deadline), min(i.invited_at)
          FROM trucalc_order o
     LEFT JOIN trucalc_bid_invitation i ON i.order_id = o.id
               AND i.round_number = o.bidding_round
               AND NOT i.is_legacy_reconstructed
         WHERE o.status = 'bid_requested' AND o.bidding_round > 0
               AND o.bid_response_deadline IS NULL
      GROUP BY o.id
      ORDER BY o.id
    """)
    seeded = 0
    invitation_only = 0
    unresolved = 0
    for order_id, number, round_number, invitations, dated, distinct, deadline, first in cr.fetchall():
        if not invitations:
            cr.execute("""
                SELECT EXISTS (
                    SELECT 1 FROM trucalc_bid WHERE order_id = %s AND round_number = %s
                    UNION ALL
                    SELECT 1 FROM trucalc_order_vendor_authorization
                     WHERE order_id = %s AND round_number = %s
                )
            """, (order_id, round_number, order_id, round_number))
            if not cr.fetchone()[0]:
                # A clean reopened round has no deadline until it is solicited.
                continue
        reason = None
        if not invitations or dated != invitations or distinct != 1 or not first:
            reason = "missing or conflicting invitation deadlines"
        else:
            cr.execute("""
                SELECT new_values->>'response_deadline'
                  FROM trucalc_bid_audit
                 WHERE order_id = %s AND action IN ('solicitation_created', 'deadline_extended')
                   AND (new_values->>'round_number' = %s
                        OR (new_values->>'round_number' IS NULL AND event_at >= %s))
              ORDER BY event_at DESC, id DESC LIMIT 1
            """, (order_id, str(round_number), first))
            audit = cr.fetchone()
            if audit and audit[0] != deadline.isoformat(sep=" ", timespec="seconds"):
                reason = "deadline audit differs from invitations"
            elif not audit:
                invitation_only += 1
                _logger.info("CM-01 deadline for %s round %s has unanimous invitation evidence without a deadline audit",
                             number, round_number)
        if reason:
            unresolved += 1
            _logger.warning("CM-01 deadline left unset for %s round %s: %s", number, round_number, reason)
            continue
        cr.execute(
            "UPDATE trucalc_order SET bid_response_deadline = %s WHERE id = %s AND bid_response_deadline IS NULL",
            (deadline, order_id),
        )
        seeded += cr.rowcount
    _logger.info(
        "CM-01 deadline migration: %s seeded (%s invitation-only), %s unresolved",
        seeded, invitation_only, unresolved,
    )
