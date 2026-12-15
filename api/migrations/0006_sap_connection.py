"""Saved SAP ByD login for sending sales orders directly (no Excel upload)."""
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0005_document_optimization")]

    operations = [
        migrations.CreateModel(
            name="SapConnection",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("endpoint_url", models.TextField()),
                ("username", models.CharField(max_length=200)),
                ("password_enc", models.TextField()),
                ("request_element", models.CharField(default="SalesOrderBundleMaintainRequest_sync", max_length=200)),
                ("request_namespace", models.CharField(default="http://sap.com/xi/SAPGlobal20/Global", max_length=300)),
                ("soap_action", models.TextField(blank=True, default="")),
                ("connected_by_user_id", models.CharField(blank=True, max_length=64, null=True)),
                ("connected_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("last_used_at", models.DateTimeField(blank=True, null=True)),
                ("last_error", models.TextField(blank=True, null=True)),
            ],
            options={"db_table": "sap_connections"},
        ),
    ]
