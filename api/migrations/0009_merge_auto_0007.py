"""
Joins the two migration branches:
- 0007_appuser_companysettings_debitnote_debitnotedocument_and_more: made by
  the "Make migrations" GitHub workflow (in the repo only), and
- 0007_email_approvals -> 0008_offline_approver: written by hand.
No database changes.
"""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("api", "0007_appuser_companysettings_debitnote_debitnotedocument_and_more"),
        ("api", "0008_offline_approver"),
    ]

    operations = []
