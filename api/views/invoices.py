import uuid
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import business, numbering
from api.lib import banks, due_dates
from api.lib import service_entries as se_lib
from api.lib.calc import D, HUNDRED, calc_invoice_totals, round2
from api.lib.errors import ApiError
from api.lib.rows import row
from api.lib.serial import dec
from api.lib.users import resolve_prepared_by
from api.lib.validate import Nullable, currency_param, int_param, parse
from api.models import Client, Invoice, InvoicePayment
from api.lib.list_export import exportable


# ---------------------------------------------------------------- bodies


class LineItemBody(serializers.Serializer):
    id = Nullable.num()
    serialNo = serializers.FloatField(required=False, allow_null=True)
    description = serializers.CharField(allow_blank=True)
    qty = serializers.FloatField()
    rate = serializers.FloatField()
    amount = serializers.FloatField(required=False)


class SplitBody(serializers.Serializer):
    percent = serializers.FloatField()
    payableIn = serializers.ChoiceField(choices=["NGN", "USD"])
    # NEW: optional - the client's default for payableIn is used if omitted.
    bankAccountId = serializers.IntegerField(required=False, allow_null=True)


class InvoiceBody(serializers.Serializer):
    invoiceNumber = serializers.CharField()
    invoiceDate = serializers.CharField()
    invoiceType = serializers.ChoiceField(choices=["PO", "NON_PO", "NONE"])
    clientId = serializers.IntegerField()
    poNumber = Nullable.str()
    nonPoRefNo = Nullable.str()
    seNumber = Nullable.str()
    preparedBy = Nullable.str()
    description = Nullable.str()
    rigWellName = serializers.CharField(allow_blank=True)
    period = serializers.CharField(allow_blank=True)
    contractNo = Nullable.str()
    currency = serializers.ChoiceField(choices=["NGN", "USD"])
    markupPercent = serializers.FloatField(required=False, min_value=0, max_value=100)
    markupAmount = serializers.DecimalField(  # set value instead of a percentage
        max_digits=20, decimal_places=2, required=False, allow_null=True, min_value=0
    )
    applyVatOnSubtotal = serializers.BooleanField()
    lineItems = LineItemBody(many=True)
    # NEW: optional - the client's default bank for `currency` is used if omitted.
    bankAccountId = serializers.IntegerField(required=False, allow_null=True)
    splits = SplitBody(many=True, required=False)
    splitCurrency = serializers.ChoiceField(choices=["NGN", "USD"], required=False, allow_null=True)
    # pro forma: no bank details, kept out of SAP/reports/tracking (create only)
    isProforma = serializers.BooleanField(required=False, default=False)
    # own payment terms (days); empty = the client's default
    paymentTermsDays = serializers.IntegerField(required=False, allow_null=True, min_value=0, max_value=3650)
    # SAP choices confirmed on the form (create only). Blank = follow the client's SAP settings.
    sapSalesUnit = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    sapMarkupProduct = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    sapLineProducts = serializers.ListField(child=serializers.CharField(allow_blank=True, allow_null=True), required=False)


class TrackingBody(serializers.Serializer):
    sentDate = Nullable.str()
    rejectedDate = Nullable.str()
    resubmittedDate = Nullable.str()
    posted = Nullable.bool()
    sapSalesOrderNumber = Nullable.str()
    sapInvoiceNumber = Nullable.str()
    paid = Nullable.bool()
    paymentAdviceNumber = Nullable.str()


class PaymentBody(serializers.Serializer):
    paymentDate = serializers.CharField()
    grossAmount = serializers.FloatField()
    vatDeducted = Nullable.num()
    whtAmount = Nullable.num()
    ncdAmount = Nullable.num()
    cabotageTaxAmount = Nullable.num()
    bankCharges = Nullable.num()
    netAmountReceived = serializers.FloatField()
    reference = Nullable.str()


# ---------------------------------------------------------------- helpers


def serialize_invoice(inv: Invoice) -> dict:
    return row(inv)


PAID_ONLY_BY_KNOCK_OFF = ("Payments are knocked off on Receive Payment. A document is paid only when its payment is knocked off there.")


def calc_due_date(base: str, days: int) -> str:
    return (date.fromisoformat(base[:10]) + timedelta(days=days)).isoformat()


def _line_items(body):
    picks = body.get("sapLineProducts") or []
    out = []
    for idx, item in enumerate(body["lineItems"]):
        li = {
            "serialNo": int(item["serialNo"]) if item.get("serialNo") is not None else idx + 1,
            "description": item["description"],
            "qty": item["qty"],
            "rate": item["rate"],
            "amount": float(D(item["qty"]) * D(item["rate"])),
        }
        prod = (picks[idx] or "").strip() if idx < len(picks) and picks[idx] else ""
        if prod:
            li["sapProduct"] = prod  # chosen on the form; otherwise the client's default is used
        out.append(li)
    return out


def _core_fields(body, line_items, markup):
    return {
        "invoice_date": body["invoiceDate"],
        "invoice_type": body["invoiceType"],
        "client_id": body["clientId"],
        "po_number": body.get("poNumber"),
        "non_po_ref_no": body.get("nonPoRefNo"),
        "se_number": body.get("seNumber"),
        "description": body.get("description"),
        "rig_well_name": body["rigWellName"],
        "period": body["period"],
        "contract_no": body.get("contractNo"),
        "currency": body["currency"],
        "markup_percent": markup,
        "markup_amount": body.get("markupAmount") or None,
        "apply_vat_on_subtotal": body["applyVatOnSubtotal"],
        "line_items": line_items,
        **({"payment_terms_days": body.get("paymentTermsDays")} if "paymentTermsDays" in body else {}),
    }


def _prepared_fields(prepared):
    return {
        "prepared_by": prepared["prepared_by"],
        "prepared_by_position": prepared["prepared_by_position"],
        "prepared_by_signature": prepared["prepared_by_signature"],
    }


def _validate_splits(splits):
    if not splits:
        return "At least one split is required"
    total = round2(sum((D(s["percent"]) for s in splits), D(0)))
    if total != 100:
        return f"Payment splits must total 100%. Current total: {float(total):g}%."
    return None


def _split_invoice_number(base_number, index, count):
    """Same rule as before: siblings get consecutive 2-digit endings."""
    if count <= 1:
        return base_number
    ending = int(base_number[-2:]) if base_number[-2:].isdigit() else 0
    return f"{base_number[:-2]}{str(ending + index).zfill(2)}"


def amount_due(inv: Invoice):
    """A split invoice's own portion is splitAmount + vat; otherwise total."""
    if inv.is_split:
        return D(inv.split_amount or 0) + D(inv.vat)
    return D(inv.total)


# ---------------------------------------------------------------- list / create


@api_view(["GET", "POST"])
@exportable("invoices")
def invoices(request):
    if request.method == "GET":
        p = request.query_params
        if p.get("proforma") == "true":
            qs = Invoice.all_objects.filter(is_proforma=True).order_by("-created_at")
        else:
            qs = Invoice.objects.order_by("-created_at")
        if p.get("type") in ("PO", "NON_PO", "NONE"):
            qs = qs.filter(invoice_type=p["type"])
        client_id = int_param(p.get("clientId"))
        if client_id:
            qs = qs.filter(client_id=client_id)
        if p.get("paid") in ("true", "false"):
            qs = qs.filter(paid=p["paid"] == "true")
        if p.get("posted") in ("true", "false"):
            qs = qs.filter(posted=p["posted"] == "true")
        return Response([serialize_invoice(i) for i in qs])

    body = parse(InvoiceBody, request.data)
    created = create_invoices(body, request.user)
    if len(created) == 1 and not created[0].is_split:
        return Response(serialize_invoice(created[0]), status=201)
    return Response([serialize_invoice(i) for i in created], status=201)


@transaction.atomic  # holds the invoice-number lock until the invoices are saved
def create_invoices(body, user) -> list:
    """Creates one invoice, or one per split. Used by the form and by bulk upload."""
    if not Client.objects.filter(id=body["clientId"]).exists():
        raise ApiError("Unknown client", 400)

    line_items = _line_items(body)
    rate = business.vat_rate()  # the rate today; saved on the invoice so later edits keep it
    t = calc_invoice_totals(line_items, D(body.get("markupPercent", business.company_profile()["defaultMarkupPercent"])),
                            body["applyVatOnSubtotal"], body.get("markupAmount"), rate)
    markup = t["markupPercent"]
    prepared = resolve_prepared_by(user, body.get("preparedBy"))
    proforma = bool(body.get("isProforma"))
    core = {
        **_core_fields(body, line_items, markup), **_prepared_fields(prepared),
        "posted": False, "paid": False, "is_proforma": proforma, "vat_rate": rate,
        "sap_sales_unit": None if proforma else ((body.get("sapSalesUnit") or "").strip() or None),
        "sap_markup_product": None if proforma else ((body.get("sapMarkupProduct") or "").strip() or None),
    }
    if body.get("seNumber") and not proforma:
        se_lib.ensure(body["seNumber"], client_id=body["clientId"], po_number=body.get("poNumber"))

    splits = body.get("splits") or []
    if splits:
        error = _validate_splits(splits)
        if error:
            raise ApiError(error, 400)
        resolved = []
        for s in splits:
            if proforma:  # no bank details on a pro forma
                resolved.append((s, None))
                continue
            account = banks.resolve_bank(body["clientId"], s["payableIn"], s.get("bankAccountId"))
            if account.currency != s["payableIn"]:
                raise ApiError(
                    f"Bank account currency ({account.currency}) does not match the split's payable currency ({s['payableIn']})",
                    400,
                )
            resolved.append((s, account))

        batch = str(uuid.uuid4())
        created = []
        with transaction.atomic():
            numbering.guard([_split_invoice_number(body["invoiceNumber"], i, len(resolved)) for i in range(len(resolved))])
            for i, (s, account) in enumerate(resolved):
                factor = D(s["percent"]) / HUNDRED
                created.append(
                    Invoice.objects.create(
                        **core,
                        invoice_number=_split_invoice_number(body["invoiceNumber"], i, len(resolved)),
                        bank_account_id=account.id if account else None,
                        bank_account_snapshot=banks.snapshot(account) if account else None,
                        is_split=True,
                        split_percent=D(s["percent"]),
                        split_currency=s["payableIn"],
                        split_batch_id=batch,
                        split_amount=round2(t["subTotalB"] * factor),  # this split's share of subtotal B
                        sub_total_a=t["subTotalA"],
                        service_charge=t["serviceCharge"],
                        sub_total_b=t["subTotalB"],
                        vat=round2(t["vat"] * factor),  # VAT scaled to this split
                        total=t["total"],
                    )
                )
        _set_due_dates(created)
        _snapshot_proformas(created)
        return created

    account = None if proforma else banks.resolve_bank(body["clientId"], body["currency"], body.get("bankAccountId"))
    numbering.guard([body["invoiceNumber"]])
    inv = Invoice.objects.create(
        **core,
        invoice_number=body["invoiceNumber"],
        bank_account_id=account.id if account else None,
        bank_account_snapshot=banks.snapshot(account) if account else None,
        is_split=False,
        sub_total_a=t["subTotalA"],
        service_charge=t["serviceCharge"],
        sub_total_b=t["subTotalB"],
        vat=t["vat"],
        total=t["total"],
    )
    _set_due_dates([inv])
    _snapshot_proformas([inv])
    return [inv]


def _set_due_dates(invoices):
    client = Client.objects.filter(id=invoices[0].client_id).first() if invoices else None
    for i in invoices:
        due_dates.refresh(i, client)
        i.save(update_fields=["due_date"])


@api_view(["GET"])
def summary(request):
    rows = list(Invoice.objects.only("invoice_type", "posted", "paid", "currency", "total"))
    return Response(
        {
            "totalInvoices": len(rows),
            "totalPO": sum(1 for r in rows if r.invoice_type == "PO"),
            "totalNonPO": sum(1 for r in rows if r.invoice_type == "NON_PO"),
            "totalPosted": sum(1 for r in rows if r.posted),
            "totalPaid": sum(1 for r in rows if r.paid),
            "totalUnpaid": sum(1 for r in rows if not r.paid),
            "totalAmountNGN": float(sum((r.total for r in rows if r.currency == "NGN"), D(0))),
            "totalAmountUSD": float(sum((r.total for r in rows if r.currency == "USD"), D(0))),
        }
    )


# ---------------------------------------------------------------- single invoice


@api_view(["GET", "PUT", "DELETE"])
def invoice_item(request, invoice_id):
    inv = Invoice.all_objects.filter(id=invoice_id).first()  # invoices and pro formas
    if request.method == "DELETE":
        Invoice.all_objects.filter(id=invoice_id).delete()
        return Response(status=204)
    if not inv:
        raise ApiError("Not found", 404)
    if request.method == "GET":
        return Response(serialize_invoice(inv))

    body = parse(InvoiceBody, request.data)

    # Bank account: as sent; if not sent, keep the invoice's current one;
    # if it has none, fall back to the client's default for the currency.
    target_currency = body.get("splitCurrency") or inv.split_currency or body["currency"]
    if inv.is_proforma:
        account = None
    elif body.get("bankAccountId"):
        account = banks.resolve_bank(body["clientId"], target_currency, body["bankAccountId"])
    elif inv.bank_account_id:
        account = banks.get_bank(inv.bank_account_id) or banks.resolve_bank(body["clientId"], target_currency)
    else:
        account = banks.resolve_bank(body["clientId"], target_currency)
    if account and inv.is_split and target_currency and account.currency != target_currency:
        raise ApiError(
            f"Bank account currency ({account.currency}) does not match the split's payable currency ({target_currency})",
            400,
        )

    line_items = _line_items(body)
    # keep the SAP product picked on a line when the line is still the same line
    old = [x or {} for x in (inv.line_items or [])]
    for i, li in enumerate(line_items):
        if i < len(old) and old[i].get("sapProduct") and (old[i].get("description") or "") == (li.get("description") or ""):
            li["sapProduct"] = old[i]["sapProduct"]
    rate = inv.vat_rate if inv.vat_rate is not None else business.vat_rate()
    inv.vat_rate = rate
    t = calc_invoice_totals(line_items, D(body.get("markupPercent", business.company_profile()["defaultMarkupPercent"])),
                            body["applyVatOnSubtotal"], body.get("markupAmount"), rate)
    markup = t["markupPercent"]
    factor = D(inv.split_percent) / HUNDRED if inv.is_split and inv.split_percent is not None else D(1)

    for k, v in _core_fields(body, line_items, markup).items():
        setattr(inv, k, v)
    if "preparedBy" in body:  # only touched when sent; empty resets to current user
        for k, v in _prepared_fields(resolve_prepared_by(request.user, body.get("preparedBy"))).items():
            setattr(inv, k, v)
    if body["invoiceNumber"] != inv.invoice_number:
        numbering.guard([body["invoiceNumber"]], exclude_invoice_id=inv.id)
    inv.invoice_number = body["invoiceNumber"]
    if account and (account.id != inv.bank_account_id or not inv.bank_account_snapshot):
        inv.bank_account_snapshot = banks.snapshot(account)
    inv.bank_account_id = account.id if account else None
    if body.get("seNumber") and not inv.is_proforma:
        se_lib.ensure(body["seNumber"], client_id=body["clientId"], po_number=body.get("poNumber"))
    inv.sub_total_a = t["subTotalA"]
    inv.service_charge = t["serviceCharge"]
    inv.sub_total_b = t["subTotalB"]
    inv.split_amount = round2(t["subTotalB"] * factor) if inv.is_split else None
    inv.vat = round2(t["vat"] * factor)
    inv.total = t["total"]
    due_dates.refresh(inv, Client.objects.filter(id=inv.client_id).first())
    if inv.is_proforma:  # still a pro forma: its value can still change
        inv.pfi_currency, inv.pfi_value = pfi_snapshot(inv)
    inv.updated_at = timezone.now()
    inv.save()
    return Response(serialize_invoice(inv))


@api_view(["PATCH"])
def tracking(request, invoice_id):
    body = parse(TrackingBody, request.data)
    inv = Invoice.objects.select_related("client").filter(id=invoice_id).first()
    if not inv:
        raise ApiError("Not found", 404)
    apply_tracking(inv, body, inv.client)
    return Response(serialize_invoice(inv))


def apply_tracking(inv, body, client):
    """Shared by invoices and location invoices. Due date: see api.lib.due_dates."""
    if "sentDate" in body:
        inv.sent_date = body["sentDate"] or None
    if "rejectedDate" in body:
        inv.rejected_date = body["rejectedDate"] or None
    if "resubmittedDate" in body:
        inv.resubmitted_date = body["resubmittedDate"] or None
    due_dates.refresh(inv, client)
    if body.get("posted") is not None:
        inv.posted = body["posted"]
    if body.get("paid") is not None and bool(body["paid"]) != bool(inv.paid):
        # paid comes only from payments knocked off on Receive Payment
        raise ApiError(PAID_ONLY_BY_KNOCK_OFF, 400)
    if "paymentAdviceNumber" in body:
        inv.payment_advice_number = body["paymentAdviceNumber"]
    if "sapSalesOrderNumber" in body:
        inv.sap_sales_order_number = body["sapSalesOrderNumber"]
    if "sapInvoiceNumber" in body:
        inv.sap_invoice_number = body["sapInvoiceNumber"]
    inv.updated_at = timezone.now()
    inv.save()




# ---------------------------------------------------------------- payments


def serialize_payment(p) -> dict:
    return row(p)


def payment_fields(body):
    return {
        "payment_date": body["paymentDate"],
        "gross_amount": dec(body["grossAmount"]),
        "vat_deducted": dec(body.get("vatDeducted")),
        "wht_amount": dec(body.get("whtAmount")),
        "ncd_amount": dec(body.get("ncdAmount")),
        "cabotage_tax_amount": dec(body.get("cabotageTaxAmount")),
        "bank_charges": dec(body.get("bankCharges")),
        "net_amount_received": dec(body["netAmountReceived"]),
        "reference": body.get("reference"),
    }


@api_view(["GET", "POST"])
def payments(request, invoice_id):
    if request.method == "GET":
        qs = InvoicePayment.objects.filter(invoice_id=invoice_id).order_by("-payment_date")
        return Response([serialize_payment(p) for p in qs])

    # every payment goes through Receive Payment (knock off), so it is tied to a bank receipt
    raise ApiError(PAID_ONLY_BY_KNOCK_OFF, 400)


class ConvertBody(serializers.Serializer):
    invoiceNumber = serializers.CharField()  # the real invoice number (split parts get consecutive endings)
    invoiceDate = serializers.CharField(required=False, allow_blank=True)
    # optional: turn a pro forma that is NOT split into a split invoice (e.g. 60% payable in USD,
    # 40% payable in NGN). The amounts stay in the pro forma's currency; each part gets its own bank.
    splits = SplitBody(many=True, required=False)


def _split_proforma(inv, splits, numbers):
    """
    Makes a pro forma that is not split into split parts, before it is converted. The pro forma itself
    becomes the first part (so SEs issued against it stay linked); the other parts are new rows.
    Each part keeps its share of the value as raised, so the parts still add up to the whole pro forma.
    """
    error = _validate_splits(splits)
    if error:
        raise ApiError(error, 400)
    if len(splits) < 2:
        raise ApiError("A split needs at least two parts. For one part, leave the split off.", 400)
    raised = D(inv.pfi_value) if inv.pfi_value is not None else D(inv.sub_total_b)
    batch, parts = str(uuid.uuid4()), []
    left_amount, left_vat, left_raised = D(inv.sub_total_b), D(inv.vat), raised
    for n, sp in enumerate(splits):
        last = n == len(splits) - 1
        factor = D(sp["percent"]) / HUNDRED
        amount = left_amount if last else round2(D(inv.sub_total_b) * factor)
        vat = left_vat if last else round2(D(inv.vat) * factor)
        value = left_raised if last else round2(raised * factor)
        left_amount, left_vat, left_raised = left_amount - amount, left_vat - vat, left_raised - value
        part = inv
        if n:
            part = Invoice.all_objects.get(id=inv.id)  # a fresh copy of the pro forma for the next part
            part.pk = part.id = None
            part.created_at = timezone.now()  # keeps the SE number: every part bills the SE its share
        part.invoice_number = numbers[n]  # each part has its own number (unique), the final one
        part.is_split = True
        part.split_percent = D(sp["percent"])
        part.split_currency = sp["payableIn"]
        part.split_batch_id = batch
        part.split_amount = amount
        part.vat = vat
        part.pfi_currency, part.pfi_value = inv.currency, value
        part._bank_choice = sp.get("bankAccountId")
        part.save()
        parts.append(part)
    return parts


@api_view(["POST"])
def convert_proforma(request, invoice_id):
    """Turns a pro forma (and its split part) into real invoice(s): new number, client's default bank."""
    body = parse(ConvertBody, request.data)
    inv = Invoice.all_objects.filter(id=invoice_id, is_proforma=True).first()
    if not inv:
        raise ApiError("This pro forma was not found, or it is already an invoice.", 404)
    splits = body.get("splits") or []
    if splits and inv.is_split:
        raise ApiError("This pro forma is already split. It converts with the split it has.", 400)
    group = [inv]
    if inv.is_split and inv.split_batch_id:
        group = list(Invoice.all_objects.filter(split_batch_id=inv.split_batch_id, is_proforma=True).order_by("invoice_number"))
    count = len(splits) if splits else len(group)
    numbers = [_split_invoice_number(body["invoiceNumber"].strip(), i, count) for i in range(count)]
    taken = set(Invoice.all_objects.filter(invoice_number__in=numbers).values_list("invoice_number", flat=True))
    from api.models import LocationInvoice

    taken |= set(LocationInvoice.objects.filter(invoice_number__in=numbers).values_list("invoice_number", flat=True))
    if taken:
        raise ApiError(f"Invoice number {', '.join(sorted(taken))} is already used. Pick the next free number.", 400)
    with transaction.atomic():
        if splits:
            for sp in splits:  # check the banks first, so nothing is saved when one is missing
                account = banks.resolve_bank(inv.client_id, sp["payableIn"], sp.get("bankAccountId"))
                if account.currency != sp["payableIn"]:
                    raise ApiError(f"Bank account currency ({account.currency}) does not match the split's payable currency ({sp['payableIn']})", 400)
            group = _split_proforma(inv, splits, numbers)
        for i, number in zip(group, numbers, strict=True):
            currency = i.split_currency or i.currency
            account = banks.resolve_bank(i.client_id, currency, getattr(i, "_bank_choice", None))
            i.invoice_number = number
            i.is_proforma = False
            if body.get("invoiceDate"):
                i.invoice_date = body["invoiceDate"]
            i.bank_account_id = account.id
            i.bank_account_snapshot = banks.snapshot(account)
            i.updated_at = timezone.now()
            if i.pfi_value is None:  # keep the value it was raised with
                i.pfi_currency, i.pfi_value = pfi_snapshot(i)
            i.save()
            if i.se_number:
                # the SE was issued against this PFI (the first part if it is split)
                se_lib.ensure(i.se_number, client_id=i.client_id, po_number=i.po_number, pfi_id=group[0].id)
        if splits:
            _copy_documents(group[0], group[1:])
            _set_due_dates(group)
    return Response([serialize_invoice(i) for i in group])


def _copy_documents(source, targets):
    """Files attached to the pro forma go on every part of the split invoice, as on a new split invoice."""
    from api.models import InvoiceDocument

    docs = list(InvoiceDocument.objects.filter(invoice_id=source.id))
    for t in targets:
        for d in docs:
            d.pk = d.id = None
            d.invoice_id = t.id
            d.save()


def pfi_snapshot(i):
    """(currency, value before VAT) of a pro forma as it stands: what its SEs must cover."""
    if i.is_split and i.split_amount is not None:  # a split share is in the invoice's own currency
        return i.currency, round(Decimal(str(i.split_amount)), 2)
    return i.currency, round(Decimal(str(i.total or 0)) - Decimal(str(i.vat or 0)), 2)


def _snapshot_proformas(invoices):
    for i in invoices:
        if i.is_proforma:
            i.pfi_currency, i.pfi_value = pfi_snapshot(i)
            i.save(update_fields=["pfi_currency", "pfi_value"])


@api_view(["GET"])
def duplicates(request):
    """
    Possible duplicates of an invoice about to be saved (a warning; the person can save anyway):
    same client + period + total, same client + PO + period, same PO + amount (any period),
    the same SE already on another invoice, or the same number written differently (tracker).
    """
    p = request.query_params
    client_id = int_param(p.get("clientId"))
    if not client_id:
        return Response([])
    try:
        total = D(p.get("total")) if p.get("total") not in (None, "") else None
    except Exception:  # noqa: BLE001
        total = None
    return Response(find_duplicates(
        client_id, p.get("period") or "", total, p.get("poNumber") or "", currency_param(p.get("currency")) or "",
        int_param(p.get("excludeId")), se_number=p.get("seNumber") or "", number=p.get("invoiceNumber") or "",
    ))


def _norm_number(s) -> str:
    return "".join(ch for ch in str(s or "").upper() if ch.isalnum())


def find_duplicates(client_id, period, total=None, po="", currency="", exclude=None, se_number="", number=""):
    """Invoices that look like the one about to be saved, each with why."""
    from api.lib import service_entries as se_lib

    period = (period or "").strip().upper()
    po = (po or "").strip().upper()
    se = se_lib.norm(se_number) if se_number else ""
    num = _norm_number(number)
    out = []
    qs = Invoice.objects.filter(is_proforma=False).exclude(id=exclude or 0)
    for inv in qs.filter(Q(client_id=client_id) | Q(se_number__iexact=se) if se else Q(client_id=client_id)):
        same_client = inv.client_id == client_id
        reasons = []
        same_period = bool(period) and (inv.period or "").strip().upper() == period
        same_total = total is not None and abs(D(inv.total) - D(total)) < D("0.01")
        same_po = bool(po) and (inv.po_number or "").strip().upper() == po and (not currency or inv.currency == currency)
        if same_client and same_period and same_total:
            reasons.append("same period and total")
        if same_client and same_po and same_period:
            reasons.append("same PO and period")
        elif same_client and same_po and same_total:
            reasons.append("same PO and amount")
        if se and se_lib.norm(inv.se_number or "") == se:
            reasons.append(f"SE {se} is already on it")
        if num and len(num) >= 6 and _norm_number(inv.invoice_number) == num:
            reasons.append("same invoice number")
        if reasons:
            out.append({"id": inv.id, "invoiceNumber": inv.invoice_number, "invoiceDate": inv.invoice_date,
                        "currency": inv.currency, "total": float(inv.total), "reason": " and ".join(reasons)})
    return out[:10]


@api_view(["GET"])
def next_number(request):
    """?prefix=UNLBORRINV2612&count=1 -> the next free numbers, checked across all invoice tables."""
    try:
        count = int(request.query_params.get("count") or 1)
    except ValueError:
        raise ApiError("count must be a number", 400)
    return Response({"numbers": numbering.next_numbers(request.query_params.get("prefix") or "", count)})
