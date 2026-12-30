"""Lets a person say which WCC / PFI line an invoice line bills (for edited descriptions)."""
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0047_digest_statements_stuck")]

    operations = [
        migrations.CreateModel(
            name="InvoiceLineLink",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("doc_kind", models.CharField(max_length=4)),
                ("doc_id", models.IntegerField(db_index=True)),
                ("line_ref", models.CharField(max_length=60)),
                ("doc_line_key", models.CharField(blank=True, default="", max_length=40)),
                ("set_by_user_id", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={"db_table": "invoice_line_links"},
        ),
        migrations.AddConstraint(
            model_name="invoicelinelink",
            constraint=models.UniqueConstraint(fields=("doc_kind", "doc_id", "line_ref"), name="one_link_per_invoice_line"),
        ),
    ]
