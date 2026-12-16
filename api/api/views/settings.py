from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from api.lib.rows import row
from api.lib.validate import parse
from api.models import CompanySettings


def get_company():
    obj, _ = CompanySettings.objects.get_or_create(id=1, defaults={"name": ""})
    return obj


class CompanyBody(serializers.Serializer):
    name = serializers.CharField(allow_blank=True)


@api_view(["GET", "PUT"])
def company(request):
    obj = get_company()
    if request.method == "PUT":
        obj.name = parse(CompanyBody, request.data)["name"]
        obj.updated_at = timezone.now()
        obj.save()
    return Response(row(obj))


@api_view(["GET"])
@permission_classes([AllowAny])
def health(request):
    return Response({"status": "ok"})
