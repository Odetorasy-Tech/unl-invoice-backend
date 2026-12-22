"""Bank account helpers, including the new per-client default per currency."""
from api.models import BankAccount, ClientDefaultBankAccount

from .errors import ApiError
from .rows import row


def snapshot(account: BankAccount) -> dict:
    """Frozen copy stored on an invoice (same shape Express stored)."""
    return row(account)


def get_bank(bank_account_id) -> BankAccount | None:
    if bank_account_id is None:
        return None
    return BankAccount.objects.filter(id=bank_account_id).first()


def client_defaults(client_id) -> dict:
    """{"NGN": id|None, "USD": id|None}"""
    out = {"NGN": None, "USD": None}
    for d in ClientDefaultBankAccount.objects.filter(client_id=client_id):
        out[d.currency] = d.bank_account_id
    return out


def client_default(client_id, currency) -> BankAccount | None:
    d = (
        ClientDefaultBankAccount.objects.select_related("bank_account")
        .filter(client_id=client_id, currency=currency)
        .first()
    )
    return d.bank_account if d else None


def resolve_bank(client_id, currency, bank_account_id=None) -> BankAccount:
    """
    The bank account an invoice uses: the one picked on the invoice, else the
    client's default for that currency. Raises a 400 if neither exists.
    """
    if bank_account_id:
        account = get_bank(bank_account_id)
        if not account:
            raise ApiError(f"Bank account {bank_account_id} not found", 400)
        if currency and account.currency and account.currency != currency:
            raise ApiError(f"Bank account {account.account_number} is in {account.currency}, but this invoice is paid in "
                           f"{currency}. Pick a {currency} account.", 400)
        return account
    default = client_default(client_id, currency)
    if default:
        return default
    raise ApiError(
            f"No bank account selected and this client has no default {currency} bank account. "
            "Pick one, or set a default in Settings > Clients.",
            400,
        )
