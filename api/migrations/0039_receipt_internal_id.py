"""Each payment (receipt) gets its own ID, e.g. PMT-2026-0001, for tracking and the payment report.

Existing payments are numbered in the order they were logged, per year of the date received.
The prefix comes from Settings -> Company (paymentIdPrefix), "PMT" if not set.
"""
from django.db import migrations, models


def backfill(apps, schema_editor):
    Receipt = apps.get_model("api", "Receipt")
    prefix = "PMT"
    try:
        CompanySettings = apps.get_model("api", "CompanySettings")
        c = CompanySettings.objects.first()
        profile = getattr(c, "profile", None) or {}
        prefix = (profile.get("paymentIdPrefix") or prefix).strip().upper() or "PMT"
    except Exception:  # noqa: BLE001  settings table missing or unreadable: keep the default
        pass
    counters = {}
    for r in Receipt.objects.order_by("received_date", "created_at", "id"):
        if r.internal_id:
            continue
        year = r.received_date.year
        counters[year] = counters.get(year, 0) + 1
        r.internal_id = f"{prefix}-{year}-{counters[year]:04d}"
        r.save(update_fields=["internal_id"])


class Migration(migrations.Migration):
    dependencies = [("api", "0038_se_number_index")]

    operations = [
        migrations.AddField(
            model_name="receipt",
            name="internal_id",
            field=models.CharField(blank=True, db_index=True, default="", max_length=40),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
