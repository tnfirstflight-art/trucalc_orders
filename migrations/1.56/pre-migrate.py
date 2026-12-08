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
            "TruCalc 1.56 completion date migration aborted: %s" % message
        )


def _protected_state(cr):
    state = {}
    for key, query in PROTECTED_QUERIES.items():
        cr.execute(query)
        state[key] = list(cr.fetchone())
    return state


def _validate_completion_evidence(cr):
    cr.execute("""
        SELECT count(*)
          FROM (
                SELECT order_record.id
                  FROM trucalc_order order_record
             LEFT JOIN trucalc_order_lifecycle_event event
                    ON event.order_id = order_record.id
                   AND event.event_type = 'order_completed'
                 WHERE order_record.status = 'completed'
              GROUP BY order_record.id, order_record.company_id
                HAVING count(event.id) <> 1
                    OR bool_or(
                        event.stable_order_id IS DISTINCT FROM order_record.id
                        OR event.company_id IS DISTINCT FROM order_record.company_id
                        OR event.from_status IS DISTINCT FROM 'under_review'
                        OR event.to_status IS DISTINCT FROM 'completed'
                        OR event.event_at IS NULL
                    )
          ) invalid_completed
    """)
    _assert(
        cr.fetchone()[0] == 0,
        "a completed Order is missing one authoritative completion event",
    )
    cr.execute("""
        SELECT count(*)
          FROM trucalc_order_lifecycle_event event
          JOIN trucalc_order order_record ON order_record.id = event.order_id
         WHERE event.event_type = 'order_completed'
           AND order_record.status IS DISTINCT FROM 'completed'
    """)
    _assert(
        cr.fetchone()[0] == 0,
        "an incomplete Order has completion-event evidence",
    )


def migrate(cr, version):
    cr.execute("SELECT to_regclass(%s)", (CONTEXT_TABLE,))
    _assert(not cr.fetchone()[0], "migration context table already exists")
    _validate_completion_evidence(cr)
    protected_state = _protected_state(cr)
    cr.execute("""
        CREATE TABLE trucalc_1_56_completion_date_context (
            protected_state jsonb NOT NULL
        )
    """)
    cr.execute(
        "INSERT INTO trucalc_1_56_completion_date_context (protected_state) "
        "VALUES (%s::jsonb)",
        (json.dumps(protected_state),),
    )
