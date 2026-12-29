"""
Send sales orders straight to SAP ByD (ManageSalesOrderIn web service,
MaintainBundle operation) instead of the Excel add-in upload.

Same values as the upload file (api/sap/upload_file.py): account, sales
unit, description, external reference (invoice number), posting date,
currency, gross flag, and per item product, quantity, ship-from and net
price; optionally the invoice PDF as an attachment. Item type and project
task are left to SAP. Field names and order follow the add-in's own schema
(so_template.xlsx -> xl/xmlMaps.xml, ManageSalesOrderIn).

Login: the SAP user saved in Settings -> SAP (a person's own SAP login, or
the technical user of a communication arrangement). Basic auth over HTTPS.
"""
import base64
import os
import re
import socket
import urllib.error
import urllib.request
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from api.lib import crypto
from api.models import Invoice, LocationInvoice, SapConnection

from .upload_file import SalesOrder

PURPOSE = "sap-password"
# The app sends orders as background jobs (api/lib/jobs.py), so the 26 s proxy limit no longer
# applies. An answer that never comes still blocks a resend (UNCERTAIN), never a duplicate.
TIMEOUT = int(os.environ.get("SAP_TIMEOUT_SECONDS", "50"))
SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"

# "ITEM TYPE" names in the upload template -> SAP codes (template code list)
ITEM_TYPE_CODES = {
    "Product- consignment fill-up": "TACF",
    "Product- consignment issue": "TACI",
    "Product - delivery-based": "TAN",
    "Product - project-based": "TAP",
    "Service - fixed price without actuals": "TAS",
    "Service - time and material": "TASC",
    "Service - fixed price": "TASF",
    "Expense - time and material": "TAXA",
    "Expense - fixed price without actuals": "TAXF",
    "Service - fixed price (project)": "TPFP",
    "Service - time and material (project)": "TPTM",
    "Expense - time and material (project)": "TPXA",
    "Expense - fixed price (project)": "TPXF",
}


class SapError(Exception):
    pass


class SapUncertain(SapError):
    """SAP's answer was lost (timeout, gateway error, no order number). SAP may have created the order."""


# a send that started longer ago than this and never finished is treated as UNCERTAIN, never resent
STALE_SEND = timedelta(minutes=5)
UNCERTAIN_HELP = (
    "SAP may already have this order: the last send got no clear answer ({when}). "
    "Look in SAP for external reference {ref}. If it is there, type its sales order number "
    "on this invoice. If it is not, click 'Not in SAP - allow sending again'."
)


# ---------------------------------------------------------------- connection


def connection():
    return SapConnection.objects.filter(id=1).first()


def _auth_header(username, password):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _request(url, data=None, headers=None, method="GET"):
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (socket.timeout, TimeoutError) as exc:
        # the request may have reached SAP: never treat this as "not sent"
        raise SapUncertain(f"SAP did not answer within {TIMEOUT} s") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            raise SapUncertain(f"SAP did not answer within {TIMEOUT} s") from exc
        raise SapError(f"Can't reach SAP at that address ({exc.reason})")
    except TimeoutError:
        raise SapError("SAP did not answer in time. It may still have created the order: check SAP before sending again")


def normalise_endpoint(value: str) -> str:
    """Accepts the service URL, or the WSDL link; returns the service URL."""
    url = (value or "").strip()
    if not url.startswith("https://"):
        raise SapError("The SAP address must start with https://")
    url = re.sub(r"[?&]wsdl\b.*$", "", url, flags=re.I)
    return url


def wsdl_details(wsdl: bytes) -> dict:
    """Reads the MaintainBundle request element, its namespace and SOAPAction from the WSDL."""
    text = wsdl.decode("utf-8", "replace")
    out = {}
    m = re.search(r'name="(SalesOrderBundleMaintainRequest_sync[^"]*)"', text)
    if m:
        out["request_element"] = m.group(1)
        ns = re.search(r'<(?:xsd?|\w+):schema[^>]*targetNamespace="([^"]+)"[^>]*>(?:(?!</(?:xsd?|\w+):schema>).)*?name="%s"'
                       % re.escape(m.group(1)), text, re.S)
        if ns:
            out["request_namespace"] = ns.group(1)
    a = re.search(r'<(?:\w+:)?operation name="MaintainBundle"\s*>\s*<(?:\w+:)?operation[^>]*soapAction="([^"]*)"', text)
    if a:
        out["soap_action"] = a.group(1)
    loc = re.search(r'<(?:soap|soap12|\w+):address location="([^"]+)"', text)
    if loc:
        out["endpoint_url"] = loc.group(1)
    return out


WRONG_LINK = (
    "That link opens the SAP screen, not the sales order web service. In Settings > SAP, "
    "paste the Manage Sales Orders service link (it contains /sap/bc/srt/)."
)


def _is_web_page(body: bytes) -> bool:
    head = (body or b"")[:300].lstrip().lower()
    return head.startswith(b"<!doctype html") or head.startswith(b"<html")


def connect(endpoint: str, username: str, password: str, user_id: str) -> SapConnection:
    """Checks the login against SAP, then saves it (password encrypted)."""
    url = normalise_endpoint(endpoint)
    sep = "&" if "?" in url else "?"
    status, body = _request(f"{url}{sep}wsdl", headers=_auth_header(username, password))
    if status == 401:
        raise SapError("SAP says the username or password is wrong")
    if status == 403:
        raise SapError("SAP accepted the login but this user may not use the sales order service")
    if _is_web_page(body):
        raise SapError(WRONG_LINK)
    details = wsdl_details(body) if status == 200 and b"definitions" in body else {}
    conn, _ = SapConnection.objects.update_or_create(
        id=1,
        defaults={
            "endpoint_url": details.get("endpoint_url") or url,
            "username": username,
            "password_enc": crypto.encrypt(password, PURPOSE),
            "request_element": details.get("request_element", "SalesOrderBundleMaintainRequest_sync"),
            "request_namespace": details.get("request_namespace", "http://sap.com/xi/SAPGlobal20/Global"),
            "soap_action": details.get("soap_action", ""),
            "connected_by_user_id": user_id,
            "connected_at": timezone.now(),
            "last_error": None if details else f"Login checked (HTTP {status}); service description not read, using defaults",
        },
    )
    try:  # live "is it in SAP?" checks: set up now when the query service is next to this one
        from .lookup import prepare

        prepare(conn)
    except SapError:
        pass  # optional: Settings -> SAP -> Query Sales Orders link
    return conn


def disconnect():
    SapConnection.objects.filter(id=1).delete()


# ---------------------------------------------------------------- request / response


def _el(name, value, attrs=""):
    return f"<{name}{attrs}>{escape(str(value))}</{name}>" if value not in (None, "") else ""


CHECK_ELEMENT = "SalesOrderRequestBundleCheckMaintainQuery_sync"
ATTACHMENT_TYPE = "10001"  # SAP document type "Standard Attachment"


def _price(amount, currency):
    """The line's net price: rate for 1 unit (quantity is always 1)."""
    return (
        '<PriceAndTaxCalculationItem actionCode="01"><ItemMainPrice actionCode="01"><Rate>'
        + _el("DecimalValue", f"{amount:.2f}")
        + _el("CurrencyCode", currency)
        + _el("BaseDecimalValue", 1)
        + "</Rate></ItemMainPrice></PriceAndTaxCalculationItem>"
    )


def _attachments(files):
    docs = []
    for filename, data in files:
        docs.append(
            '<Document ActionCode="01">'
            + _el("VisibleIndicator", "true")
            + _el("CategoryCode", "2")
            + _el("TypeCode", ATTACHMENT_TYPE)
            + _el("MIMECode", "application/pdf")
            + _el("Name", filename)
            + '<FileContent ActionCode="01">'
            + f"<BinaryObject mimeCode=\"application/pdf\" fileName={quoteattr(filename)}>"
            + base64.b64encode(data).decode()
            + "</BinaryObject></FileContent></Document>"
        )
    return f'<AttachmentFolder ActionCode="01">{"".join(docs)}</AttachmentFolder>' if docs else ""


def build_request(so: SalesOrder, conn: SapConnection, check: bool = False) -> bytes:
    """Element order follows ManageSalesOrderIn (managesalesorderin5)."""
    items = []
    for i, it in enumerate(so.items, start=1):
        # No item type and no project task: SAP takes both from the product / its own rules.
        items.append(
            '<Item actionCode="01">'
            + _el("ID", i * 10)
            + f'<ItemProduct actionCode="01">{_el("ProductInternalID", it.product_id)}</ItemProduct>'
            + f'<ItemScheduleLine actionCode="01">{_el("Quantity", it.quantity)}</ItemScheduleLine>'
            # ship-from (UN1000) the way the SAP Excel add-in sends it: no actionCode. With
            # actionCode="01" SAP answers "Change of location with role Ship From Location not permitted".
            + (f"<ShipFromItemLocation>{_el('LocationID', it.ship_from)}</ShipFromItemLocation>" if it.ship_from else "")
            + (_price(it.amount, so.currency) if it.amount is not None else "")
            + "</Item>"
        )
    order = (
        '<SalesOrder actionCode="01" itemListCompleteTransmissionIndicator="true">'
        + _el("BuyerID", so.external_reference)
        + _el("PostingDate", so.posting_date.strftime("%Y-%m-%dT00:00:00Z"))
        + _el("Name", so.description[:255])
        + f'<AccountParty actionCode="01">{_el("PartyID", so.account_id)}</AccountParty>'
        + f'<SalesUnitParty actionCode="01">{_el("PartyID", so.sales_unit)}</SalesUnitParty>'
        + '<PricingTerms actionCode="01">'
        + _el("CurrencyCode", so.currency)
        + _el("GrossAmountIndicator", "true" if so.gross else "false")
        + "</PricingTerms>"
        + "".join(items)
        + _attachments(so.attachments)
        + "</SalesOrder>"
    )
    element = CHECK_ELEMENT if check else conn.request_element
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<soapenv:Envelope xmlns:soapenv="{SOAP_NS}" xmlns:n0={quoteattr(conn.request_namespace)}>'
        "<soapenv:Header/><soapenv:Body>"
        f"<n0:{element}><BasicMessageHeader/>{order}</n0:{element}>"
        "</soapenv:Body></soapenv:Envelope>"
    )
    return xml.encode("utf-8")


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_response(status: int, body: bytes) -> dict:
    """{'salesOrderId': str|None, 'errors': [...], 'warnings': [...]}"""
    if status == 401:
        raise SapError("SAP login failed (wrong or expired password). Reconnect SAP in Settings -> SAP")
    if _is_web_page(body):
        raise SapError(WRONG_LINK)
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise SapError(f"SAP answered HTTP {status} with something unexpected: {body[:200]!r}")
    fault = next((e for e in root.iter() if _local(e.tag) == "faultstring"), None)
    if fault is not None:
        text = (fault.text or "").strip()
        if "Authorization role missing" in text or "authoriz" in text.lower():
            text += " (this SAP user may not use the sales order service; use the communication arrangement user)"
        if "RABAX" in text:
            text += " (SAP crashed on part of the order; use 'Find the cause' on the confirm screen)"
        raise SapError(f"SAP refused: {text}")
    so_id = None
    for e in root.iter():
        if _local(e.tag) == "SalesOrder":
            for c in e:
                if _local(c.tag) == "ID" and (c.text or "").strip():
                    so_id = c.text.strip()
                    break
        if so_id:
            break
    errors, warnings = [], []
    for e in root.iter():
        if _local(e.tag) != "Item":
            continue
        sev = next((c.text for c in e if _local(c.tag) == "SeverityCode"), None)
        note = next((c.text for c in e if _local(c.tag) == "Note"), None)
        if note is None:
            continue
        (errors if sev in ("3", "4") else warnings).append(note.strip())
    return {"salesOrderId": so_id, "errors": errors, "warnings": warnings}


def _check_action(conn: SapConnection) -> str:
    action = conn.soap_action or "http://sap.com/xi/A1S/Global/ManageSalesOrderIn/MaintainBundleRequest"
    return action.replace("/MaintainBundleRequest", "/CheckMaintainBundleRequest")


def send_order(so: SalesOrder, conn: SapConnection, check: bool = False) -> dict:
    """check=True: SAP validates the order and saves nothing (CheckMaintainBundle)."""
    password = crypto.decrypt(conn.password_enc, PURPOSE)
    action = _check_action(conn) if check else conn.soap_action
    headers = {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{action}"',
               **_auth_header(conn.username, password)}
    status, body = _request(conn.endpoint_url, build_request(so, conn, check), headers, method="POST")
    if status in (502, 503, 504) and not check:
        raise SapUncertain(f"SAP's gateway answered HTTP {status}")
    return parse_response(status, body)


# ---------------------------------------------------------------- send claim (never two sales orders)


def _no_so():
    return Q(sap_sales_order_number__isnull=True) | Q(sap_sales_order_number="")


def claim(model, doc_id) -> bool:
    """Marks the invoice SENDING. False if it has an SO, or is being sent, or its last send is uncertain."""
    now = timezone.now()
    return bool(
        model.objects.filter(_no_so(), id=doc_id, sap_send_state__isnull=True)
        .update(sap_send_state="SENDING", sap_send_started_at=now)
    )


def release(model, doc_id, state=None):
    """state None: free to send again (definite failure). 'UNCERTAIN': blocked until someone checks SAP."""
    model.objects.filter(id=doc_id).update(
        sap_send_state=state, sap_send_started_at=timezone.now() if state else None
    )


def blocked_message(model, doc_id, invoice_number) -> str:
    row = model.objects.filter(id=doc_id).values("sap_send_state", "sap_send_started_at").first() or {}
    state, started = row.get("sap_send_state"), row.get("sap_send_started_at")
    if state == "SENDING" and started and timezone.now() - started < STALE_SEND:
        return "Being sent to SAP right now (another tab or person). Wait a minute, then refresh."
    when = timezone.localtime(started).strftime("%d %b %Y %H:%M") if started else "time unknown"
    if state == "SENDING":  # the send never finished: same as uncertain
        model.objects.filter(id=doc_id, sap_send_state="SENDING").update(sap_send_state="UNCERTAIN")
    return UNCERTAIN_HELP.format(when=when, ref=invoice_number)


def resolve_uncertain(model, doc_id, sales_order_number: str | None):
    """After someone looked in SAP: the SO number they found, or None = not in SAP (allow sending again)."""
    obj = model.objects.filter(id=doc_id).first()
    if not obj:
        raise SapError("Invoice not found")
    if sales_order_number:
        obj.sap_sales_order_number = sales_order_number.strip()
        obj.posted = True
    obj.sap_send_state = None
    obj.sap_send_started_at = None
    obj.updated_at = timezone.now()
    obj.save(update_fields=["sap_sales_order_number", "posted", "sap_send_state", "sap_send_started_at", "updated_at"])
    return obj


MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024


def _attach(p, user, object_path=None) -> str:
    """Adds the invoice PDF package to the order. Returns a warning, or ''.
    object_path: the package made in the browser (used instead of drawing it here)."""
    from api.lib import document_email as de

    try:
        filename, pdf = de.package_for(p.document_type, p.document_id, user, object_path)
    except Exception as exc:  # noqa: BLE001
        return f"PDF not attached: {exc}"
    if len(pdf) > MAX_ATTACHMENT_BYTES:
        return f"PDF not attached: {len(pdf) / 1024 / 1024:.1f} MB is over the 8 MB limit"
    p.order.attachments = [(filename, pdf)]
    return ""


PARTS = ("shipFrom", "price", "attach")


def _strip(order: SalesOrder, parts: dict):
    """Leaves out the parts switched off (used by 'Find the cause', check only)."""
    for it in order.items:
        if not parts.get("shipFrom", True):
            it.ship_from = ""
        if not parts.get("price", True):
            it.amount = None


def send(planned_list, check: bool = False, attach: bool = False, user=None, parts: dict | None = None,
         pdf_object_path: str | None = None) -> list:
    """
    Sends each planned order. Successful ones get the SO number and are marked posted.
    check=True: SAP only checks each order (nothing is saved, nothing is marked).
    """
    conn = connection()
    if not conn:
        raise SapError("SAP is not connected. Settings -> SAP -> Connect SAP")
    results = []
    for p in planned_list:
        base = {"documentType": p.document_type, "documentId": p.document_id, "invoiceNumber": p.invoice_number}
        model = Invoice if p.document_type == "INVOICE" else LocationInvoice
        existing = model.objects.filter(id=p.document_id).values_list("sap_sales_order_number", flat=True).first()
        if existing:  # never create a second sales order for the same invoice
            results.append({**base, "status": "SKIPPED", "message": f"Already in SAP as sales order {existing}"})
            continue
        if not check:
            # consolidation: the invoice may already be in SAP (added there by hand or from the tracker)
            from .lookup import already_in_sap

            found = already_in_sap(p.invoice_number, conn)
            if found and "," not in found:
                model.objects.filter(id=p.document_id).filter(_no_so()).update(
                    sap_sales_order_number=found, posted=True, updated_at=timezone.now(),
                    sap_send_state=None, sap_send_started_at=None)
                results.append({**base, "status": "SKIPPED", "salesOrderId": found,
                                "message": f"Already in SAP as sales order {found}. Number saved; nothing sent."})
                continue
            if found:
                results.append({**base, "status": "CHECK_SAP",
                                "message": f"SAP already has sales orders {found} for {p.invoice_number}. Not sent: "
                                           "type the right one on the invoice."})
                continue
        if p.problems or p.order is None:
            results.append({**base, "status": "SKIPPED", "message": "; ".join(p.problems)})
            continue
        if not check and not claim(model, p.document_id):
            results.append({**base, "status": "CHECK_SAP",
                            "message": blocked_message(model, p.document_id, p.invoice_number)})
            continue
        if parts is not None:
            _strip(p.order, parts)
            attach = attach and parts.get("attach", True)
        note = _attach(p, user, pdf_object_path) if attach else ""
        try:
            r = send_order(p.order, conn, check)
        except SapUncertain as exc:
            if not check:
                release(model, p.document_id, "UNCERTAIN")
            results.append({**base, "status": "CHECK_SAP" if not check else "FAILED",
                            "message": f"{exc}. " + (UNCERTAIN_HELP.format(when="just now", ref=p.invoice_number)
                                                     if not check else "Try the check again.")})
            continue
        except SapError as exc:
            if not check:
                release(model, p.document_id)
            conn.last_error = str(exc)[:1000]
            conn.save(update_fields=["last_error"])
            results.append({**base, "status": "FAILED", "message": str(exc)})
            if "login failed" in str(exc):
                break  # don't lock the SAP user with repeated bad logins
            continue
        except Exception:
            if not check:  # unknown failure: keep it blocked until someone checks SAP
                release(model, p.document_id, "UNCERTAIN")
            raise
        extra = [x for x in (note, *p.warnings) if x]
        if check:
            if r["errors"]:
                results.append({**base, "status": "FAILED", "message": "; ".join(r["errors"])})
            else:
                results.append({**base, "status": "OK", "message": "; ".join([*r["warnings"], *extra])})
            continue
        if r["errors"]:
            release(model, p.document_id)  # SAP refused it: nothing was created
            results.append({**base, "status": "FAILED", "message": "; ".join(r["errors"])})
            continue
        if not r["salesOrderId"]:
            release(model, p.document_id, "UNCERTAIN")  # no error and no number: SAP may have saved it
            results.append({**base, "status": "CHECK_SAP",
                            "message": "SAP did not return a sales order number. "
                                       + UNCERTAIN_HELP.format(when="just now", ref=p.invoice_number)})
            continue
        model.objects.filter(id=p.document_id).update(
            sap_sales_order_number=r["salesOrderId"], posted=True, updated_at=timezone.now(),
            sap_send_state=None, sap_send_started_at=None,
        )
        results.append({**base, "status": "POSTED", "salesOrderId": r["salesOrderId"],
                        "message": "; ".join([*r["warnings"], *extra])})
    conn.last_used_at = timezone.now()
    if any(x["status"] == "POSTED" for x in results):
        conn.last_error = None
    conn.save(update_fields=["last_used_at", "last_error"])
    return results
