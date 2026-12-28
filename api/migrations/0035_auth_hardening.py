from django.db import migrations, models


class Migration(migrations.Migration):
    """Failed-attempt limits for login and MFA codes, and an idle time-out for sessions."""

    dependencies = [("api", "0034_sap_send_state")]

    operations = [
        migrations.CreateModel(
            name="AuthThrottle",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("key", models.CharField(max_length=200)),
                ("at", models.DateTimeField()),
            ],
            options={"db_table": "auth_throttle"},
        ),
        migrations.AddIndex(
            model_name="auththrottle",
            index=models.Index(fields=["key", "at"], name="auth_throttle_key_at"),
        ),
        migrations.RunSQL(
            "ALTER TABLE sessions ADD COLUMN IF NOT EXISTS last_seen_at timestamptz;",
            "ALTER TABLE sessions DROP COLUMN IF EXISTS last_seen_at;",
        ),
    ]
