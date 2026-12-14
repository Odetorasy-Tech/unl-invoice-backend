"""Stores the Microsoft account connected with "Connect my Outlook"."""
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0003_email_providers")]

    operations = [
        migrations.CreateModel(
            name="MicrosoftConnection",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("email", models.CharField(max_length=320)),
                ("display_name", models.CharField(blank=True, default="", max_length=200)),
                ("refresh_token_enc", models.TextField()),
                ("connected_by_user_id", models.CharField(blank=True, max_length=64, null=True)),
                ("connected_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("last_used_at", models.DateTimeField(blank=True, null=True)),
                ("last_error", models.TextField(blank=True, null=True)),
            ],
            options={"db_table": "microsoft_connections"},
        ),
    ]
