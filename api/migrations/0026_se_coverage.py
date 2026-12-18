"""SE -> WCC coverage records (partial or full, direct or from excess), with history."""
from django.db import migrations, models
from django.utils import timezone


class Migration(migrations.Migration):
    dependencies = [("api", "0025_wcc_currency")]

    operations = [
        migrations.CreateModel(
            name="SeCoverage",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("se_id", models.IntegerField(db_index=True)),
                ("wcc_id", models.IntegerField(db_index=True)),
                ("kind", models.CharField(max_length=10)),
                ("se_currency", models.CharField(max_length=3)),
                ("se_amount", models.DecimalField(decimal_places=2, max_digits=20)),
                ("wcc_currency", models.CharField(max_length=3)),
                ("wcc_amount", models.DecimalField(decimal_places=2, max_digits=20)),
                ("fx_rate", models.DecimalField(blank=True, decimal_places=4, max_digits=20, null=True)),
                ("note", models.TextField(blank=True, default="")),
                ("created_by_user_id", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(default=timezone.now)),
                ("reversed_at", models.DateTimeField(blank=True, null=True)),
                ("reversed_by_user_id", models.TextField(blank=True, default="")),
                ("reverse_reason", models.TextField(blank=True, default="")),
            ],
            options={"db_table": "se_coverages"},
        ),
    ]
