"""WCCs with lines not yet turned into invoices (no PO / service entry assigned)."""
from collections import defaultdict
from decimal import Decimal

from api.lib.serial import iso
from api.lib.tracking import today
from api.models import Client, Wcc, WccLineItem


def _has_data(line):
    return any((v or 0) > 0 for v in (line.quantity, line.actual_qty, line.rate_usd, line.rate_ngn, line.amount_usd, line.amount_ngn))


def wcc_pending(client_id=None):
    t = today()
    qs = Wcc.objects.all()
    if client_id:
        qs = qs.filter(client_id=client_id)
    wccs = {w.id: w for w in qs}
    lines = defaultdict(list)
    for line in WccLineItem.objects.filter(wcc_id__in=list(wccs)):
        if _has_data(line):
            lines[line.wcc_id].append(line)
    clients = {c.id: c for c in Client.objects.all()}

    out = []
    for wid, w in wccs.items():
        items = lines.get(wid, [])
        pending = [l for l in items if not l.converted_to_po]
        if not pending:
            continue
        started = w.invoicing_source_date or (w.created_at.date().isoformat() if w.created_at else None)
        try:
            from datetime import date

            waiting = (t - date.fromisoformat(started[:10])).days if started else None
        except ValueError:
            waiting = None
        client = clients.get(w.client_id)
        out.append(
            {
                "wccId": w.id,
                "wccNumber": w.wcc_number,
                "wccType": w.wcc_type,
                "clientId": w.client_id,
                "clientCode": client.code if client else None,
                "jobDescription": w.job_description,
                "wellName": w.well_name,
                "poNumber": w.po_number,
                "invoicingSourceType": w.invoicing_source_type,
                "invoicingSourceDate": w.invoicing_source_date,
                "createdAt": iso(w.created_at),
                "linesTotal": len(items),
                "linesPending": len(pending),
                "pendingUsd": float(sum((l.amount_usd or Decimal(0) for l in pending), Decimal(0))),
                "pendingNgn": float(sum((l.amount_ngn or Decimal(0) for l in pending), Decimal(0))),
                "daysWaiting": waiting,
                "readyToInvoice": bool(w.invoicing_source_type),
            }
        )
    out.sort(key=lambda r: (not r["readyToInvoice"], -(r["daysWaiting"] or 0)))
    return out
