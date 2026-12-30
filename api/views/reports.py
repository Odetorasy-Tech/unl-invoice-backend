"""NEW: reports (cash forecast, WCCs to invoice, weekly report), reminders, automations."""
from datetime import date

from django.http import HttpResponse
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import document_email as de
from api.lib.errors import ApiError
from api.lib.validate import currency_param, int_param, parse
from api.lib.xlsx_report import build_report
from api.models import Client, ClientReportSettings
from api.reports import forecast as fc
from api.reports import reminders, weekly
from api.reports.jobs import JOBS, automation, run
from api.reports.wcc_pending import wcc_pending

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx(data, filename):
    resp = HttpResponse(data, content_type=XLSX)
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


def _date(value, name):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        raise ApiError(f"{name} must be YYYY-MM-DD", 400)


@api_view(["GET"])
def cash_forecast(request):
    p = request.query_params
    weeks = max(1, min(52, int_param(p.get("weeks")) or 12))
    return Response(fc.forecast(weeks, int_param(p.get("clientId")), currency_param(p.get("currency"))))


WCC_COLUMNS = [
    ("wccNumber", "WCC", 18), ("clientCode", "Client", 10), ("wccType", "Type", 10),
    ("jobDescription", "Job description", 40), ("wellName", "Well", 18), ("poNumber", "PO", 16),
    ("invoicingSourceType", "Source", 12), ("invoicingSourceDate", "Source date", 12),
    ("linesPending", "Lines pending", 10), ("linesTotal", "Lines", 8),
    ("pendingUsd", "Pending USD", 14), ("pendingNgn", "Pending NGN", 16), ("daysWaiting", "Days waiting", 10),
]


@api_view(["GET"])
def wccs_to_invoice(request):
    rows = wcc_pending(int_param(request.query_params.get("clientId")))
    if request.query_params.get("format") == "xlsx":
        return _xlsx(build_report("WCCs waiting to be invoiced", WCC_COLUMNS, rows, ("pendingUsd", "pendingNgn")),
                     "WCCs_To_Invoice.xlsx")
    return Response({
        "rows": rows,
        "totals": {
            "count": len(rows),
            "usd": round(sum(r["pendingUsd"] for r in rows), 2),
            "ngn": round(sum(r["pendingNgn"] for r in rows), 2),
        },
    })


@api_view(["GET"])
def weekly_report(request):
    """?start=&end= (default last Mon-Sun) &format=xlsx"""
    p = request.query_params
    start, end = _date(p.get("start"), "start"), _date(p.get("end"), "end")
    if not start or not end:
        start, end = weekly.last_week()
    if end < start:
        raise ApiError("end is before start", 400)
    data = weekly.build(start, end)
    if p.get("format") == "xlsx":
        return _xlsx(weekly.workbook(data), weekly.file_name(data))
    return Response(data)


class WeeklySendBody(serializers.Serializer):
    start = serializers.DateField(required=False)
    end = serializers.DateField(required=False)
    recipients = serializers.ListField(child=serializers.CharField(), required=False)


@api_view(["POST"])
def weekly_report_send(request):
    body = parse(WeeklySendBody, request.data)
    start, end = body.get("start"), body.get("end")
    if not start or not end:
        start, end = weekly.last_week()
    result = weekly.send_weekly_report(start, end, body.get("recipients"))
    if result["status"] != "SENT":
        raise ApiError(f"Report not sent: {result['error']}", 502 if result["error"] != "No recipients" else 400)
    return Response(result)


@api_view(["GET"])
def reminders_preview(request):
    return Response(reminders.preview(int_param(request.query_params.get("minDays"))))


class ReminderSendBody(serializers.Serializer):
    clientIds = serializers.ListField(child=serializers.IntegerField(), allow_empty=False)
    minDays = serializers.IntegerField(required=False, min_value=0)


@api_view(["POST"])
def reminders_send(request):
    body = parse(ReminderSendBody, request.data)
    return Response({"results": reminders.send_reminders(set(body["clientIds"]), request.user, body.get("minDays"))})


def _automation_json(a):
    return {
        "remindersEnabled": a.reminders_enabled,
        "reminderMinDaysOverdue": a.reminder_min_days_overdue,
        "weeklyReportEnabled": a.weekly_report_enabled,
        "weeklyReportRecipients": a.weekly_report_recipients or [],
        "weeklySapEnabled": a.weekly_sap_enabled,
        "sapBatchRecipients": a.sap_batch_recipients or [],
        "digestHour": a.digest_hour,
        "statementsEnabled": a.statements_enabled,
        "statementsWeekday": a.statements_weekday,
        "statementsHour": a.statements_hour,
        "statementsClientIds": a.statements_client_ids or [],
        "schedule": {
            "reminders": "Mondays 08:00 (Lagos)",
            "weekly-report": "Mondays 07:00 (Lagos)",
            "weekly-sap": "Fridays 15:00 (Lagos)",
            "digest": f"Every day {a.digest_hour:02d}:00 (Lagos)",
            "statements": f"{WEEKDAYS[a.statements_weekday % 7]}s {a.statements_hour:02d}:00 (Lagos)",
        },
    }


WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


class AutomationBody(serializers.Serializer):
    remindersEnabled = serializers.BooleanField(required=False)
    reminderMinDaysOverdue = serializers.IntegerField(required=False, min_value=0, max_value=365)
    weeklyReportEnabled = serializers.BooleanField(required=False)
    weeklyReportRecipients = serializers.ListField(child=serializers.CharField(), required=False)
    weeklySapEnabled = serializers.BooleanField(required=False)
    sapBatchRecipients = serializers.ListField(child=serializers.CharField(), required=False)
    digestHour = serializers.IntegerField(required=False, min_value=0, max_value=23)
    statementsEnabled = serializers.BooleanField(required=False)
    statementsWeekday = serializers.IntegerField(required=False, min_value=0, max_value=6)
    statementsHour = serializers.IntegerField(required=False, min_value=0, max_value=23)
    statementsClientIds = serializers.ListField(child=serializers.IntegerField(), required=False)


@api_view(["GET", "PUT"])
def automation_settings(request):
    a = automation()
    if request.method == "PUT":
        b = parse(AutomationBody, request.data)
        for src, dst in (
            ("remindersEnabled", "reminders_enabled"),
            ("reminderMinDaysOverdue", "reminder_min_days_overdue"),
            ("weeklyReportEnabled", "weekly_report_enabled"),
            ("weeklySapEnabled", "weekly_sap_enabled"),
            ("digestHour", "digest_hour"),
            ("statementsEnabled", "statements_enabled"),
            ("statementsWeekday", "statements_weekday"),
            ("statementsHour", "statements_hour"),
        ):
            if src in b:
                setattr(a, dst, b[src])
        if "weeklyReportRecipients" in b:
            a.weekly_report_recipients = de.clean_emails(b["weeklyReportRecipients"])
        if "sapBatchRecipients" in b:
            a.sap_batch_recipients = de.clean_emails(b["sapBatchRecipients"])
        if "statementsClientIds" in b:
            known = set(Client.objects.filter(id__in=b["statementsClientIds"]).values_list("id", flat=True))
            a.statements_client_ids = sorted(known)
        a.updated_at = timezone.now()
        a.save()
    return Response(_automation_json(a))


@api_view(["POST"])
def run_job(request, job):
    """Run a job now (ignores the on/off switch)."""
    if job not in JOBS:
        raise ApiError("Unknown job", 404)
    return Response(run(job, force=True))


class ReportSettingsBody(serializers.Serializer):
    label = serializers.CharField(max_length=100, allow_blank=True, required=False)
    splitKeywords = serializers.ListField(child=serializers.CharField(max_length=50), required=False)


@api_view(["GET", "PUT"])
def client_report_settings(request, client_id):
    if not Client.objects.filter(id=client_id).exists():
        raise ApiError("Client not found", 404)
    obj = ClientReportSettings.objects.filter(client_id=client_id).first()
    if request.method == "PUT":
        b = parse(ReportSettingsBody, request.data)
        obj = obj or ClientReportSettings(client_id=client_id)
        if "label" in b:
            obj.label = b["label"].strip()
        if "splitKeywords" in b:
            obj.split_keywords = [k.strip() for k in b["splitKeywords"] if k.strip()]
        obj.updated_at = timezone.now()
        obj.save()
    return Response({
        "clientId": client_id,
        "label": obj.label if obj else "",
        "splitKeywords": obj.split_keywords if obj else [],
    })


# ---------------------------------------------------------------- ageing / statements


def _stage(request):
    return "all" if request.query_params.get("stage") == "all" else "sent"


@api_view(["GET"])
def ageing_report(request):
    from api.reports import ageing

    data = ageing.rows(int_param(request.query_params.get("clientId")), _stage(request))
    summ = ageing.summary(data)
    return Response({"buckets": ageing.BUCKETS, "summary": summ, "totals": ageing.grand_totals(summ), "rows": data})


@api_view(["GET"])
def ageing_download(request):
    from api.reports import ageing
    from api.lib.tracking import today

    client_id = int_param(request.query_params.get("clientId"))
    data = ageing.rows(client_id, _stage(request))
    client = Client.objects.filter(id=client_id).first() if client_id else None
    title = f"Ageing - {client.name}" if client else "Ageing - all clients"
    name = f"Ageing_{client.code if client else 'All'}_{today():%Y%m%d}.xlsx"
    return _xlsx(ageing.excel(data, title), name)


@api_view(["GET"])
def statement_pdf(request, client_id):
    from api.reports import ageing
    from api.lib.tracking import today

    client = Client.objects.filter(id=client_id).first()
    if not client:
        raise ApiError("We could not find that client.", 404)
    pdf = ageing.statement_pdf(client, ageing.rows(client.id, _stage(request)))
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="Statement_{client.code}_{today():%Y%m%d}.pdf"'
    return resp


class StatementSendBody(serializers.Serializer):
    clientIds = serializers.ListField(child=serializers.IntegerField(), allow_empty=False)


@api_view(["POST"])
def statements_send(request):
    from api.reports import ageing

    body = parse(StatementSendBody, request.data)
    return Response({"results": ageing.send_statements(set(body["clientIds"]), request.user)})


# ---------------------------------------------------------------- download reports


def _as_at(request):
    from api.lib.tracking import today

    v = request.query_params.get("asAt")
    return _date(v, "asAt") if v else today()


@api_view(["GET"])
def trade_receivables_download(request):
    from api.reports import distribution

    as_at = _as_at(request)
    client_id = int_param(request.query_params.get("clientId"))
    client = Client.objects.filter(id=client_id).first() if client_id else None
    name = f"Trade_receivables_{client.code if client else 'All'}_{as_at:%Y%m%d}.xlsx"
    return _xlsx(distribution.trade_receivables_xlsx(as_at, client_id), name)


@api_view(["GET"])
def se_report_download(request):
    from api.lib.tracking import today
    from api.models import Location
    from api.reports import distribution

    location_id = int_param(request.query_params.get("locationId"))
    loc = Location.objects.filter(id=location_id).first() if location_id else None
    name = f"SE_report_{(loc.name if loc else 'All').replace(' ', '_')}_{today():%Y%m%d}.xlsx"
    return _xlsx(distribution.se_report_xlsx(location_id, int_param(request.query_params.get("clientId"))), name)


@api_view(["GET"])
def location_report_download(request):
    from api.models import Location
    from api.reports import distribution

    location_id = int_param(request.query_params.get("locationId"))
    loc = Location.objects.filter(id=location_id).first() if location_id else None
    if not loc:
        raise ApiError("Pick a location.", 400)
    as_at = _as_at(request)
    name = f"Location_{loc.name.replace(' ', '_')}_{as_at:%Y%m%d}.xlsx"
    return _xlsx(distribution.location_report_xlsx(loc.id, as_at), name)


# ---------------------------------------------------------------- cash expected vs received


@api_view(["GET"])
def cash_actual(request):
    """?from=YYYY-MM-DD&to=YYYY-MM-DD[&clientId=][&format=pdf|xlsx]. Default: this month so far."""
    from api.lib.tracking import today
    from api.reports import cash_actual as ca

    p = request.query_params
    t = today()
    start = _date(p.get("from"), "from") or t.replace(day=1)
    end = _date(p.get("to"), "to") or t
    data = ca.build(start, end, int_param(p.get("clientId")))
    name = f"Cash_expected_vs_received_{data['start']}_{data['end']}"
    fmt = p.get("format")
    if fmt == "xlsx":
        return _xlsx(ca.excel(data), f"{name}.xlsx")
    if fmt == "pdf":
        resp = HttpResponse(ca.pdf(data), content_type="application/pdf")
        disp = "attachment" if p.get("download") == "1" else "inline"
        resp["Content-Disposition"] = f'{disp}; filename="{name}.pdf"'
        return resp
    return Response(data)


# ---------------------------------------------------------------- stuck documents


@api_view(["GET", "PUT"])
def stuck_documents(request):
    """GET: everything waiting too long at one step. PUT {days: {step: n}}: change the thresholds."""
    from api.lib import stuck

    if request.method == "PUT":
        days = request.data.get("days") if isinstance(request.data, dict) else None
        if not isinstance(days, dict):
            raise ApiError("Send the days for each step", 400)
        clean = {}
        for k, v in days.items():
            if k not in stuck.STEPS:
                raise ApiError(f"Unknown step {k}", 400)
            try:
                n = int(v)
            except (TypeError, ValueError):
                raise ApiError("Days must be a whole number", 400)
            if not 0 <= n <= 365:
                raise ApiError("Days must be between 0 and 365", 400)
            clean[k] = n
        a = automation()
        a.stuck_days = {**(a.stuck_days or {}), **clean}
        a.updated_at = timezone.now()
        a.save(update_fields=["stuck_days", "updated_at"])
    return Response(stuck.build(int_param(request.query_params.get("clientId"))))


# ---------------------------------------------------------------- SE excess, line by line


@api_view(["GET"])
def excess_report(request):
    """?clientId=&from=&to= (SE date)&currency=USD|NGN&format=pdf|xlsx"""
    from api.reports import excess_report as xr

    p = request.query_params
    start, end = _date(p.get("from"), "from"), _date(p.get("to"), "to")
    cur = (p.get("currency") or "").upper() or None
    data = xr.build(int_param(p.get("clientId")), start, end, cur)
    name = "SE_excess_line_by_line" + (f"_{data['start']}_{data['end']}" if start or end else "")
    fmt = p.get("format")
    if fmt == "xlsx":
        return _xlsx(xr.excel(data), f"{name}.xlsx")
    if fmt == "pdf":
        resp = HttpResponse(xr.pdf(data), content_type="application/pdf")
        resp["Content-Disposition"] = f'{"attachment" if p.get("download") == "1" else "inline"}; filename="{name}.pdf"'
        return resp
    return Response(data)
