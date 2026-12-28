import json

from django.db import migrations

# The values the code used before they became settings (so nothing changes on deploy).
COMPANY = {
    "legalName": "Uniterm Nigeria Limited",
    "offices": [
        {"lines": ["Plot 7C Elf Road, Off Mother Cat,", "Trans Amadi Ind. Layout",
                   "Port Harcourt, Rivers State. Nigeria", "Tel: +234(0)8152778561"],
         "email": "info@unitermintl.com", "extra": ""},
        {"lines": ["No. 13A Anifowoshe Street", "Off Adeola Odeku Street,",
                   "Victoria Island (V/I), Lagos", "+234(0)8152778561"],
         "email": "", "extra": "RC: 504498"},
    ],
    "directorsLine": "Directors: Dr. Obioha Okoroafor, Engr. Austin Omobhude",
    "formRevision": "UNL-ADMIN-FM-01 Rev.: 4 16-07-2026",
    "tinNumber": "03815261-0001",
    "vatNumber": "PHV21002504498",
    "vatRatePercent": 7.5,
    "defaultMarkupPercent": 10,
    "defaultPaymentTermsDays": 15,
    "numberPrefix": "UNL",
    "defaultClientCode": "BORR",
    "attentionLine": "Attention: Accounts Payable Department",
}
WELL = {"wellNameInBillTo": True, "rigFieldLabel": "Well Name", "showSeField": True}
CLIENTS = {
    "SNEPCO": {**WELL, "numberStyle": "NO_INV", "poLabel": "Po:", "showPeriod": False, "rigOptional": True,
               "defaultContractNo": "CW346208"},
    "REN": {**WELL, "poLabel": "Po:"},
    "ESSO": {**WELL, "tinNumber": "56-2360042", "poLabel": "PO:", "showSeBesidePo": True, "seFieldLabel": "SE Number",
             "autoPeriod": False, "periodPlaceholder": "e.g. 14.11.2024 - 27.11.2024", "defaultRig": "ERHA",
             "sites": [{"name": "ERHA", "poNumber": "4501839449/1", "contractNo": "A4028034/4600074025"},
                       {"name": "USAN", "poNumber": "45018394450/1", "contractNo": "A4026531/4600074024"}],
             "altPayees": [{"code": "HELIX", "label": "Helix Energy Solutions (HEGES, USD only)", "currency": "USD"}]},
    "HPTP": {"wellNameInBillTo": True},
    "H-PTP": {"wellNameInBillTo": True},
    "HELIX": {"rigLabel": "Vessel:", "defaultRig": "Q7000", "defaultCurrency": "USD"},
    "BD": {"defaultRig": "NATT", "currencyByType": {"PO": "NGN", "NON_PO": "USD"}},
}


def _sql_str(value) -> str:
    return "'" + json.dumps(value).replace("'", "''") + "'::jsonb"


def forwards_sql():
    out = [
        "ALTER TABLE company_settings ADD COLUMN IF NOT EXISTS profile jsonb NOT NULL DEFAULT '{}'::jsonb;",
        "ALTER TABLE clients ADD COLUMN IF NOT EXISTS invoice_profile jsonb NOT NULL DEFAULT '{}'::jsonb;",
        "ALTER TABLE invoices ADD COLUMN IF NOT EXISTS vat_rate numeric(7,4);",
        "ALTER TABLE location_invoices ADD COLUMN IF NOT EXISTS vat_rate numeric(7,4);",
        "UPDATE invoices SET vat_rate = 0.075 WHERE vat_rate IS NULL;",
        "UPDATE location_invoices SET vat_rate = 0.075 WHERE vat_rate IS NULL;",
        f"UPDATE company_settings SET profile = {_sql_str(COMPANY)} WHERE profile = '{{}}'::jsonb;",
        f"INSERT INTO company_settings (id, name, profile) SELECT 1, '', {_sql_str(COMPANY)} "
        "WHERE NOT EXISTS (SELECT 1 FROM company_settings);",
    ]
    for code, prof in CLIENTS.items():
        out.append(f"UPDATE clients SET invoice_profile = {_sql_str(prof)} "
                   f"WHERE code = '{code}' AND invoice_profile = '{{}}'::jsonb;")
    return out


class Migration(migrations.Migration):
    """Letterhead, VAT, TIN and each client's invoice layout become settings (filled with today's values)."""

    dependencies = [("api", "0035_auth_hardening")]

    operations = [
        migrations.RunSQL(
            forwards_sql(),
            [
                "ALTER TABLE company_settings DROP COLUMN IF EXISTS profile;",
                "ALTER TABLE clients DROP COLUMN IF EXISTS invoice_profile;",
                "ALTER TABLE invoices DROP COLUMN IF EXISTS vat_rate;",
                "ALTER TABLE location_invoices DROP COLUMN IF EXISTS vat_rate;",
            ],
        ),
    ]
