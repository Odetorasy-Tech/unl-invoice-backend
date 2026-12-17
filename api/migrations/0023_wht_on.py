"""What WHT is taken on (mark-up, reimbursable part, or both), per client."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0022_receipts")]

    operations = [
        migrations.AddField(
            model_name="clientpaymentsettings",
            name="wht_on",
            field=models.CharField(default="MARKUP", max_length=10),
        ),
    ]
