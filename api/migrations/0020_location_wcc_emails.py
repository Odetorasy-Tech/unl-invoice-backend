"""WCC email recipients per location, and which location a WCC was made for."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("api", "0019_invoice_source")]

    operations = [
        migrations.RunSQL(
            """
            ALTER TABLE locations ADD COLUMN IF NOT EXISTS wcc_to_emails jsonb NULL;
            ALTER TABLE locations ADD COLUMN IF NOT EXISTS wcc_cc_emails jsonb NULL;
            ALTER TABLE wccs ADD COLUMN IF NOT EXISTS location_id integer NULL;
            """,
            """
            ALTER TABLE locations DROP COLUMN IF EXISTS wcc_to_emails;
            ALTER TABLE locations DROP COLUMN IF EXISTS wcc_cc_emails;
            ALTER TABLE wccs DROP COLUMN IF EXISTS location_id;
            """,
        ),
    ]
