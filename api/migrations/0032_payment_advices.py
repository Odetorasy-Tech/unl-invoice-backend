import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    """Payment advices logged in the app, with our own ID (PA-2026-0001) and the documents they pay."""

    dependencies = [("api", "0031_pfi_reconciliation")]

    operations = [
        migrations.CreateModel(
            name="PaymentAdvice",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("internal_id", models.CharField(max_length=20, unique=True)),
                ("client_id", models.IntegerField(db_index=True)),
                ("client_advice_number", models.TextField(blank=True, default="", db_index=True)),
                ("advice_date", models.DateField(blank=True, null=True)),
                ("currency", models.CharField(max_length=3)),
                ("amount", models.DecimalField(decimal_places=2, default=0, max_digits=20)),
                ("receipt_id", models.IntegerField(blank=True, db_index=True, null=True)),
                ("notes", models.TextField(blank=True, default="")),
                ("cancelled_at", models.DateTimeField(blank=True, null=True)),
                ("created_by_user_id", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"db_table": "payment_advices"},
        ),
        migrations.CreateModel(
            name="PaymentAdviceItem",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("advice_id", models.IntegerField(db_index=True)),
                ("document_type", models.CharField(max_length=20)),
                ("document_id", models.IntegerField()),
                ("gross", models.DecimalField(decimal_places=2, default=0, max_digits=20)),
                ("wht", models.DecimalField(decimal_places=2, default=0, max_digits=20)),
                ("ncd", models.DecimalField(decimal_places=2, default=0, max_digits=20)),
                ("net", models.DecimalField(decimal_places=2, default=0, max_digits=20)),
            ],
            options={
                "db_table": "payment_advice_items",
                "indexes": [models.Index(fields=["document_type", "document_id"], name="pa_item_doc_idx")],
            },
        ),
    ]
