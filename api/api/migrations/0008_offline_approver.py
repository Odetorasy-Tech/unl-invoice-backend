"""Approver who is not an app user yet: approves by email or in person; the preparer records it."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0007_email_approvals")]

    operations = [
        migrations.AlterField(
            model_name="emailapproval",
            name="approver_user_id",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="emailapproval",
            name="approver_email",
            field=models.CharField(blank=True, default="", max_length=320),
        ),
        migrations.AddField(
            model_name="emailapproval",
            name="approver_name",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
        migrations.AddField(
            model_name="emailsettings",
            name="default_approver_email",
            field=models.CharField(blank=True, default="", max_length=320),
        ),
    ]
