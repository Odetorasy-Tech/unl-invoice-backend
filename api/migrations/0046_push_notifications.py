"""Push notifications: browsers and installed apps that asked for them, and the app's VAPID keys."""
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0045_clear_stale_advice_numbers")]

    operations = [
        migrations.CreateModel(
            name="PushSubscription",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("user_id", models.CharField(db_index=True, max_length=64)),
                ("endpoint", models.TextField(unique=True)),
                ("p256dh", models.CharField(max_length=200)),
                ("auth", models.CharField(max_length=100)),
                ("device", models.CharField(blank=True, default="", max_length=200)),
                ("muted", models.JSONField(blank=True, default=list)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("last_sent_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"db_table": "push_subscriptions"},
        ),
        migrations.CreateModel(
            name="PushKeys",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("public_key", models.TextField()),
                ("private_key_encrypted", models.TextField()),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={"db_table": "push_keys"},
        ),
    ]
