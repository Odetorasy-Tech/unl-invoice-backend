"""Daily digest choices, weekly client statements, stuck-document thresholds and a run-once log
for scheduled jobs."""
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0046_push_notifications")]

    operations = [
        migrations.AddField("automationsettings", "stuck_days", models.JSONField(blank=True, default=dict)),
        migrations.AddField("automationsettings", "digest_hour", models.IntegerField(default=7)),
        migrations.AddField("automationsettings", "statements_enabled", models.BooleanField(default=False)),
        migrations.AddField("automationsettings", "statements_weekday", models.IntegerField(default=0)),
        migrations.AddField("automationsettings", "statements_hour", models.IntegerField(default=9)),
        migrations.AddField("automationsettings", "statements_client_ids", models.JSONField(blank=True, default=list)),
        migrations.CreateModel(
            name="UserDigest",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("user_id", models.CharField(max_length=64, unique=True)),
                ("by_push", models.BooleanField(default=False)),
                ("by_email", models.BooleanField(default=False)),
                ("updated_at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={"db_table": "user_digests"},
        ),
        migrations.CreateModel(
            name="ScheduledRun",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("job", models.CharField(max_length=40)),
                ("slot", models.CharField(max_length=40)),
                ("started_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                ("result", models.JSONField(blank=True, default=dict)),
            ],
            options={"db_table": "scheduled_runs"},
        ),
        migrations.AddConstraint(
            model_name="scheduledrun",
            constraint=models.UniqueConstraint(fields=("job", "slot"), name="scheduled_run_once"),
        ),
    ]
