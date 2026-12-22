from django.db import migrations

ISO = r"'^\d{4}-\d{2}-\d{2}'"


def _fill(table):
    # due date for documents that have none: (sent date, else invoice date) + client's payment terms
    return f"""
UPDATE {table} d SET due_date = to_char(
    left(COALESCE(NULLIF(d.resubmitted_date, ''), NULLIF(d.sent_date, ''), d.invoice_date), 10)::date
    + COALESCE(d.payment_terms_days, c.payment_terms_days, 15), 'YYYY-MM-DD')
FROM clients c
WHERE d.client_id = c.id AND (d.due_date IS NULL OR d.due_date = '')
  AND COALESCE(NULLIF(d.resubmitted_date, ''), NULLIF(d.sent_date, ''), d.invoice_date) ~ {ISO};
"""


class Migration(migrations.Migration):
    """Payment terms per invoice (empty = client's default), and a due date for every invoice."""

    dependencies = [("api", "0028_location_line_products")]

    operations = [
        migrations.RunSQL(
            [
                "ALTER TABLE invoices ADD COLUMN IF NOT EXISTS payment_terms_days integer;",
                "ALTER TABLE location_invoices ADD COLUMN IF NOT EXISTS payment_terms_days integer;",
                _fill("invoices"),
                _fill("location_invoices"),
            ],
            [
                "ALTER TABLE invoices DROP COLUMN IF EXISTS payment_terms_days;",
                "ALTER TABLE location_invoices DROP COLUMN IF EXISTS payment_terms_days;",
            ],
        ),
    ]
