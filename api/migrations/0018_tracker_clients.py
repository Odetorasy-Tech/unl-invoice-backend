"""Tracker uploads belong to the client(s) picked before uploading."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0017_markup_amount")]

    operations = [
        migrations.AddField(
            model_name="trackerimport",
            name="client_ids",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="trackerrow",
            name="client_key",
            field=models.CharField(blank=True, db_index=True, default="", max_length=100),
        ),
    ]
