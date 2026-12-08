import json


CONTEXT_TABLE = "trucalc_1_56_completion_date_context"

PROTECTED_QUERIES = {
    "orders_without_completed_at": """
        SELECT count(*), md5(COALESCE(string_agg(
            (to_jsonb(record) - 'completed_at')::text,
            E'\n' ORDER BY id
        ), ''))
          FROM trucalc_order record
    """,
    "lifecycle_events": """
        SELECT count(*), md5(COALESCE(string_agg(
            to_jsonb(record)::text, E'\n' ORDER BY id
        ), ''))
          FROM trucalc_order_lifecycle_event record
    """,
    "bank_invoices": """
        SELECT count(*), md5(COALESCE(string_agg(
            to_jsonb(record)::text, E'\n' ORDER BY id
        ), ''))
          FROM trucalc_bank_invoice record
    """,
    "notification_deliveries": """
        SELECT count(*), md5(COALESCE(string_agg(
            to_jsonb(record)::text, E'\n' ORDER BY id
        ), ''))
          FROM trucalc_notification_delivery record
    """,
    "notification_audits": """
        SELECT count(*), md5(COALESCE(string_agg(
            to_jsonb(record)::text, E'\n' ORDER BY id
        ), ''))
          FROM trucalc_notification_delivery_audit record
    """,
    "mail_queue": """
        SELECT count(*), md5(COALESCE(string_agg(
            to_jsonb(record)::text, E'\n' ORDER BY id
        ), ''))
          FROM mail_mail record
    """,
}


def _assert(condition, message):
    if not condition:
        raise RuntimeError(
            "TruCalc 1.56 completion date post-migration failed: %s" % message
        )


def _protected_state(cr):
    state = {}
    for key, query in PROTECTED_QUERIES.items():
        cr.execute(query)
        state[key] = list(cr.fetchone())
    return state


def migrate(cr, version):
    cr.execute(
        "SELECT protected_state FROM trucalc_1_56_completion_date_context"
    )
    rows = cr.fetchall()
    _assert(len(rows) == 1, "migration context is missing or ambiguous")
    expected = rows[0][0]
    if isinstance(expected, str):
        expected = json.loads(expected)

    cr.execute("""
        UPDATE trucalc_order order_record
           SET completed_at = event.event_at
          FROM trucalc_order_lifecycle_event event
         WHERE event.order_id = order_record.id
           AND event.event_type = 'order_completed'
           AND order_record.status = 'completed'
           AND order_record.completed_at IS DISTINCT FROM event.event_at
    """)
    cr.execute("""
        UPDATE trucalc_order
           SET completed_at = NULL
         WHERE status IS DISTINCT FROM 'completed'
           AND completed_at IS NOT NULL
    """)
    cr.execute("""
        SELECT count(*)
          FROM trucalc_order order_record
     LEFT JOIN trucalc_order_lifecycle_event event
            ON event.order_id = order_record.id
           AND event.event_type = 'order_completed'
         WHERE (order_record.status = 'completed' AND (
                    event.id IS NULL
                    OR order_record.completed_at IS DISTINCT FROM event.event_at
               ))
            OR (order_record.status IS DISTINCT FROM 'completed'
                AND order_record.completed_at IS NOT NULL)
    """)
    _assert(cr.fetchone()[0] == 0, "completion timestamp backfill is incomplete")
    _assert(
        _protected_state(cr) == expected,
        "protected business, audit, invoice, notification, or mail data changed",
    )
    cr.execute("DROP TABLE trucalc_1_56_completion_date_context")
