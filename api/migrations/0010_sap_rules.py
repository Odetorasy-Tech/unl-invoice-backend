"""
SAP rules from the real upload batches:
- rig rate location invoices use the drilling sales unit (U1110); catering U2000
- client SAP settings by invoice code (BD=BORR, HE=HELIX, RE=Renaissance, ...).
Only empty fields are filled, so values already edited in Settings -> SAP stay.
"""
from django.db import migrations, models

# codes as used in invoice numbers (UNL<code>INV...), plus older names
CLIENTS = {
    ("BD", "BORR"): dict(account_id="UNC103", sales_unit="U1110", main_product="6066", markup_product="6067",
                         no_markup_product="6067"),
    ("HE", "HELIX"): dict(account_id="UNC107", sales_unit="U1120", main_product="6060", markup_product="6073",
                          no_markup_product="6060"),
    ("RE", "REN", "RENAISSANCE", "SPDC"): dict(account_id="UNC105", sales_unit="U1110", main_product="6059",
                                               markup_product="6068", catering_product_usd="6004",
                                               catering_product_ngn="6004", rig_rate_product_usd="6002",
                                               rig_rate_product_ngn="6002"),
    ("SNEPCO",): dict(account_id="9000366", sales_unit="U1110", rig_rate_product_usd="6001", rig_rate_product_ngn="6001"),
    ("DP",): dict(account_id="UNC108"),
    ("GS",): dict(account_id="9000316"),
    ("HB",): dict(account_id="9000282"),
    ("HCMS",): dict(account_id="9000282"),
    ("HP", "H-PTP", "HPTP"): dict(account_id="9000240"),
    ("SW",): dict(account_id="9000280"),
    ("TL",): dict(account_id="9000234"),
}


def seed(apps, schema_editor):
    Client = apps.get_model("api", "Client")
    SapClientConfig = apps.get_model("api", "SapClientConfig")
    SapSettings = apps.get_model("api", "SapSettings")
    glob, _ = SapSettings.objects.get_or_create(id=1)
    if not glob.rig_rate_sales_unit:
        glob.rig_rate_sales_unit = "U1110"
        glob.save()
    for codes, values in CLIENTS.items():
        client = Client.objects.filter(code__in=codes).order_by("id").first()
        if not client:
            continue
        cfg = SapClientConfig.objects.filter(client_id=client.id).first()
        if cfg is None:
            SapClientConfig.objects.create(client_id=client.id, **values)
            continue
        changed = False
        for field, value in values.items():
            if not (getattr(cfg, field) or "").strip():
                setattr(cfg, field, value)
                changed = True
        if changed:
            cfg.save()


class Migration(migrations.Migration):
    dependencies = [("api", "0009_merge_auto_0007")]

    operations = [
        migrations.AddField(
            model_name="sapsettings",
            name="rig_rate_sales_unit",
            field=models.CharField(default="U1110", max_length=20),
        ),
        migrations.AddField(
            model_name="sapclientconfig",
            name="rig_rate_sales_unit",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
