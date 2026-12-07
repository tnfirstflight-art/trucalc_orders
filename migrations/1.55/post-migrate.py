PRESERVED_TABLES = (
    "trucalc_document",
    "trucalc_document_event",
    "trucalc_notification_delivery",
    "trucalc_notification_delivery_audit",
)


def _assert(condition, message):
    if not condition:
        raise RuntimeError(
            "TruCalc 1.55 document visibility post-migration failed: %s" % message
        )


def _compare_snapshot(cr, table, current_json):
    snapshot = "trucalc_1_55_snapshot_%s" % table
    cr.execute("""
        SELECT count(*)
          FROM {snapshot} old
          FULL JOIN {table} current USING (id)
         WHERE old.id IS NULL OR current.id IS NULL
            OR to_jsonb(old) IS DISTINCT FROM {current_json}
    """.format(snapshot=snapshot, table=table, current_json=current_json))
    _assert(cr.fetchone()[0] == 0, "%s historical data changed" % table)


def migrate(cr, version):
    cr.execute("""
        UPDATE trucalc_document
           SET visible_to_bank = (origin = 'bank')
    """)

    cr.execute("""
        SELECT count(*)
          FROM trucalc_document
         WHERE visible_to_bank IS DISTINCT FROM (origin = 'bank')
    """)
    _assert(cr.fetchone()[0] == 0, "Bank visibility backfill is incomplete")

    _compare_snapshot(
        cr, "trucalc_document",
        "to_jsonb(current) - 'visible_to_bank'",
    )
    _compare_snapshot(
        cr, "trucalc_document_event",
        "to_jsonb(current) - 'prior_visible_to_bank' - 'new_visible_to_bank'",
    )
    _compare_snapshot(
        cr, "trucalc_notification_delivery",
        "to_jsonb(current) - 'document_event_id'",
    )
    _compare_snapshot(
        cr, "trucalc_notification_delivery_audit", "to_jsonb(current)",
    )

    cr.execute("""
        SELECT count(*)
          FROM trucalc_notification_delivery
         WHERE notification_type = 'bank.supporting_document.shared.v1'
    """)
    _assert(cr.fetchone()[0] == 0, "migration generated document-share notifications")

    for table in PRESERVED_TABLES:
        cr.execute("DROP TABLE trucalc_1_55_snapshot_%s" % table)
