"""Where an SE's excess came from, line by line (api/lib/excess_lines.py)."""
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0041_sap_query_service")]

    operations = [
        migrations.CreateModel(
            name="SeExcessItem",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("se_id", models.IntegerField(db_index=True)),
                ("doc_kind", models.CharField(max_length=3)),
                ("doc_id", models.IntegerField()),
                ("wcc_line_id", models.IntegerField(blank=True, null=True)),
                ("component", models.TextField()),
                ("reason", models.CharField(default="QTY", max_length=12)),
                ("currency", models.CharField(max_length=3)),
                ("unit", models.CharField(blank=True, default="", max_length=40)),
                ("allowed_qty", models.DecimalField(blank=True, decimal_places=4, max_digits=14, null=True)),
                ("billed_qty", models.DecimalField(blank=True, decimal_places=4, max_digits=14, null=True)),
                ("excess_qty", models.DecimalField(blank=True, decimal_places=4, max_digits=14, null=True)),
                ("unit_rate", models.DecimalField(blank=True, decimal_places=4, max_digits=20, null=True)),
                ("amount", models.DecimalField(decimal_places=2, max_digits=20)),
                ("note", models.TextField(blank=True, default="")),
                ("created_by_user_id", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
                ("removed_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"db_table": "se_excess_items",
                     "indexes": [models.Index(fields=["doc_kind", "doc_id"], name="se_excess_doc_idx")]},
        ),
    ]
