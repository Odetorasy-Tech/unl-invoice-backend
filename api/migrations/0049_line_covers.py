"""Excess on one WCC / PFI line covering another line of the same document (chosen by a person)."""
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0048_invoice_line_links")]

    operations = [
        migrations.CreateModel(
            name="LineCover",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("doc_kind", models.CharField(max_length=4)),
                ("doc_id", models.IntegerField(db_index=True)),
                ("from_key", models.CharField(max_length=40)),
                ("to_key", models.CharField(max_length=40)),
                ("currency", models.CharField(max_length=3)),
                ("amount", models.DecimalField(decimal_places=2, max_digits=20)),
                ("note", models.TextField(blank=True, default="")),
                ("created_by_user_id", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("removed_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"db_table": "line_covers"},
        ),
    ]
