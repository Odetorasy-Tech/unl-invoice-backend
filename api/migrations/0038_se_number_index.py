from django.db import migrations


class Migration(migrations.Migration):
    """
    Invoices find their service entry by the cleaned SE number (upper case, no spaces round it).
    Renaming an SE already rewrites the number on its invoices (service_entries.rename); these
    indexes make the lookups fast as the tables grow.
    """

    dependencies = [("api", "0037_jobs")]

    operations = [
        migrations.RunSQL(
            [
                "CREATE INDEX IF NOT EXISTS invoices_se_number_norm ON invoices ((upper(btrim(se_number))));",
                "CREATE INDEX IF NOT EXISTS location_invoices_se_number_norm ON location_invoices ((upper(btrim(se_number))));",
            ],
            [
                "DROP INDEX IF EXISTS invoices_se_number_norm;",
                "DROP INDEX IF EXISTS location_invoices_se_number_norm;",
            ],
        ),
    ]
