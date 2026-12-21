from django.db import migrations


class Migration(migrations.Migration):
    """The Word copy option was removed: drops its column if an earlier build added it."""

    dependencies = [("api", "0026_se_coverage")]

    operations = [
        migrations.RunSQL(
            "ALTER TABLE clients DROP COLUMN IF EXISTS attach_word_copy;",
            migrations.RunSQL.noop,
        ),
    ]
