"""
SAP sales units (project types) and products, with categories, so client
SAP settings are picked from lists instead of typed. Seeded from the real
upload batches. Names can be changed in Settings -> SAP.
"""
import django.db.models.deletion
from django.db import migrations, models

SALES_UNITS = [
    ("U1110", "Drilling"),
    ("U1120", "Well Services Operations"),
    ("U2000", "Catering"),
]

PRODUCTS = [
    # code, name, sales unit, categories
    ("6001", "Rig rate (SNEPCO)", "U1110", ["RIG_RATE"]),
    ("6002", "Onshore rig rate", "U1110", ["RIG_RATE"]),
    ("6066", "Drilling reimbursables", "U1110", ["REIMBURSABLE"]),
    ("6067", "Drilling markup / direct service", "U1110", ["MARKUP", "SERVICE"]),
    ("6059", "Onshore reimbursables", "U1110", ["REIMBURSABLE", "SERVICE"]),
    ("6068", "Onshore markup", "U1110", ["MARKUP"]),
    ("6060", "Well services reimbursables / service", "U1120", ["REIMBURSABLE", "SERVICE"]),
    ("6073", "Well services markup", "U1120", ["MARKUP"]),
    ("6003", "Catering (USD)", "U2000", ["CATERING"]),
    ("6004", "Catering (onshore)", "U2000", ["CATERING"]),
    ("6005", "Catering (NGN)", "U2000", ["CATERING"]),
]


def seed(apps, schema_editor):
    SapSalesUnit = apps.get_model("api", "SapSalesUnit")
    SapProduct = apps.get_model("api", "SapProduct")
    units = {}
    for code, name in SALES_UNITS:
        units[code], _ = SapSalesUnit.objects.get_or_create(code=code, defaults={"name": name})
    for code, name, unit, cats in PRODUCTS:
        SapProduct.objects.get_or_create(code=code, defaults={"name": name, "sales_unit": units[unit], "categories": cats})


class Migration(migrations.Migration):
    dependencies = [("api", "0010_sap_rules")]

    operations = [
        migrations.CreateModel(
            name="SapSalesUnit",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("code", models.CharField(max_length=20, unique=True)),
                ("name", models.CharField(max_length=100)),
                ("active", models.BooleanField(default=True)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"db_table": "sap_sales_units"},
        ),
        migrations.CreateModel(
            name="SapProduct",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("code", models.CharField(max_length=20, unique=True)),
                ("name", models.CharField(max_length=150)),
                ("categories", models.JSONField(default=list)),
                ("active", models.BooleanField(default=True)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
                ("sales_unit", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="products",
                                                 to="api.sapsalesunit")),
            ],
            options={"db_table": "sap_products"},
        ),
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
