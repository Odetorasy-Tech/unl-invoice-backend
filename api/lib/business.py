"""
Business values that used to be typed into the code: the letterhead, VAT, the company TIN, and
each client's invoice layout and form defaults. They are stored in the database (Settings) and
migration 0036 filled them with the values the code used, so nothing changes until someone
edits them. These defaults apply only to a value that is missing.
"""
from decimal import Decimal

COMPANY_DEFAULTS = {
    "legalName": "Uniterm Nigeria Limited",
    "paymentIdPrefix": "PMT",  # payment IDs: <prefix>-<year>-0001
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

CLIENT_DEFAULTS = {
    "numberStyle": "WITH_INV",       # UNL<code>INV<yy><mm><nn>; NO_INV: UNL<code><yy><mm><nn>
    "tinNumber": "",                 # empty: the company's TIN
    "wellNameInBillTo": False,       # "Well Name" under the client's address
    "poLabel": "PO NUMBER:",
    "rigLabel": "Rig/Well Name:",    # right column label (location invoices: "Location Name:")
    "showSeBesidePo": False,         # SE number in the right column instead of the rig
    "showPeriod": True,
    "defaultCurrency": "NGN",
    "currencyByType": {},            # e.g. {"PO": "NGN", "NON_PO": "USD"}
    "defaultRig": "",
    "defaultContractNo": "",
    "sites": [],                     # [{"name", "poNumber", "contractNo"}]: pick list with defaults
    "rigFieldLabel": "Rig/Well/Vessel Name",
    "rigOptional": False,
    "showSeField": False,
    "seFieldLabel": "Service Entry",
    "autoPeriod": True,              # fill PERIOD from the invoice month
    "periodPlaceholder": "e.g. JULY 2026",
    "altPayees": [],                 # [{"code", "label", "currency"}]
}


def _merge(defaults: dict, stored) -> dict:
    out = dict(defaults)
    if isinstance(stored, dict):
        out.update({k: v for k, v in stored.items() if k in defaults and v is not None})
    return out


def company_profile() -> dict:
    from api.models import CompanySettings

    c = CompanySettings.objects.filter(id=1).first()
    out = _merge(COMPANY_DEFAULTS, getattr(c, "profile", None))
    if c and c.name and not (getattr(c, "profile", None) or {}).get("legalName"):
        out["legalName"] = c.name
    return out


def client_profile(client) -> dict:
    stored = getattr(client, "invoice_profile", None) if client is not None else None
    if stored is None and isinstance(client, dict):
        stored = client.get("invoiceProfile")
    return _merge(CLIENT_DEFAULTS, stored)


def vat_rate() -> Decimal:
    """Current VAT as a fraction (7.5 % -> 0.075)."""
    return Decimal(str(company_profile()["vatRatePercent"])) / Decimal(100)


def vat_label(rate_percent=None) -> str:
    p = company_profile()
    rate = rate_percent if rate_percent is not None else p["vatRatePercent"]
    rate_text = f"{Decimal(str(rate)).normalize():f}"
    number = f" ({p['vatNumber']})" if p["vatNumber"] else ""
    return f"{rate_text}% Vat on Sub Mark Up{number}"


def number_prefix(client_code: str, year: int, month: int, proforma=False, client=None) -> str:
    yy, mm = f"{year % 100:02d}", f"{month:02d}"
    base = f"{company_profile()['numberPrefix']}{client_code}"
    if proforma:
        return f"{base}PF{yy}{mm}"
    style = client_profile(client)["numberStyle"] if client is not None else "WITH_INV"
    return f"{base}{yy}{mm}" if style == "NO_INV" else f"{base}INV{yy}{mm}"
