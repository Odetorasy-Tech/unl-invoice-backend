"""Where an invoice came from: empty for the app, TRACKER for one added from an uploaded tracker."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("api", "0018_tracker_clients")]

    operations = [
        migrations.RunSQL(
            "ALTER TABLE invoices ADD COLUMN IF NOT EXISTS source text NULL;",
            "ALTER TABLE invoices DROP COLUMN IF EXISTS source;",
        ),
    ]
