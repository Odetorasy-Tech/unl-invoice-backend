from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib.errors import ApiError
from api.lib.rows import row
from api.lib.serial import dec
from api.lib.validate import int_param, parse
from api.models import (
    CATERING_CATEGORIES,
    BankAccount,
    Location,
    LocationCateringPrice,
    LocationExchangeRate,
    LocationPaymentSplit,
    LocationRate,
)


class LocationBody(serializers.Serializer):
    clientId = serializers.IntegerField()
    name = serializers.CharField(min_length=1)
    companySharePercent = serializers.FloatField(min_value=0, max_value=100)
    active = serializers.BooleanField()
    wccWellName = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    wccNetworkAct = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    wccToEmails = serializers.ListField(child=serializers.EmailField(), required=False, allow_null=True)
    wccCcEmails = serializers.ListField(child=serializers.EmailField(), required=False, allow_null=True)


def _emails(values):
    out = []
    for e in values or []:
        e = e.strip().lower()
        if e and e not in out:
            out.append(e)
    return out or None


class DuplicateBody(serializers.Serializer):
    name = serializers.CharField(min_length=1)


class RateBody(serializers.Serializer):
    name = serializers.CharField(min_length=1)
    ngndailyRate = serializers.FloatField(min_value=0)
    usddailyRate = serializers.FloatField(min_value=0)
    active = serializers.BooleanField()
    agreementNo = serializers.CharField(required=False, allow_null=True, allow_blank=True)


class CateringPriceBody(serializers.Serializer):
    ngndailyRate = serializers.FloatField(min_value=0)
    usddailyRate = serializers.FloatField(min_value=0)
    agreementNo = serializers.CharField(required=False, allow_null=True, allow_blank=True)


class SplitBody(serializers.Serializer):
    bankAccountId = serializers.IntegerField()
    splitType = serializers.ChoiceField(choices=["PERCENT", "CURRENCY"])
    percent = serializers.FloatField(min_value=0, max_value=100, required=False, allow_null=True)
    payableIn = serializers.ChoiceField(choices=["USD", "NGN", "EUR", "GBP"])

    def validate(self, data):
        if data["splitType"] == "PERCENT" and data.get("percent") is None:
            raise serializers.ValidationError({"percent": "Percent is required when splitType is PERCENT"})
        return data


def _split_bank_mismatch(bank_account_id, payable_in):
    account = BankAccount.objects.filter(id=bank_account_id).first()
    if not account:
        return "Bank account not found"
    if account.currency != payable_in:
        return (
            f"Bank account currency ({account.currency}) does not match the split's payable currency ({payable_in})"
        )
    return None


def location_detail(location_id):
    location = Location.objects.filter(id=location_id).first()
    if not location:
        return None
    data = row(location)
    data["rates"] = [row(r) for r in LocationRate.objects.filter(location_id=location_id).order_by("name")]
    data["cateringPrices"] = [row(p) for p in LocationCateringPrice.objects.filter(location_id=location_id)]
    data["paymentSplits"] = [row(s) for s in LocationPaymentSplit.objects.filter(location_id=location_id)]
    return data


@api_view(["GET", "POST"])
def locations(request):
    if request.method == "GET":
        qs = Location.objects.order_by("name")
        client_id = int_param(request.query_params.get("clientId"))
        if client_id:
            qs = qs.filter(client_id=client_id)
        return Response([row(l) for l in qs])

    body = parse(LocationBody, request.data)
    with transaction.atomic():
        location = Location.objects.create(
            client_id=body["clientId"],
            name=body["name"],
            company_share_percent=dec(body["companySharePercent"]),
            active=body["active"],
            wcc_well_name=body.get("wccWellName") or None,
            wcc_network_act=body.get("wccNetworkAct") or None,
            wcc_to_emails=_emails(body.get("wccToEmails")),
            wcc_cc_emails=_emails(body.get("wccCcEmails")),
        )
        # The 4 fixed catering categories always exist, starting at price 0.
        LocationCateringPrice.objects.bulk_create(
            [LocationCateringPrice(location_id=location.id, category=c) for c in CATERING_CATEGORIES]
        )
    return Response(location_detail(location.id), status=201)


@api_view(["GET", "PUT", "DELETE"])
def location_item(request, location_id):
    if request.method == "GET":
        detail = location_detail(location_id)
        if not detail:
            raise ApiError("Not found", 404)
        return Response(detail)

    if request.method == "DELETE":
        with transaction.atomic():
            LocationRate.objects.filter(location_id=location_id).delete()
            LocationCateringPrice.objects.filter(location_id=location_id).delete()
            LocationPaymentSplit.objects.filter(location_id=location_id).delete()
            deleted, _ = Location.objects.filter(id=location_id).delete()
        if not deleted:
            raise ApiError("Not found", 404)
        return Response(status=204)

    body = parse(LocationBody, request.data)
    location = Location.objects.filter(id=location_id).first()
    if not location:
        raise ApiError("Not found", 404)
    location.client_id = body["clientId"]
    location.name = body["name"]
    location.company_share_percent = dec(body["companySharePercent"])
    location.active = body["active"]
    location.wcc_well_name = body.get("wccWellName") or None
    location.wcc_network_act = body.get("wccNetworkAct") or None
    if "wccToEmails" in body:
        location.wcc_to_emails = _emails(body.get("wccToEmails"))
    if "wccCcEmails" in body:
        location.wcc_cc_emails = _emails(body.get("wccCcEmails"))
    location.updated_at = timezone.now()
    location.save()
    return Response(location_detail(location_id))


@api_view(["POST"])
def duplicate_location(request, location_id):
    """Copy a location (share %, WCC defaults, rates, catering prices, splits) under a new name."""
    body = parse(DuplicateBody, request.data)
    source = Location.objects.filter(id=location_id).first()
    if not source:
        raise ApiError("Not found", 404)
    with transaction.atomic():
        new = Location.objects.create(
            client_id=source.client_id,
            name=body["name"],
            company_share_percent=source.company_share_percent,
            active=source.active,
            wcc_well_name=source.wcc_well_name,
            wcc_network_act=source.wcc_network_act,
        )
        LocationRate.objects.bulk_create(
            [
                LocationRate(
                    location_id=new.id,
                    name=r.name,
                    ngn_daily_rate=r.ngn_daily_rate,
                    usd_daily_rate=r.usd_daily_rate,
                    active=r.active,
                    agreement_no=r.agreement_no,
                )
                for r in LocationRate.objects.filter(location_id=source.id)
            ]
        )
        existing = {p.category: p for p in LocationCateringPrice.objects.filter(location_id=source.id)}
        LocationCateringPrice.objects.bulk_create(
            [
                LocationCateringPrice(
                    location_id=new.id,
                    category=c,
                    ngn_daily_rate=existing[c].ngn_daily_rate if c in existing else 0,
                    usd_daily_rate=existing[c].usd_daily_rate if c in existing else 0,
                    agreement_no=existing[c].agreement_no if c in existing else None,
                )
                for c in CATERING_CATEGORIES
            ]
        )
        LocationPaymentSplit.objects.bulk_create(
            [
                LocationPaymentSplit(
                    location_id=new.id,
                    bank_account_id=s.bank_account_id,
                    split_type=s.split_type,
                    percent=s.percent,
                    payable_in=s.payable_in,
                )
                for s in LocationPaymentSplit.objects.filter(location_id=source.id)
            ]
        )
    return Response(location_detail(new.id), status=201)


@api_view(["POST"])
def create_rate(request, location_id):
    body = parse(RateBody, request.data)
    rate = LocationRate.objects.create(
        location_id=location_id,
        name=body["name"],
        ngn_daily_rate=dec(body["ngndailyRate"]),
        usd_daily_rate=dec(body["usddailyRate"]),
        active=body["active"],
        agreement_no=body.get("agreementNo") or None,
    )
    return Response(row(rate), status=201)


@api_view(["PUT"])
def update_rate(request, rate_id):
    body = parse(RateBody, request.data)
    rate = LocationRate.objects.filter(id=rate_id).first()
    if not rate:
        raise ApiError("Not found", 404)
    rate.name = body["name"]
    rate.ngn_daily_rate = dec(body["ngndailyRate"])
    rate.usd_daily_rate = dec(body["usddailyRate"])
    rate.active = body["active"]
    rate.agreement_no = body.get("agreementNo") or None
    rate.updated_at = timezone.now()
    rate.save()
    return Response(row(rate))


@api_view(["PUT"])
def update_catering_price(request, price_id):
    body = parse(CateringPriceBody, request.data)
    price = LocationCateringPrice.objects.filter(id=price_id).first()
    if not price:
        raise ApiError("Not found", 404)
    price.ngn_daily_rate = dec(body["ngndailyRate"])
    price.usd_daily_rate = dec(body["usddailyRate"])
    price.agreement_no = body.get("agreementNo") or None
    price.updated_at = timezone.now()
    price.save()
    return Response(row(price))


def _split_values(body):
    return {
        "bank_account_id": body["bankAccountId"],
        "split_type": body["splitType"],
        "percent": None if body["splitType"] == "CURRENCY" or body.get("percent") is None else dec(body["percent"]),
        "payable_in": body["payableIn"],
    }


@api_view(["POST"])
def create_split(request, location_id):
    body = parse(SplitBody, request.data)
    mismatch = _split_bank_mismatch(body["bankAccountId"], body["payableIn"])
    if mismatch:
        raise ApiError(mismatch, 400)
    split = LocationPaymentSplit.objects.create(location_id=location_id, **_split_values(body))
    return Response(row(split), status=201)


@api_view(["PUT", "DELETE"])
def split_item(request, split_id):
    if request.method == "DELETE":
        LocationPaymentSplit.objects.filter(id=split_id).delete()
        return Response(status=204)
    body = parse(SplitBody, request.data)
    mismatch = _split_bank_mismatch(body["bankAccountId"], body["payableIn"])
    if mismatch:
        raise ApiError(mismatch, 400)
    split = LocationPaymentSplit.objects.filter(id=split_id).first()
    if not split:
        raise ApiError("Not found", 404)
    for k, v in _split_values(body).items():
        setattr(split, k, v)
    split.updated_at = timezone.now()
    split.save()
    return Response(row(split))


class ExchangeRateBody(serializers.Serializer):
    rate = serializers.DecimalField(max_digits=20, decimal_places=4, min_value=Decimal("0.0001"))
    effectiveDate = serializers.DateField(required=False, allow_null=True)
    note = serializers.CharField(required=False, allow_blank=True, default="")


@api_view(["GET", "POST"])
def exchange_rate(request, location_id):
    """The location's exchange rate (naira per 1 US dollar) and every rate it has had."""
    location = Location.objects.filter(id=location_id).first()
    if not location:
        raise ApiError("Location not found. Refresh the page.", 404)
    if request.method == "POST":
        b = parse(ExchangeRateBody, request.data)
        when = b.get("effectiveDate") or timezone.localdate()
        with transaction.atomic():
            LocationExchangeRate.objects.create(
                location_id=location.id, rate=b["rate"], effective_date=when, note=b.get("note", ""),
                created_by_user_id=str(getattr(request.user, "id", "") or ""),
            )
            location.exchange_rate, location.exchange_rate_date = b["rate"], when
            location.updated_at = timezone.now()
            location.save(update_fields=["exchange_rate", "exchange_rate_date", "updated_at"])
    history = LocationExchangeRate.objects.filter(location_id=location.id).order_by("-effective_date", "-id")[:100]
    return Response({
        "rate": float(location.exchange_rate) if location.exchange_rate is not None else None,
        "date": location.exchange_rate_date.isoformat() if location.exchange_rate_date else None,
        "history": [{"rate": float(h.rate), "date": h.effective_date.isoformat(), "note": h.note,
                     "createdAt": h.created_at.isoformat()} for h in history],
    })
