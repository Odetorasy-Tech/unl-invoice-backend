"""SAP's Query Sales Orders service: its link and what its WSDL says (api/sap/lookup.py)."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0040_payment_advice_for_every_payment")]

    operations = [
        migrations.AddField("sapconnection", "query_endpoint_url", models.TextField(blank=True, default="")),
        migrations.AddField("sapconnection", "query_details", models.JSONField(blank=True, default=dict)),
    ]
