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
import io
import uuid
import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from api.lib import storage
from api.models import (
    Client,
    Invoice,
    LocationInvoice,
    SapClientConfig,
    SapSettings,
    SapUploadBatch,
    SapUploadItem,
)

from .upload_file import SalesOrder, SoItem, build_sales_order_file, read_sales_order_file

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

    def as_json(self):
        o = self.order
        return {
            "documentType": self.document_type,
            "documentId": self.document_id,
            "invoiceNumber": self.invoice_number,
            "clientName": self.client_name,
            "problems": self.problems,
            "salesOrder": None
            if o is None
            else {
                "accountId": o.account_id,
                "salesUnit": o.sales_unit,
                "description": o.description,
                "externalReference": o.external_reference,
                "currency": o.currency,
                "postingDate": o.posting_date.isoformat(),
                "items": [{"productId": i.product_id, "quantity": i.quantity} for i in o.items],
            },
        }


def sap_settings() -> SapSettings:
    obj, _ = SapSettings.objects.get_or_create(id=1)
    return obj


def _pick(config_value, default_value):
    return (config_value or "").strip() or (default_value or "").strip()


def _plan_invoice(inv: Invoice, client: Client, cfg, glob: SapSettings, posting_date: date) -> Planned:
    problems = []
    if cfg is None or not cfg.account_id:
        problems.append(f"No SAP account ID for client {client.code}")
    markup = inv.markup_percent or 0
    if cfg is not None:
        if markup > 0:
            products = [cfg.main_product, cfg.markup_product]
            if not cfg.main_product or not cfg.markup_product:
                problems.append(f"Set the main and markup SAP products for {client.code}")
        else:
            products = [cfg.no_markup_product]
            if not cfg.no_markup_product:
                problems.append(f"Set the no-markup SAP product for {client.code}")
        if not cfg.sales_unit:
            problems.append(f"Set the SAP sales unit for {client.code}")
    else:
        products = []
    first_line = ((inv.line_items or [{}])[0] or {}).get("description") or ""
    description = (inv.description or first_line).strip()
    order = None
    if not problems:
        order = SalesOrder(
            account_id=cfg.account_id,
            description=description,
            external_reference=inv.invoice_number,
            sales_unit=cfg.sales_unit,
            posting_date=posting_date,
            currency=inv.currency,
            items=[SoItem(p, 1, glob.ship_from, glob.item_type) for p in products],
        )
    return Planned(DOC_INVOICE, inv.id, inv.invoice_number, client.name, order, problems)


def _plan_location(inv: LocationInvoice, client: Client, cfg, glob: SapSettings, posting_date: date) -> Planned:
    problems = []
    if cfg is None or not cfg.account_id:
        problems.append(f"No SAP account ID for client {client.code}")
    currency = (inv.currency or "USD").upper()
    kind = "catering" if inv.kind == "CATERING" else "rig_rate"
    field = f"{kind}_product_{currency.lower()}"
    product = _pick(getattr(cfg, field, "") if cfg else "", getattr(glob, field, ""))
    if not product:
        problems.append(f"Set the SAP product for {inv.kind.replace('_', ' ').lower()} invoices in {currency}")
    sales_unit = _pick(cfg.location_sales_unit if cfg else "", glob.location_sales_unit)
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
            posting_date=posting_date,
            currency=currency,
            items=[SoItem(product, 1, glob.ship_from, glob.item_type)],
        )
    return Planned(DOC_LOCATION, inv.id, inv.invoice_number, client.name, order, problems)


def plan(items, posting_date: date) -> list[Planned]:
    """items: [{"documentType": "INVOICE"|"LOCATION_INVOICE", "id": int}]"""
    glob = sap_settings()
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
            out.append(_plan_invoice(inv, clients[inv.client_id], configs.get(inv.client_id), glob, posting_date))
        else:
            inv = locs.get(it["id"])
            if not inv:
                out.append(Planned(DOC_LOCATION, it["id"], "?", "", None, ["Location invoice not found"]))
                continue
            out.append(_plan_location(inv, clients[inv.client_id], configs.get(inv.client_id), glob, posting_date))
    return out


def _safe(name):
    for ch in '\\/:*?"<>|':
        name = name.replace(ch, "-")
    return name


def create_batch(planned: list[Planned], posting_date: date, user_id=None):
    """Builds every file, zips them, stores the zip, records the batch. Returns (batch, zip_bytes)."""
    now = datetime.now(LAGOS).replace(tzinfo=None)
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
    files: [(filename, bytes)] - .xlsx files (or zips of them) after upload in
    the SAP add-in, which writes the new Sales Order ID into each file.
    Matching invoices get the SAP sales order number and are marked posted.
    """
    results = []
    for filename, data in files:
        for name, content in _iter_files(filename, data):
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
            target = Invoice.objects.filter(invoice_number=ref).first() or LocationInvoice.objects.filter(
                invoice_number=ref
            ).first()
            if not target:
                results.append({"file": name, "invoiceNumber": ref, "status": "invoice not found"})
                continue
            target.sap_sales_order_number = so_id
            target.posted = True
            target.updated_at = timezone.now()
            target.save(update_fields=["sap_sales_order_number", "posted", "updated_at"])
            results.append({"file": name, "invoiceNumber": ref, "salesOrderId": so_id, "status": "posted"})
    return results
