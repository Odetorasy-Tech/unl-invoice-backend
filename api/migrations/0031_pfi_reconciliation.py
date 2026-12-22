import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    """
    WCC / PFI / SE reconciliation:
    - an SE can be issued against a pro forma invoice (service_entries.pfi_id)
    - a PFI keeps the value it was raised with (invoices.pfi_value / pfi_currency), also after conversion
    - excess can be used on a WCC or a PFI (se_coverages.target_kind / pfi_id)
    - SE history (se_changes)
    - own SEs now count against their WCC by themselves once invoiced, so the old hand-made
      DIRECT covers are reversed (kept as history)
    """

    dependencies = [("api", "0030_wcc_dual_currency")]

    operations = [
        migrations.AddField("serviceentry", "pfi_id", models.IntegerField(null=True, blank=True, db_index=True)),
        migrations.AlterField("secoverage", "wcc_id", models.IntegerField(null=True, blank=True, db_index=True)),
        migrations.AddField("secoverage", "target_kind", models.CharField(max_length=3, default="WCC")),
        migrations.AddField("secoverage", "pfi_id", models.IntegerField(null=True, blank=True, db_index=True)),
        migrations.CreateModel(
            name="SeChange",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("se_id", models.IntegerField(db_index=True)),
                ("action", models.CharField(max_length=30)),
                ("detail", models.TextField(blank=True, default="")),
                ("user_id", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={"db_table": "se_changes"},
        ),
        migrations.RunSQL(
            [
                "ALTER TABLE invoices ADD COLUMN IF NOT EXISTS pfi_value numeric(20,2);",
                "ALTER TABLE invoices ADD COLUMN IF NOT EXISTS pfi_currency varchar(3);",
                # pro formas not yet converted: their value now (before VAT)
                """UPDATE invoices SET
                       pfi_currency = COALESCE(split_currency, currency),
                       pfi_value = round(CASE WHEN is_split AND split_amount IS NOT NULL THEN split_amount
                                              ELSE total - COALESCE(vat, 0) END, 2)
                   WHERE is_proforma AND pfi_value IS NULL;""",
                """UPDATE se_coverages SET reversed_at = now(),
                       reverse_reason = 'Replaced by automatic reconciliation: invoiced SEs now count against their own WCC by themselves'
                   WHERE kind = 'DIRECT' AND reversed_at IS NULL;""",
            ],
            [
                "ALTER TABLE invoices DROP COLUMN IF EXISTS pfi_value;",
                "ALTER TABLE invoices DROP COLUMN IF EXISTS pfi_currency;",
            ],
        ),
    ]
