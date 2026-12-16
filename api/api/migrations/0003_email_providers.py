"""Email provider choice (Turbify / Microsoft 365 / ...) with a fallback, and which provider sent each email."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0002_roles_audit_automations")]

    operations = [
        migrations.AddField(
            model_name="emailsettings",
            name="provider",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
        migrations.AddField(
            model_name="emailsettings",
            name="fallback_provider",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
        migrations.AddField(
            model_name="emaillog",
            name="provider",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
    ]
