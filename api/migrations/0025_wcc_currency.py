"""Exchange rate per location (with history) and the currency split of each WCC."""
from django.db import migrations, models
from django.utils import timezone


class Migration(migrations.Migration):
    dependencies = [("api", "0024_sap_choices")]

    operations = [
        migrations.RunSQL(
            """
            ALTER TABLE locations ADD COLUMN IF NOT EXISTS exchange_rate numeric(20,4) NULL;
            ALTER TABLE locations ADD COLUMN IF NOT EXISTS exchange_rate_date date NULL;
            ALTER TABLE wccs ADD COLUMN IF NOT EXISTS value_currency text NULL;
            ALTER TABLE wccs ADD COLUMN IF NOT EXISTS split_enabled boolean NOT NULL DEFAULT false;
            ALTER TABLE wccs ADD COLUMN IF NOT EXISTS split_percent numeric(7,4) NULL;
            ALTER TABLE wccs ADD COLUMN IF NOT EXISTS fx_rate numeric(20,4) NULL;
            ALTER TABLE wccs ADD COLUMN IF NOT EXISTS fx_rate_date date NULL;
            ALTER TABLE wccs ADD COLUMN IF NOT EXISTS alloc_usd numeric(20,2) NULL;
            ALTER TABLE wccs ADD COLUMN IF NOT EXISTS alloc_ngn numeric(20,2) NULL;
            """,
            """
            ALTER TABLE locations DROP COLUMN IF EXISTS exchange_rate;
            ALTER TABLE locations DROP COLUMN IF EXISTS exchange_rate_date;
            ALTER TABLE wccs DROP COLUMN IF EXISTS value_currency;
            ALTER TABLE wccs DROP COLUMN IF EXISTS split_enabled;
            ALTER TABLE wccs DROP COLUMN IF EXISTS split_percent;
            ALTER TABLE wccs DROP COLUMN IF EXISTS fx_rate;
            ALTER TABLE wccs DROP COLUMN IF EXISTS fx_rate_date;
            ALTER TABLE wccs DROP COLUMN IF EXISTS alloc_usd;
            ALTER TABLE wccs DROP COLUMN IF EXISTS alloc_ngn;
            """,
        ),
        migrations.CreateModel(
            name="LocationExchangeRate",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("location_id", models.IntegerField(db_index=True)),
                ("rate", models.DecimalField(decimal_places=4, max_digits=20)),
                ("effective_date", models.DateField()),
                ("note", models.TextField(blank=True, default="")),
                ("created_by_user_id", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(default=timezone.now)),
            ],
            options={"db_table": "location_exchange_rates"},
        ),
    ]
