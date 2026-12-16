"""Offline tracker upload: each upload, and every row it contained."""
from django.db import migrations, models
from django.utils import timezone


class Migration(migrations.Migration):
    dependencies = [("api", "0015_statements")]

    operations = [
        migrations.CreateModel(
            name="TrackerImport",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("filename", models.CharField(max_length=255)),
                ("uploaded_by_user_id", models.TextField(blank=True, default="")),
                ("counts", models.JSONField(blank=True, default=dict)),
                ("created_at", models.DateTimeField(default=timezone.now)),
            ],
            options={"db_table": "tracker_imports"},
        ),
        migrations.CreateModel(
            name="TrackerRow",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("tracker_import_id", models.IntegerField(db_index=True)),
                ("kind", models.CharField(db_index=True, max_length=10)),
                ("sheet_name", models.CharField(max_length=100)),
                ("row_number", models.IntegerField()),
                ("customer", models.CharField(blank=True, default="", max_length=200)),
                ("customer_key", models.CharField(blank=True, db_index=True, default="", max_length=200)),
                ("month_of_service", models.CharField(blank=True, default="", max_length=60)),
                ("service_type", models.CharField(blank=True, default="", max_length=300)),
                ("rig", models.CharField(blank=True, default="", max_length=100)),
                ("invoice_numbers", models.TextField(blank=True, default="")),
                ("matched", models.TextField(blank=True, default="")),
                ("data", models.JSONField(blank=True, default=dict)),
                ("created_at", models.DateTimeField(default=timezone.now)),
            ],
            options={"db_table": "tracker_rows"},
        ),
    ]
