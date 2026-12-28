from django.db import migrations, models


class Migration(migrations.Migration):
    """Background jobs for long requests (email, imports, SAP), so the 26 s proxy limit no longer matters."""

    dependencies = [("api", "0036_business_settings")]

    operations = [
        migrations.CreateModel(
            name="Job",
            fields=[
                ("id", models.UUIDField(primary_key=True, serialize=False)),
                ("user_id", models.CharField(max_length=64)),
                ("method", models.CharField(max_length=10)),
                ("path", models.CharField(max_length=300)),
                ("status", models.CharField(max_length=10)),
                ("http_status", models.IntegerField(blank=True, null=True)),
                ("result", models.JSONField(blank=True, null=True)),
                ("result_path", models.CharField(blank=True, max_length=400, null=True)),
                ("result_filename", models.CharField(blank=True, max_length=200, null=True)),
                ("error", models.TextField(blank=True, null=True)),
                ("idempotency_key", models.CharField(blank=True, max_length=100, null=True)),
                ("created_at", models.DateTimeField()),
                ("updated_at", models.DateTimeField()),
            ],
            options={"db_table": "jobs"},
        ),
        migrations.AddConstraint(
            model_name="job",
            constraint=models.UniqueConstraint(fields=("user_id", "idempotency_key"), name="jobs_user_key_unique"),
        ),
    ]
