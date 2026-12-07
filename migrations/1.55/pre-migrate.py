PRESERVED_TABLES = (
    "trucalc_document",
    "trucalc_document_event",
    "trucalc_notification_delivery",
    "trucalc_notification_delivery_audit",
)


def _assert(condition, message):
    if not condition:
        raise RuntimeError(
            "TruCalc 1.55 document visibility migration aborted: %s" % message
        )


def migrate(cr, version):
    cr.execute("""
        SELECT count(*)
          FROM trucalc_document document
          LEFT JOIN trucalc_order order_record ON order_record.id = document.order_id
         WHERE document.origin NOT IN ('bank', 'trucalc')
            OR document.origin IS NULL
            OR document.uploaded_by IS NULL
            OR order_record.id IS NULL
            OR document.company_id IS DISTINCT FROM order_record.company_id
            OR (
                document.origin = 'bank'
                AND (
                    document.originating_bank_id IS NULL
                    OR document.originating_bank_id IS DISTINCT FROM document.company_id
                    OR document.originating_bank_id IS DISTINCT FROM order_record.company_id
                )
            )
            OR (
                document.origin = 'trucalc'
                AND document.originating_bank_id IS NOT NULL
            )
    """)
    _assert(cr.fetchone()[0] == 0, "document provenance or tenant alignment is invalid")

    for table in PRESERVED_TABLES:
        snapshot = "trucalc_1_55_snapshot_%s" % table
        cr.execute("SELECT to_regclass(%s)", (snapshot,))
        _assert(not cr.fetchone()[0], "snapshot already exists: %s" % snapshot)
        cr.execute("CREATE TABLE %s AS SELECT * FROM %s" % (snapshot, table))
