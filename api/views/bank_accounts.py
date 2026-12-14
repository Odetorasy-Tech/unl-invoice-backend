from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib.errors import ApiError
from api.lib.rows import row
from api.lib.validate import parse
from api.models import BankAccount


def _opt():
    return serializers.CharField(required=False, allow_null=True, allow_blank=True)


class BankAccountBody(serializers.Serializer):
    bankName = serializers.CharField(min_length=1)
    bankAddress = _opt()
    branch = _opt()
    accountName = serializers.CharField(min_length=1)
    accountNumber = serializers.CharField(min_length=1)
    sortCode = _opt()
    swiftCode = _opt()
    abaNumber = _opt()
    correspondentBankName = _opt()
    correspondentBankAddress = _opt()
    correspondentAccountNumber = _opt()
    correspondentSwiftCode = _opt()
    currency = serializers.ChoiceField(choices=["NGN", "USD"])
    active = serializers.BooleanField()


FIELD_MAP = {
    "bankName": "bank_name",
    "bankAddress": "bank_address",
    "branch": "branch",
    "accountName": "account_name",
    "accountNumber": "account_number",
    "sortCode": "sort_code",
    "swiftCode": "swift_code",
    "abaNumber": "aba_number",
    "correspondentBankName": "correspondent_bank_name",
    "correspondentBankAddress": "correspondent_bank_address",
    "correspondentAccountNumber": "correspondent_account_number",
    "correspondentSwiftCode": "correspondent_swift_code",
    "currency": "currency",
    "active": "active",
}


def _apply(account, body):
    for src, dst in FIELD_MAP.items():
        if src in body:
            setattr(account, dst, body[src])


@api_view(["GET", "POST"])
def bank_accounts(request):
    if request.method == "GET":
        return Response([row(a) for a in BankAccount.objects.order_by("bank_name")])
    body = parse(BankAccountBody, request.data)
    account = BankAccount(created_at=timezone.now())
    _apply(account, body)
    account.save(force_insert=True)
    return Response(row(account), status=201)


@api_view(["PUT"])
def bank_account_detail(request, account_id):
    body = parse(BankAccountBody, request.data)
    account = BankAccount.objects.filter(id=account_id).first()
    if not account:
        raise ApiError("Not found", 404)
    _apply(account, body)
    account.updated_at = timezone.now()
    account.save()
    return Response(row(account))
