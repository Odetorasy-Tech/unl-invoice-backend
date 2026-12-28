from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from api.lib import business
from api.lib.rows import row
from api.lib.validate import parse
from api.models import CompanySettings


def get_company():
    obj, _ = CompanySettings.objects.get_or_create(id=1, defaults={"name": ""})
    return obj


class CompanyBody(serializers.Serializer):
    name = serializers.CharField(allow_blank=True, required=False)
    # letterhead, TIN, VAT and defaults (keys in api/lib/business.py COMPANY_DEFAULTS)
    profile = serializers.DictField(required=False)

    def validate_profile(self, value):
        unknown = set(value) - set(business.COMPANY_DEFAULTS)
        if unknown:
            raise serializers.ValidationError(f"Unknown company settings: {', '.join(sorted(unknown))}")
        rate = value.get("vatRatePercent")
        if rate is not None and not (0 <= float(rate) <= 100):
            raise serializers.ValidationError("VAT must be between 0 and 100 %")
        return value


@api_view(["GET", "PUT"])
def company(request):
    obj = get_company()
    if request.method == "PUT":
        body = parse(CompanyBody, request.data)
        if "name" in body:
            obj.name = body["name"]
        if "profile" in body:
            obj.profile = {**(obj.profile or {}), **body["profile"]}
        obj.updated_at = timezone.now()
        obj.save()
    data = row(obj)
    data["profile"] = business.company_profile()  # stored values + defaults for missing ones
    return Response(data)


@api_view(["GET"])
@permission_classes([AllowAny])
def health(request):
    return Response({"status": "ok"})
