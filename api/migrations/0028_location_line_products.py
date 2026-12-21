from django.db import migrations


class Migration(migrations.Migration):
    """SAP product per location invoice line (empty = the location invoice's product)."""

    dependencies = [("api", "0027_client_word_copy")]

    operations = [
        migrations.RunSQL(
            [
                "ALTER TABLE location_invoice_rate_lines ADD COLUMN IF NOT EXISTS sap_product text;",
                "ALTER TABLE location_invoice_catering_lines ADD COLUMN IF NOT EXISTS sap_product text;",
            ],
            [
                "ALTER TABLE location_invoice_rate_lines DROP COLUMN IF EXISTS sap_product;",
                "ALTER TABLE location_invoice_catering_lines DROP COLUMN IF EXISTS sap_product;",
            ],
        ),
    ]
