"""
Ask SAP ByD directly whether invoices are already there (no list export, no upload).

Uses SAP's "Query Sales Orders" web service (QuerySalesOrderIn, operation FindByElements),
selecting by external reference (SelectionByBuyerID = the invoice number the app sends as the
external reference). Same login as sending (Settings -> SAP). The service must be in the
communication arrangement of that user.

The exact element names are read from the service's own WSDL the first time (and kept in
SapConnection.query_details), never assumed. SAP's answers are turned into the same rows as the
"All Orders" Excel export, so matching follows the same rules as importing that list
(service._import_list): cancelled orders don't count, a number already in the app is never
changed, two live orders for one invoice are reported for a person to check.
"""
import re
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from api.lib import crypto
from api.models import Invoice, LocationInvoice

from .direct import PURPOSE, SapError, _auth_header, _is_web_page, _local, _request, connection, normalise_endpoint

QUERY_ELEMENT = "SalesOrderByElementsQuery_sync"
BATCH = 20  # external references per SAP call
CANCELLED = "4"  # SAP cancellation status code: 4 = cancelled

NO_SERVICE = (
    "SAP's Query Sales Orders service could not be reached with the SAP login in Settings. "
    "Ask your SAP admin to add 'Query Sales Orders' to the communication arrangement of that user, "
    "then paste the service link in Settings -> SAP -> 'Query Sales Orders link'."
)


def query_url(conn) -> str:
    """The saved Query Sales Orders link; otherwise the Manage Sales Orders link's neighbour."""
    if conn.query_endpoint_url:
        return conn.query_endpoint_url
    base, _, last = conn.endpoint_url.rstrip("/").rpartition("/")
    return f"{base}/querysalesorderin" if "managesalesorder" in last.lower() else ""


def _type_children(text: str, type_name: str) -> list[str]:
    m = re.search(r'<(?:\w+:)?complexType\s+name="%s"\s*>(.*?)</(?:\w+:)?complexType>' % re.escape(type_name), text, re.S)
    return re.findall(r'<(?:\w+:)?element\b[^>]*\bname="([^"]+)"', m.group(1)) if m else []


def _element_type(text: str, name: str) -> str | None:
    for tag in re.findall(r'<(?:\w+:)?element\b[^>]*\bname="%s"[^>]*>' % re.escape(name), text):
        t = re.search(r'\btype="(?:[\w.-]+:)?([^"]+)"', tag)
        if t:
            return t.group(1)
    return None


def describe(wsdl: bytes) -> dict:
    """Reads what the query needs from the WSDL. Raises SapError when it isn't the query service."""
    text = wsdl.decode("utf-8", "replace")
    if QUERY_ELEMENT not in text:
        raise SapError("That link is not SAP's Query Sales Orders service (no FindByElements query in it).")
    out = {"request_element": QUERY_ELEMENT}
    ns = re.search(r'<(?:xsd?|\w+):schema[^>]*targetNamespace="([^"]+)"[^>]*>(?:(?!</(?:xsd?|\w+):schema>).)*?name="%s"'
                   % QUERY_ELEMENT, text, re.S)
    out["request_namespace"] = ns.group(1) if ns else "http://sap.com/xi/SAPGlobal20/Global"
    a = re.search(r'<(?:\w+:)?operation name="FindByElements"\s*>\s*<(?:\w+:)?operation[^>]*soapAction="([^"]*)"', text)
    out["soap_action"] = a.group(1) if a else ""
    loc = re.search(r'<(?:soap|soap12|\w+):address location="([^"]+)"', text)
    out["endpoint_url"] = loc.group(1) if loc else ""
    sel_type = _element_type(text, "SelectionByBuyerID")
    kids = _type_children(text, sel_type) if sel_type else []
    lower = next((k for k in kids if k.startswith("LowerBoundary")), None)
    if not lower or "InclusionExclusionCode" not in kids or "IntervalBoundaryTypeCode" not in kids:
        raise SapError("SAP's Query Sales Orders service does not offer a search by external reference here.")
    out["buyer_lower"] = lower
    pc_type = _element_type(text, "ProcessingConditions")
    pc = _type_children(text, pc_type) if pc_type else []
    out["unlimited"] = "QueryHitsUnlimitedIndicator" in pc
    out["ok"] = True
    return out


def prepare(conn, url: str | None = None) -> dict:
    """Reads (or re-reads) the query service description and keeps it on the connection."""
    target = normalise_endpoint(url) if url else query_url(conn)
    if not target:
        raise SapError(NO_SERVICE)
    password = crypto.decrypt(conn.password_enc, PURPOSE)
    status, body = _request(f"{target}?wsdl", headers=_auth_header(conn.username, password))
    if status == 401:
        raise SapError("SAP says the username or password is wrong. Reconnect SAP in Settings -> SAP")
    if status in (403, 404) or _is_web_page(body) or b"definitions" not in (body or b""):
        raise SapError(NO_SERVICE + f" (SAP answered HTTP {status})")
    details = describe(body)
    details["endpoint_url"] = details["endpoint_url"] or target
    if url:
        conn.query_endpoint_url = target
    conn.query_details = details
    conn.save(update_fields=["query_endpoint_url", "query_details"])
    return details


def build_query(refs: list[str], d: dict) -> bytes:
    sel = "".join(
        "<SelectionByBuyerID><InclusionExclusionCode>I</InclusionExclusionCode>"
        "<IntervalBoundaryTypeCode>1</IntervalBoundaryTypeCode>"
        f"<{d['buyer_lower']}>{escape(r)}</{d['buyer_lower']}></SelectionByBuyerID>"
        for r in refs
    )
    cond = ("<QueryHitsUnlimitedIndicator>true</QueryHitsUnlimitedIndicator>" if d.get("unlimited")
            else "<QueryHitsMaximumNumberValue>500</QueryHitsMaximumNumberValue>")
    xml = (
        '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" '
        f'xmlns:glob="{escape(d["request_namespace"])}"><soapenv:Header/><soapenv:Body>'
        f"<glob:{d['request_element']}><SalesOrderSelectionByElements>{sel}</SalesOrderSelectionByElements>"
        f"<ProcessingConditions>{cond}</ProcessingConditions></glob:{d['request_element']}>"
        "</soapenv:Body></soapenv:Envelope>"
    )
    return xml.encode("utf-8")


def _child_text(el, name):
    for c in el:
        if _local(c.tag) == name and (c.text or "").strip():
            return c.text.strip()
    return None


def parse_query(status: int, body: bytes) -> list[dict]:
    """SAP's answer as rows like the 'All Orders' export."""
    if status == 401:
        raise SapError("SAP login failed (wrong or expired password). Reconnect SAP in Settings -> SAP")
    if status in (403, 404) or _is_web_page(body):
        raise SapError(NO_SERVICE + f" (SAP answered HTTP {status})")
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise SapError(f"SAP answered HTTP {status} with something unexpected: {body[:200]!r}")
    fault = next((e for e in root.iter() if _local(e.tag) == "faultstring"), None)
    if fault is not None:
        raise SapError(f"SAP refused the check: {(fault.text or '').strip()}")
    rows = []
    for e in root.iter():
        if _local(e.tag) != "SalesOrder":
            continue
        so_id, ref = _child_text(e, "ID"), _child_text(e, "BuyerID")
        if not so_id:
            continue
        cancelled = any(_local(x.tag) in ("CancellationStatusCode", "ItemListCancellationStatusCode")
                        and (x.text or "").strip() == CANCELLED for x in e.iter())
        total = cur = None
        for name in ("GrossAmount", "TotalGrossAmount", "NetAmount", "TotalNetAmount"):
            hit = next((x for x in e.iter() if _local(x.tag) == name and (x.text or "").strip()), None)
            if hit is not None:
                total, cur = hit.text.strip(), hit.get("currencyCode")
                break
        rows.append({"Sales Order ID": so_id, "External Reference": ref or "", "Total": total or "",
                     "Total (Currency)": cur or "", "Cancellation Status": "Canceled" if cancelled else "Not Canceled"})
    errors = [(_child_text(i, "Note") or "") for i in root.iter() if _local(i.tag) == "Item"
              and _child_text(i, "SeverityCode") in ("3", "4")]
    if errors and not rows:
        raise SapError("SAP: " + "; ".join(x for x in errors if x))
    return rows


def find(refs: list[str], conn=None) -> list[dict]:
    """Sales orders in SAP whose external reference is one of refs (any case kept as sent)."""
    conn = conn or connection()
    if not conn:
        raise SapError("SAP is not connected. Settings -> SAP -> Connect SAP")
    d = conn.query_details if (conn.query_details or {}).get("ok") else prepare(conn)
    password = crypto.decrypt(conn.password_enc, PURPOSE)
    headers = {"Content-Type": "text/xml; charset=utf-8", **_auth_header(conn.username, password)}
    if d.get("soap_action"):
        headers["SOAPAction"] = f'"{d["soap_action"]}"'
    url = d.get("endpoint_url") or query_url(conn)
    refs = [r for r in dict.fromkeys(x.strip() for x in refs if x and x.strip())]
    out = []
    for i in range(0, len(refs), BATCH):
        status, body = _request(url, build_query(refs[i:i + BATCH], d), headers, method="POST")
        out += parse_query(status, body)
    return out


def check_documents(docs: list[tuple[str, int]], user=None) -> list[dict]:
    """
    docs: [(INVOICE | LOCATION_INVOICE, id)]. Each invoice is looked up in SAP by its number.
    Found and live: gets the SO number and is marked posted (same rules as importing SAP's list).
    """
    from . import service

    objs = []
    for kind, i in docs:
        model = Invoice if kind == "INVOICE" else LocationInvoice
        o = model.objects.filter(id=i).first()
        if o and o.invoice_number:
            objs.append((kind, o))
    if not objs:
        return []
    rows = find([o.invoice_number for _, o in objs])
    wanted = {o.invoice_number.upper() for _, o in objs}
    rows = [r for r in rows if (r["External Reference"] or "").strip().upper() in wanted]
    results = {r["invoiceNumber"].upper(): r for r in service._import_list("SAP (live check)", rows) if r.get("invoiceNumber")}
    out = []
    for kind, o in objs:
        r = results.get(o.invoice_number.upper())
        base = {"documentType": kind, "documentId": o.id, "invoiceNumber": o.invoice_number}
        if r is None:
            out.append({**base, "status": "not in SAP"})
            continue
        if r["status"] in ("posted", "already set"):
            # a send with an unclear answer is settled now that SAP shows the order
            type(o).objects.filter(id=o.id, sap_send_state__isnull=False).update(sap_send_state=None, sap_send_started_at=None)
        out.append({**base, "salesOrderId": r.get("salesOrderId"), "status": r["status"]})
    return out


def already_in_sap(invoice_number: str, conn) -> str | None:
    """Before creating an order: the live SO number for this invoice in SAP, if any. None when unsure."""
    if not (conn.query_details or {}).get("ok"):
        return None  # the query service isn't set up: sending works as before
    try:
        rows = find([invoice_number], conn)
    except SapError:
        return None
    live = [r for r in rows if (r["External Reference"] or "").strip().upper() == invoice_number.strip().upper()
            and r["Cancellation Status"] != "Canceled"]
    return live[0]["Sales Order ID"] if len(live) == 1 else (", ".join(r["Sales Order ID"] for r in live) or None)
