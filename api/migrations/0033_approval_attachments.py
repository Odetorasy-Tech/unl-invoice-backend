from django.db import migrations, models


class Migration(migrations.Migration):
    """The PDFs made in the browser for an approval request, so the approver sends exactly those files."""

    dependencies = [("api", "0032_payment_advices")]

    operations = [
        migrations.AddField(
            model_name="emailapproval",
            name="attachments",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
