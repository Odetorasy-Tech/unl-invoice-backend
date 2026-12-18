"""SAP choices saved on the invoice: one sales unit per invoice, products per line."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("api", "0023_wht_on")]

    operations = [
        migrations.RunSQL(
            """
            ALTER TABLE invoices ADD COLUMN IF NOT EXISTS sap_sales_unit text NULL;
            ALTER TABLE invoices ADD COLUMN IF NOT EXISTS sap_markup_product text NULL;
            ALTER TABLE location_invoices ADD COLUMN IF NOT EXISTS sap_sales_unit text NULL;
            ALTER TABLE location_invoices ADD COLUMN IF NOT EXISTS sap_product text NULL;
            """,
            """
            ALTER TABLE invoices DROP COLUMN IF EXISTS sap_sales_unit;
            ALTER TABLE invoices DROP COLUMN IF EXISTS sap_markup_product;
            ALTER TABLE location_invoices DROP COLUMN IF EXISTS sap_sales_unit;
            ALTER TABLE location_invoices DROP COLUMN IF EXISTS sap_product;
            """,
        ),
    ]
