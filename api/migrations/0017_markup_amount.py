"""A set markup value on invoices, instead of a percentage."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("api", "0016_tracker_upload")]

    operations = [
        migrations.RunSQL(
            "ALTER TABLE invoices ADD COLUMN IF NOT EXISTS markup_amount numeric(20, 2) NULL;",
            "ALTER TABLE invoices DROP COLUMN IF EXISTS markup_amount;",
        ),
    ]
