"""
SAP project tasks, picked per client and product (Settings -> SAP), and the
new item type "Service - fixed price without actuals" for every line.
Task IDs follow the pattern UNL-<CLIENT><DRILL|CAT|WELL>-<YEAR>; check them
against SAP and correct them in Settings -> SAP -> Project tasks.
"""
from django.db import migrations, models

TASKS = [
    ("UNL-NATTDRILL-2019", "NATT Drilling Project"),
    ("UNL-NATTCAT-2019", "NATT Catering Project"),
    ("UNL-SPDCDRILL-2020", "SPDC Land Rig Drilling Project"),
    ("UNL-SPDCCAT-2020", "SPDC Land Rig Catering Project"),
    ("UNL-SNEPCOWELL-2021", "SNEPCO Well intervention Project"),
    ("UNL-SNEPCOCAT-2020", "SNEPCO Catering Project"),
    ("UNL-HOBARKCAT-2020", "UNITERM OUTDOOR Catering Project"),
]

OLD_TYPE = "Service - fixed price (project)"
NEW_TYPE = "Service - fixed price without actuals"


def seed(apps, schema_editor):
    Task = apps.get_model("api", "SapProjectTask")
    for code, name in TASKS:
        Task.objects.get_or_create(code=code, defaults={"name": name})
    Settings = apps.get_model("api", "SapSettings")
    Settings.objects.filter(item_type=OLD_TYPE).update(item_type=NEW_TYPE)


def unseed(apps, schema_editor):
    Settings = apps.get_model("api", "SapSettings")
    Settings.objects.filter(item_type=NEW_TYPE).update(item_type=OLD_TYPE)


class Migration(migrations.Migration):
    dependencies = [("api", "0011_sap_catalog")]

    operations = [
        migrations.CreateModel(
            name="SapProjectTask",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("code", models.CharField(max_length=24, unique=True)),
                ("name", models.CharField(max_length=150)),
                ("active", models.BooleanField(default=True)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"db_table": "sap_project_tasks"},
        ),
        migrations.AddField(
            model_name="sapclientconfig",
            name="project_tasks",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AlterField(
            model_name="sapsettings",
            name="item_type",
            field=models.CharField(default="Service - fixed price without actuals", max_length=60),
        ),
        migrations.RunPython(seed, unseed),
    ]
