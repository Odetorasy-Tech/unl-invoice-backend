"""Email templates for one location (WCCs and location invoices), above the client's own."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0020_location_wcc_emails")]

    operations = [
        migrations.AddField(
            model_name="emailtemplate",
            name="location_id",
            field=models.IntegerField(blank=True, null=True, db_index=True),
        ),
        migrations.RemoveConstraint(model_name="emailtemplate", name="email_templates_client_type_unique"),
        migrations.AddConstraint(
            model_name="emailtemplate",
            constraint=models.UniqueConstraint(
                fields=["client", "document_type"],
                condition=models.Q(client__isnull=False, location_id__isnull=True),
                name="email_templates_client_type_unique",
            ),
        ),
        migrations.AddConstraint(
            model_name="emailtemplate",
            constraint=models.UniqueConstraint(
                fields=["location_id", "document_type"],
                condition=models.Q(location_id__isnull=False),
                name="email_templates_location_type_unique",
            ),
        ),
    ]
