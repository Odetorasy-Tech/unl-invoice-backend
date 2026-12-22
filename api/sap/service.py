"""
Turns invoices into SAP ByD sales-order upload files, records which went
into which batch, and reads SAP's results back.

Rules (taken from the upload files already in use):
- General invoice: client's account + sales unit. Items = main product
  (+ markup product when there is a service charge), or the no-markup
  product when there isn't. Description = invoice description (else the
  first line item). Currency = the invoice currency.
- Location invoice: client's account, location sales unit (U2000).
  One item: catering or rig-rate product for the invoice currency.
  Description: "PROVISION OF CATERING SERVICES FOR <PERIOD>" or
  "<LOCATION> RIG RATE FOR <PERIOD>".
- Quantity 1, ship-from UN1000, item type "Service - fixed price (project)".
- External reference = invoice number; file name = <invoice number>.xlsx.
"""
import calendar
import io
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from api.lib import storage
from api.models import (
    Client,
    Invoice,
    LocationInvoice,
    LocationInvoiceCateringLine,
    LocationInvoiceRateLine,
    SapClientConfig,
    SapProduct,
    SapSettings,
    SapUploadBatch,
    SapUploadItem,
)

from api.lib.calc import round2

from .upload_file import SalesOrder, SoItem, build_sales_order_file, read_sales_order_file, read_sales_order_list

LAGOS = ZoneInfo("Africa/Lagos")
DOC_INVOICE, DOC_LOCATION = "INVOICE", "LOCATION_INVOICE"


@dataclass
class Planned:
    document_type: str
    document_id: int
    invoice_number: str
    client_name: str
    order: SalesOrder | None
    problems: list
    warnings: list = field(default_factory=list)
    suggested_date: date | None = None  # bulk posting: period month-end, or the day it was made
    chosen_by_hand: bool = False  # sales unit / products picked on the invoice

    def as_json(self):
        o = self.order
        return {
            "documentType": self.document_type,
            "documentId": self.document_id,
            "invoiceNumber": self.invoice_number,
            "clientName": self.client_name,
            "problems": self.problems,
            "warnings": self.warnings,
            "suggestedDate": self.suggested_date.isoformat() if self.suggested_date else None,
            "chosenByHand": self.chosen_by_hand,
            "salesOrder": None
            if o is None
            else {
                "accountId": o.account_id,
                "salesUnit": o.sales_unit,
                "description": o.description,
                "externalReference": o.external_reference,
                "currency": o.currency,
                "postingDate": o.posting_date.isoformat(),
                "items": [
                    {
                        "productId": i.product_id,
                        "quantity": i.quantity,
                        "itemType": i.item_type,
                        "amount": float(i.amount) if i.amount is not None else None,
                    }
                    for i in o.items
                ],
            },
        }


def sap_settings() -> SapSettings:
    obj, _ = SapSettings.objects.get_or_create(id=1)
    return obj


def _pick(config_value, default_value):
    return (config_value or "").strip() or (default_value or "").strip()


_UNITS: dict = {}


def _load_units():
    """product code -> sales unit code, from Settings -> SAP -> Products."""
    _UNITS.clear()
    _UNITS.update({p.code: p.sales_unit.code for p in SapProduct.objects.select_related("sales_unit")})


def _unit_of(product_code: str) -> str:
    return _UNITS.get((product_code or "").strip(), "")


MONTHS = ["JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST", "SEPTEMBER", "OCTOBER",
          "NOVEMBER", "DECEMBER"]


def _period_month(period):
    """(year, month) of 'NOVEMBER 2026' / 'Nov 2026', else None."""
    parts = (period or "").replace(",", " ").split()
    if len(parts) < 2 or not parts[-1].isdigit():
        return None
    name = next((i for i, m in enumerate(MONTHS, start=1) if m.startswith(parts[0].upper()[:3])), None)
    return (int(parts[-1]), name) if name else None


def bulk_posting_date(inv) -> date:
    """
    Bulk posting rule (per invoice):
      made in a later month than its period -> last day of the period month
        (a November invoice made in December posts on 30 November)
      made in the period month              -> the day it was made
    Without a readable period: the invoice date (or month-end) as before.
    """
    made = inv.created_at.astimezone(LAGOS).date() if inv.created_at else datetime.now(LAGOS).date()
    pm = _period_month(getattr(inv, "period", None))
    if not pm:
        return auto_posting_date(inv.invoice_date)
    year, month = pm
    if (made.year, made.month) > (year, month):
        return date(year, month, calendar.monthrange(year, month)[1])
    return made


def _check_units(sales_unit, products, problems):
    """One sales unit per invoice: every product must belong to it."""
    for p in products:
        unit = _unit_of(p)
        if unit and sales_unit and unit != sales_unit:
            problems.append(f"Product {p} belongs to sales unit {unit}, but this invoice is in {sales_unit}")


def auto_posting_date(invoice_date, today: date | None = None) -> date:
    """
    The invoice date; but if that month is already over, the last day of the
    invoice's month (an October invoice posted in December -> 31 October).
    """
    today = today or datetime.now(LAGOS).date()
    try:
        d = date.fromisoformat(str(invoice_date)[:10])
    except ValueError:
        return today
    if (today.year, today.month) > (d.year, d.month):
        return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])
    return d


def _line_text(inv: Invoice) -> str:
    first = ((inv.line_items or [{}])[0] or {}).get("description") or ""
    return f"{first} {inv.description or ''}".strip().upper()


def invoice_shape(inv: Invoice) -> str:
    """
    'with_markup'  - reimbursement + service charge on one invoice (markup > 0)
    'markup_only'  - the markup invoice of a Reimbursable pair ("Markup on Reimbursement ...")
    'reimbursement'- the reimbursement invoice of a pair, no markup ("Reimbursement for ...")
    'service'      - a service we provide directly, no reimbursement, no markup
    """
    if (inv.markup_percent or 0) > 0 or (getattr(inv, "service_charge", 0) or 0) > 0:
        return "with_markup"
    text = _line_text(inv)
    if text.startswith("MARKUP ON"):
        return "markup_only"
    if text.startswith("REIMBURSEMENT") or text.startswith("REIMBURSABLE"):
        return "reimbursement"
    return "service"


def invoice_line_amounts(inv: Invoice, shape: str) -> list:
    """
    Net (before VAT) price of each sales order line, in the order's currency.
    with_markup: [reimbursement, markup]; anything else: [the whole net amount].
    A split invoice carries its share (split %) and the lines add up to its split amount.
    """
    factor = (Decimal(str(inv.split_percent)) / 100) if inv.is_split and inv.split_percent else Decimal(1)
    if shape == "with_markup":
        amounts = [round2(Decimal(str(inv.sub_total_a)) * factor), round2(Decimal(str(inv.service_charge)) * factor)]
    else:
        amounts = [round2(Decimal(str(inv.sub_total_b)) * factor)]
    if inv.is_split and inv.split_amount is not None:
        target = round2(inv.split_amount)
        amounts[-1] = round2(amounts[-1] + (target - sum(amounts)))
    return amounts


def is_rejected(doc) -> bool:
    """Rejected by the client and not resubmitted since. Such an invoice never goes to SAP."""
    rejected = (getattr(doc, "rejected_date", None) or "").strip()
    if not rejected:
        return False
    resubmitted = (getattr(doc, "resubmitted_date", None) or "").strip()
    return not resubmitted or resubmitted[:10] < rejected[:10]


def _rejected_problem(doc, problems):
    if is_rejected(doc):
        problems.insert(0, f"Rejected by the client on {str(doc.rejected_date)[:10]}: a rejected invoice can't be "
                           "posted. Fix it and enter the resubmitted date first.")


def invoice_defaults(inv: Invoice, cfg) -> dict:
    """What the invoice posts with when nothing is picked on it: the product of each line,
    the service charge (mark-up) product and the sales unit."""
    shape = invoice_shape(inv)
    main = (cfg.main_product if cfg else "") or ""
    markup = (cfg.markup_product if cfg else "") or ""
    direct = ((cfg.no_markup_product or cfg.main_product) if cfg else "") or ""
    line = {"with_markup": main, "reimbursement": main, "markup_only": markup}.get(shape, direct)
    unit = _unit_of(line) or (cfg.sales_unit if cfg else "") or ""
    return {"lineProduct": line, "markupProduct": markup, "salesUnit": unit}


def _plan_invoice(inv: Invoice, client: Client, cfg, glob: SapSettings, posting_date: date | None) -> Planned:
    """
    Normal invoices (BORR, HELIX, Renaissance ...). Products per client:
      main = reimbursement (BORR 6066, HELIX 6060, Renaissance 6059)
      markup = service charge (BORR 6067, HELIX 6073, Renaissance 6068)
      no_markup = a service we provide directly (BORR 6067, HELIX 6060)
    """
    problems = []
    _rejected_problem(inv, problems)
    if cfg is None or not cfg.account_id:
        problems.append(f"No SAP account ID for client {client.code}")
    shape = invoice_shape(inv)
    lines = [li or {} for li in (inv.line_items or [])]
    by_hand = bool(inv.sap_sales_unit or inv.sap_markup_product or any(li.get("sapProduct") for li in lines))
    main = cfg.main_product if cfg else ""
    markup = (inv.sap_markup_product or (cfg.markup_product if cfg else "") or "").strip()
    direct = (cfg.no_markup_product or cfg.main_product) if cfg else ""
    factor = (Decimal(str(inv.split_percent)) / 100) if inv.is_split and inv.split_percent else Decimal(1)
    pairs = []  # (product, amount)
    if any(li.get("sapProduct") for li in lines):
        # products picked per line: one sales order item per product, lines of the same product added up
        default = invoice_defaults(inv, cfg)["lineProduct"]
        grouped = {}
        for n, li in enumerate(lines, start=1):
            prod = (li.get("sapProduct") or default or "").strip()
            if not prod:
                problems.append(f"Line {n} has no SAP product (pick one on the invoice)")
                continue
            amt = Decimal(str(li.get("amount") or 0))
            grouped[prod] = grouped.get(prod, Decimal(0)) + amt
        pairs = [(p, round2(a * factor)) for p, a in grouped.items()]
        if shape == "with_markup":
            if not markup:
                problems.append("Pick the SAP product for the service charge")
            pairs.append((markup, round2(Decimal(str(inv.service_charge or 0)) * factor)))
        if pairs and inv.is_split and inv.split_amount is not None:
            target = round2(inv.split_amount)
            last = pairs[-1]
            pairs[-1] = (last[0], round2(last[1] + (target - sum(a for _, a in pairs))))
    else:
        products = []
        if cfg is not None or markup:
            if shape == "with_markup":
                products = [main, markup]
            elif shape == "markup_only":
                products = [markup]
            elif shape == "reimbursement":
                products = [main]
            else:
                products = [direct]
        if not products or not all(products):
            problems.append(f"Set the SAP products for {client.code} (Settings -> SAP), or pick them on the invoice")
        else:
            pairs = list(zip(products, invoice_line_amounts(inv, shape), strict=True))
    # One sales unit per invoice: picked on the invoice, else from the first product, else the client's
    first = pairs[0][0] if pairs else ""
    sales_unit = (inv.sap_sales_unit or "").strip() or _unit_of(first) or (cfg.sales_unit if cfg else "")
    if not sales_unit:
        problems.append("No sales unit: pick one on the invoice (SAP posting box)")
    _check_units(sales_unit, [p for p, _ in pairs], problems)
    description = (inv.description or ((inv.line_items or [{}])[0] or {}).get("description") or "").strip()
    order = None
    if not problems:
        order = SalesOrder(
            account_id=cfg.account_id,
            description=description,
            external_reference=inv.invoice_number,
            sales_unit=sales_unit,
            posting_date=posting_date or auto_posting_date(inv.invoice_date),
            currency=inv.split_currency if inv.is_split and inv.split_currency else inv.currency,
            items=[SoItem(p, 1, glob.ship_from, glob.item_type, amount=a) for p, a in pairs],
        )
    return Planned(DOC_INVOICE, inv.id, inv.invoice_number, client.name, order, problems, [],
                   suggested_date=bulk_posting_date(inv), chosen_by_hand=by_hand)


def _plan_location(
    inv: LocationInvoice, client: Client, cfg, glob: SapSettings, posting_date: date | None
) -> Planned:
    """Catering -> catering sales unit (U2000); rig rate -> rig rate sales unit (U1110, drilling)."""
    problems = []
    _rejected_problem(inv, problems)
    if cfg is None or not cfg.account_id:
        problems.append(f"No SAP account ID for client {client.code}")
    currency = (inv.currency or "USD").upper()
    product = (inv.sap_product or "").strip() or location_default_product(inv, cfg, glob)
    lines = location_lines(inv)
    if any(li.sap_product for li in lines):
        # products picked per line: one sales order item per product
        grouped = {}
        for n, li in enumerate(lines, start=1):
            prod = (li.sap_product or product or "").strip()
            if not prod:
                problems.append(f"Line {n} has no SAP product (pick one on the invoice)")
                continue
            grouped[prod] = grouped.get(prod, Decimal(0)) + Decimal(str(li.amount or 0))
        pairs = list(grouped.items())
    else:
        pairs = [(product, Decimal(1))] if product else []
    if not pairs:
        problems.append(f"Set the SAP product for {inv.kind.replace('_', ' ').lower()} invoices in {currency}")
    else:
        product = pairs[0][0]
    sales_unit = (inv.sap_sales_unit or "").strip() or location_default_unit(inv, product, cfg, glob)
    if pairs:
        _check_units(sales_unit, [p for p, _ in pairs], problems)
    if inv.kind == "CATERING":
        description = f"PROVISION OF CATERING SERVICES FOR {inv.period}".upper()
    else:
        description = f"{inv.location_name} RIG RATE FOR {inv.period}".upper()
    order = None
    if not problems:
        order = SalesOrder(
            account_id=cfg.account_id,
            description=description,
            external_reference=inv.invoice_number,
            sales_unit=sales_unit,
            posting_date=posting_date or auto_posting_date(inv.invoice_date),
            currency=currency,
            items=[SoItem(p, 1, glob.ship_from, glob.item_type, amount=a) for p, a in _share(pairs, inv.split_amount)],
        )
    return Planned(DOC_LOCATION, inv.id, inv.invoice_number, client.name, order, problems, [],
                   suggested_date=bulk_posting_date(inv),
                   chosen_by_hand=bool(inv.sap_sales_unit or inv.sap_product or any(li.sap_product for li in lines)))


def location_default_product(inv: LocationInvoice, cfg, glob) -> str:
    """The product a location invoice posts with when nothing is picked on it."""
    kind = "catering" if inv.kind == "CATERING" else "rig_rate"
    field = f"{kind}_product_{(inv.currency or 'USD').lower()}"
    return _pick(getattr(cfg, field, "") if cfg else "", getattr(glob, field, "")) or ""


def location_default_unit(inv: LocationInvoice, product: str, cfg, glob) -> str:
    """The product's sales unit; if the product is not in the catalog, the configured unit."""
    unit = _unit_of(product) if product else ""
    if unit:
        return unit
    if inv.kind == "CATERING":
        return _pick(cfg.location_sales_unit if cfg else "", glob.location_sales_unit)
    return _pick(cfg.rig_rate_sales_unit if cfg else "", glob.rig_rate_sales_unit)


def location_lines(inv: LocationInvoice) -> list:
    """Rate lines then catering lines, in their order on the invoice."""
    return (list(LocationInvoiceRateLine.objects.filter(location_invoice_id=inv.id).order_by("id"))
            + list(LocationInvoiceCateringLine.objects.filter(location_invoice_id=inv.id).order_by("id")))


def _share(pairs, total) -> list:
    """Splits `total` (this invoice's part) over the products in proportion to their line amounts;
    the last one takes the rounding, so the items add up to `total` exactly."""
    total = round2(total)
    weight = sum((w for _, w in pairs), Decimal(0))
    if len(pairs) == 1 or not weight:  # one product, or lines without amounts: all on the first
        return [(pairs[0][0], total)] + [(p, Decimal(0)) for p, _ in pairs[1:]]
    out = [(p, round2(total * w / weight)) for p, w in pairs]
    out[-1] = (out[-1][0], round2(out[-1][1] + total - sum(a for _, a in out)))
    return out


def plan(items, posting_date: date | None = None) -> list[Planned]:
    """
    items: [{"documentType": "INVOICE"|"LOCATION_INVOICE", "id": int, "postingDate"?: date}]
    Each item's own postingDate (bulk posting) wins; else posting_date; else automatic
    per invoice (see auto_posting_date).
    """
    glob = sap_settings()
    _load_units()
    inv_ids = [i["id"] for i in items if i["documentType"] == DOC_INVOICE]
    loc_ids = [i["id"] for i in items if i["documentType"] == DOC_LOCATION]
    invoices = {i.id: i for i in Invoice.objects.filter(id__in=inv_ids)}
    locs = {i.id: i for i in LocationInvoice.objects.filter(id__in=loc_ids)}
    client_ids = {i.client_id for i in invoices.values()} | {i.client_id for i in locs.values()}
    clients = {c.id: c for c in Client.objects.filter(id__in=client_ids)}
    configs = {c.client_id: c for c in SapClientConfig.objects.filter(client_id__in=client_ids)}

    out = []
    for it in items:
        if it["documentType"] == DOC_INVOICE:
            inv = invoices.get(it["id"])
            if not inv:
                out.append(Planned(DOC_INVOICE, it["id"], "?", "", None, ["Invoice not found"]))
                continue
            out.append(_plan_invoice(inv, clients[inv.client_id], configs.get(inv.client_id), glob,
                                     it.get("postingDate") or posting_date))
        else:
            inv = locs.get(it["id"])
            if not inv:
                out.append(Planned(DOC_LOCATION, it["id"], "?", "", None, ["Location invoice not found"]))
                continue
            out.append(_plan_location(inv, clients[inv.client_id], configs.get(inv.client_id), glob,
                                      it.get("postingDate") or posting_date))
    return out


def _safe(name):
    for ch in '\\/:*?"<>|':
        name = name.replace(ch, "-")
    return name


def create_batch(planned: list[Planned], posting_date: date, user_id=None):
    """Builds every file, zips them, stores the zip, records the batch. Returns (batch, zip_bytes)."""
    now = datetime.now(LAGOS).replace(tzinfo=None)
    posting_date = posting_date or now.date()  # batch record only; each file has its own date
    buf = io.BytesIO()
    records = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        seen = set()
        for p in planned:
            sender = str(uuid.uuid4()).upper()
            filename = _safe(f"{p.invoice_number}.xlsx")
            n = 2
            while filename in seen:
                filename = _safe(f"{p.invoice_number} ({n}).xlsx")
                n += 1
            seen.add(filename)
            z.writestr(filename, build_sales_order_file(p.order, now=now, sender_id=sender))
            records.append((p, filename, sender))
    data = buf.getvalue()

    with transaction.atomic():
        batch = SapUploadBatch.objects.create(
            posting_date=posting_date, created_by_user_id=user_id, file_count=len(records)
        )
        SapUploadItem.objects.bulk_create(
            [
                SapUploadItem(
                    batch=batch,
                    document_type=p.document_type,
                    document_id=p.document_id,
                    invoice_number=p.invoice_number,
                    filename=filename,
                    sender_id=sender,
                )
                for p, filename, sender in records
            ]
        )
    object_path = f"sap-uploads/SAP_Upload_Batch_{batch.id:04d}.zip"
    try:
        storage.s3().put_object(
            Bucket=settings.S3_BUCKET,
            Key=storage.private_key(object_path),
            Body=data,
            ContentType="application/zip",
        )
        batch.object_path = object_path
        batch.save(update_fields=["object_path"])
    except Exception:  # noqa: BLE001 - the download still works; only re-download later needs S3
        pass
    return batch, data


def batch_zip_name(batch: SapUploadBatch) -> str:
    return f"SAP_Upload_Batch_{batch.id:04d}_{batch.posting_date:%Y%m%d}.zip"


# ---------------------------------------------------------------- results from SAP


def _iter_files(filename: str, data: bytes):
    if filename.lower().endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for name in z.namelist():
                if name.lower().endswith(".xlsx") and not name.startswith("__MACOSX"):
                    yield name.rsplit("/", 1)[-1], z.read(name)
    elif filename.lower().endswith(".xlsx"):
        yield filename, data


def import_results(files):
    """
    files: [(filename, bytes)] - either
    - SAP's sales order list export (Sales Orders > All Orders > Export), or
    - upload files after the SAP add-in wrote the Sales Order ID back (or zips of them).
    Matching invoices get the SAP sales order number and are marked posted.
    """
    results = []
    for filename, data in files:
        for name, content in _iter_files(filename, data):
            rows = read_sales_order_list(content)
            if rows is not None:
                results += _import_list(name, rows)
                continue
            try:
                info = read_sales_order_file(content)
            except Exception:  # noqa: BLE001
                results.append({"file": name, "status": "unreadable"})
                continue
            ref, so_id = info["externalReference"], info["salesOrderId"]
            if not ref:
                results.append({"file": name, "status": "no external reference"})
                continue
            if not so_id:
                results.append({"file": name, "invoiceNumber": ref, "status": "no sales order ID yet (not uploaded?)"})
                continue
            target = _find_invoice(ref)
            if not target:
                results.append({"file": name, "invoiceNumber": ref, "status": "invoice not found"})
                continue
            results.append({"file": name, "invoiceNumber": ref, "salesOrderId": so_id, "status": _set_so(target, so_id)})
    return results


def _find_invoice(ref):
    return Invoice.objects.filter(invoice_number=ref).first() or LocationInvoice.objects.filter(invoice_number=ref).first()


def _set_so(target, so_id) -> str:
    """Never overwrites a different number already in the app."""
    current = (target.sap_sales_order_number or "").strip()
    if current and current != so_id:
        return f"not changed: app already has {current}"
    if current == so_id and target.posted:
        return "already set"
    target.sap_sales_order_number = so_id
    target.posted = True
    target.updated_at = timezone.now()
    target.save(update_fields=["sap_sales_order_number", "posted", "updated_at"])
    return "posted"


def _amount(v):
    try:
        return Decimal(str(v).replace(",", ""))
    except Exception:  # noqa: BLE001
        return None


def _import_list(name, rows):
    """One result per invoice in the app that appears in the list; other SAP rows are only counted."""
    by_ref = {}
    for r in rows:
        ref = (r.get("External Reference") or "").strip().upper()
        if ref:
            by_ref.setdefault(ref, []).append(r)
    refs = list(by_ref)
    found = {i.invoice_number.upper(): i for i in Invoice.objects.filter(invoice_number__in=refs)}
    for li in LocationInvoice.objects.filter(invoice_number__in=refs):
        found.setdefault(li.invoice_number.upper(), li)
    # invoice numbers may differ only by case
    missing = [r for r in refs if r not in found]
    if missing:
        q = Q()
        for r in missing:
            q |= Q(invoice_number__iexact=r)
        for model in (Invoice, LocationInvoice):
            for obj in model.objects.filter(q):
                found.setdefault(obj.invoice_number.upper(), obj)

    results = []
    for ref, inv in sorted(found.items()):
        live = [r for r in by_ref[ref] if (r.get("Cancellation Status") or "").lower() != "canceled"]
        if not live:
            results.append({"file": name, "invoiceNumber": inv.invoice_number, "status": "canceled in SAP"})
            continue
        pick = live
        if len(pick) > 1:  # same total and currency as the app
            total = _amount(inv.total)
            same = [
                r for r in pick
                if (r.get("Total (Currency)") or "").upper() == (inv.currency or "").upper()
                and total is not None and _amount(r.get("Total")) is not None
                and abs(_amount(r.get("Total")) - total) < 1
            ]
            pick = same or pick
        if len(pick) > 1:
            current = (inv.sap_sales_order_number or "").strip()
            ids = ", ".join(r["Sales Order ID"] for r in pick)
            results.append({
                "file": name, "invoiceNumber": inv.invoice_number, "salesOrderId": current or None,
                "status": f"check: SAP has {len(pick)} sales orders ({ids})",
            })
            continue
        so_id = pick[0]["Sales Order ID"]
        results.append({"file": name, "invoiceNumber": inv.invoice_number, "salesOrderId": so_id, "status": _set_so(inv, so_id)})
    other = len(refs) - len(found)
    if other:
        results.append({"file": name, "status": f"{other} other sales orders in the list are not invoices in the app"})
    return results
