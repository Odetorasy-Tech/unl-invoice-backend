from django.db import migrations


class Migration(migrations.Migration):
    """WCCs saved as one currency while their lines have amounts in both: make them dual (BOTH),
    so the other currency is covered too."""

    dependencies = [("api", "0029_invoice_payment_terms")]

    operations = [
        migrations.RunSQL(
            """
UPDATE wccs SET value_currency = 'BOTH', split_enabled = false, split_percent = NULL,
       alloc_usd = round(COALESCE(total_usd, 0), 2), alloc_ngn = round(COALESCE(total_ngn, 0), 2)
WHERE value_currency IN ('USD', 'NGN') AND NOT split_enabled
  AND COALESCE(total_usd, 0) <> 0 AND COALESCE(total_ngn, 0) <> 0;
""",
            migrations.RunSQL.noop,
        ),
    ]
