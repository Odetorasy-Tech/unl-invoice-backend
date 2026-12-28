from django.db import migrations

TABLES = ("invoices", "location_invoices")


class Migration(migrations.Migration):
    """
    SAP send claim: SENDING while one request talks to SAP, UNCERTAIN when SAP's answer was lost
    (it may have created the order). Either one blocks another send, so an invoice never gets two
    sales orders.
    """

    dependencies = [("api", "0033_approval_attachments")]

    operations = [
        migrations.RunSQL(
            [s for t in TABLES for s in (
                f"ALTER TABLE {t} ADD COLUMN IF NOT EXISTS sap_send_state text;",
                f"ALTER TABLE {t} ADD COLUMN IF NOT EXISTS sap_send_started_at timestamptz;",
            )],
            [s for t in TABLES for s in (
                f"ALTER TABLE {t} DROP COLUMN IF EXISTS sap_send_state;",
                f"ALTER TABLE {t} DROP COLUMN IF EXISTS sap_send_started_at;",
            )],
        ),
    ]
