"""
Models for the existing Uniterm Invoice database.

The original tables already exist (created by the old Drizzle schema,
copied from Supabase), so their models are `managed = False`: Django reads
and writes rows but never creates or alters them. The new tables at the
bottom of this file are normal Django models created by
`python manage.py migrate` (api/migrations).

Field and column names mirror the old Drizzle schema exactly.
"""
import uuid
from decimal import Decimal

from django.db import models
from django.utils import timezone

CURRENCIES = [("NGN", "NGN"), ("USD", "USD")]


def new_uuid():
    return str(uuid.uuid4())


class Unmanaged(models.Model):
    class Meta:
        abstract = True
        managed = False


# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------


class AppUser(Unmanaged):
    id = models.CharField(primary_key=True, max_length=64, default=new_uuid)
    email = models.CharField(max_length=320, unique=True)
    first_name = models.CharField(max_length=255, null=True, blank=True)
    last_name = models.CharField(max_length=255, null=True, blank=True)
    profile_image_url = models.CharField(max_length=2000, null=True, blank=True)
    signature = models.CharField(max_length=2000, null=True, blank=True)
    position = models.CharField(max_length=255, null=True, blank=True)
    # Old rows: Node scrypt "saltHex:hashHex". New/rehashed rows: Argon2id.
    password_hash = models.CharField(max_length=512, null=True, blank=True)
    mfa_enabled = models.BooleanField(default=False)
    mfa_secret = models.CharField(max_length=255, null=True, blank=True)
    mfa_backup_codes = models.JSONField(null=True, blank=True)
    # Added by migration 0002 (ALTER TABLE). VIEWER < PREPARER < APPROVER < ADMIN.
    role = models.CharField(max_length=10, default="PREPARER")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta(Unmanaged.Meta):
        db_table = "users"

    # DRF checks these on request.user
    is_authenticated = True
    is_active = True

    @property
    def full_name(self):
        name = " ".join(p for p in [self.first_name, self.last_name] if p).strip()
        return name or self.email or ""


class Session(Unmanaged):
    id = models.CharField(primary_key=True, max_length=64, default=new_uuid)
    user = models.ForeignKey(AppUser, on_delete=models.CASCADE, db_column="user_id", related_name="+")
    token = models.CharField(max_length=128, unique=True)  # sha256 hex of the raw token
    expires_at = models.DateTimeField()
    user_agent = models.CharField(max_length=1000, null=True, blank=True)
    ip_address = models.CharField(max_length=100, null=True, blank=True)
    # migration 0035: last request; a session unused for SESSION_IDLE_HOURS ends
    last_seen_at = models.DateTimeField(null=True, blank=True)

    class Meta(Unmanaged.Meta):
        db_table = "sessions"


class AuthThrottle(models.Model):
    """One failed login or MFA attempt (api/lib/throttle.py)."""

    id = models.BigAutoField(primary_key=True)
    key = models.CharField(max_length=200)
    at = models.DateTimeField()

    class Meta:
        db_table = "auth_throttle"
        indexes = [models.Index(fields=["key", "at"], name="auth_throttle_key_at")]


# --------------------------------------------------------------------------
# Settings, clients, bank accounts
# --------------------------------------------------------------------------


class CompanySettings(Unmanaged):
    id = models.AutoField(primary_key=True)
    name = models.TextField(default="")
    # migration 0036: letterhead, TIN, VAT, defaults (api/lib/business.py)
    profile = models.JSONField(default=dict)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta(Unmanaged.Meta):
        db_table = "company_settings"


class Client(Unmanaged):
    id = models.AutoField(primary_key=True)
    code = models.TextField(unique=True)
    name = models.TextField()
    payment_terms_days = models.IntegerField(default=15)
    address_lines = models.JSONField(default=list)
    uses_wcc = models.BooleanField(default=False)
    uses_catering_breakdown = models.BooleanField(default=False)
    uses_rig_rate_breakdown = models.BooleanField(default=False)
    wcc_vendor_number = models.TextField(null=True, blank=True)
    wcc_agreement_no = models.TextField(null=True, blank=True)
    # migration 0036: invoice layout and form defaults for this client (api/lib/business.py)
    invoice_profile = models.JSONField(default=dict)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta(Unmanaged.Meta):
        db_table = "clients"


class BankAccount(Unmanaged):
    id = models.AutoField(primary_key=True)
    bank_name = models.TextField()
    bank_address = models.TextField(null=True, blank=True)
    branch = models.TextField(null=True, blank=True)
    account_name = models.TextField()
    account_number = models.TextField()
    sort_code = models.TextField(null=True, blank=True)
    swift_code = models.TextField(null=True, blank=True)
    aba_number = models.TextField(null=True, blank=True)
    correspondent_bank_name = models.TextField(null=True, blank=True)
    correspondent_bank_address = models.TextField(null=True, blank=True)
    correspondent_account_number = models.TextField(null=True, blank=True)
    correspondent_swift_code = models.TextField(null=True, blank=True)
    currency = models.CharField(max_length=3, choices=CURRENCIES)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta(Unmanaged.Meta):
        db_table = "bank_accounts"


class ClientDefaultBankAccount(models.Model):
    """NEW (migration 0001): default bank account per client per currency."""

    id = models.AutoField(primary_key=True)
    client = models.ForeignKey(Client, on_delete=models.CASCADE, db_column="client_id", related_name="+")
    currency = models.CharField(max_length=3, choices=CURRENCIES)
    bank_account = models.ForeignKey(
        BankAccount, on_delete=models.CASCADE, db_column="bank_account_id", related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "client_default_bank_accounts"
        constraints = [
            models.UniqueConstraint(fields=["client", "currency"], name="client_default_bank_accounts_client_currency_unique")
        ]


# --------------------------------------------------------------------------
# Locations
# --------------------------------------------------------------------------


class Location(Unmanaged):
    id = models.AutoField(primary_key=True)
    client = models.ForeignKey(Client, on_delete=models.DO_NOTHING, db_column="client_id", related_name="+")
    name = models.TextField()
    company_share_percent = models.DecimalField(max_digits=5, decimal_places=2)
    active = models.BooleanField(default=True)
    wcc_well_name = models.TextField(null=True, blank=True)
    wcc_network_act = models.TextField(null=True, blank=True)
    # who WCCs for this location are emailed to (empty = the client's usual recipients). Migration 0020.
    wcc_to_emails = models.JSONField(null=True, blank=True)
    wcc_cc_emails = models.JSONField(null=True, blank=True)
    # naira per 1 US dollar for this location (migration 0025); every change kept in LocationExchangeRate
    exchange_rate = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    exchange_rate_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta(Unmanaged.Meta):
        db_table = "locations"


class LocationRate(Unmanaged):
    id = models.AutoField(primary_key=True)
    location = models.ForeignKey(Location, on_delete=models.DO_NOTHING, db_column="location_id", related_name="+")
    name = models.TextField()
    ngn_daily_rate = models.DecimalField(max_digits=20, decimal_places=4, default=0)
    usd_daily_rate = models.DecimalField(max_digits=20, decimal_places=4, default=0)
    active = models.BooleanField(default=True)
    agreement_no = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta(Unmanaged.Meta):
        db_table = "location_rates"


CATERING_CATEGORIES = [
    "EXTRA_BREAKFAST",
    "EXTRA_LUNCH_DINNER",
    "FULL_ACCOMMODATION",
    "ACCOMMODATION_WITHOUT_FOOD",
]


class LocationCateringPrice(Unmanaged):
    id = models.AutoField(primary_key=True)
    location = models.ForeignKey(Location, on_delete=models.DO_NOTHING, db_column="location_id", related_name="+")
    category = models.CharField(max_length=40)
    ngn_daily_rate = models.DecimalField(max_digits=20, decimal_places=4, default=0)
    usd_daily_rate = models.DecimalField(max_digits=20, decimal_places=4, default=0)
    agreement_no = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta(Unmanaged.Meta):
        db_table = "location_catering_prices"


class LocationPaymentSplit(Unmanaged):
    id = models.AutoField(primary_key=True)
    location = models.ForeignKey(Location, on_delete=models.DO_NOTHING, db_column="location_id", related_name="+")
    bank_account = models.ForeignKey(
        BankAccount, on_delete=models.DO_NOTHING, db_column="bank_account_id", related_name="+"
    )
    split_type = models.CharField(max_length=10, default="PERCENT")  # PERCENT | CURRENCY
    percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    payable_in = models.CharField(max_length=3, default="USD")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta(Unmanaged.Meta):
        db_table = "location_payment_splits"


# --------------------------------------------------------------------------
# Shared payment ledger columns
# --------------------------------------------------------------------------


class PaymentColumns(models.Model):
    id = models.AutoField(primary_key=True)
    payment_date = models.TextField()
    gross_amount = models.DecimalField(max_digits=20, decimal_places=4)
    vat_deducted = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    wht_amount = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    ncd_amount = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    cabotage_tax_amount = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    bank_charges = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    net_amount_received = models.DecimalField(max_digits=20, decimal_places=4)
    reference = models.TextField(null=True, blank=True)
    receipt_id = models.IntegerField(null=True, blank=True)  # the bank receipt it came from (migration 0022)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        abstract = True
        managed = False


class DocumentColumns(models.Model):
    id = models.AutoField(primary_key=True)
    object_path = models.TextField()
    filename = models.TextField()
    content_type = models.TextField()
    sort_order = models.IntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)
    # Added by migration 0005 (ALTER TABLE). Set once the file was shrunk /
    # turned into a PDF; original_size/final_size in bytes.
    optimized_at = models.DateTimeField(null=True, blank=True)
    original_size = models.IntegerField(null=True, blank=True)
    final_size = models.IntegerField(null=True, blank=True)

    class Meta:
        abstract = True
        managed = False


# --------------------------------------------------------------------------
# Invoices
# --------------------------------------------------------------------------


class RealInvoiceManager(models.Manager):
    """Invoice.objects leaves out pro formas, so reports, SAP, tracking and payments never see them."""

    def get_queryset(self):
        return super().get_queryset().filter(is_proforma=False)


class Invoice(Unmanaged):
    objects = RealInvoiceManager()
    all_objects = models.Manager()  # invoices and pro formas

    id = models.AutoField(primary_key=True)
    invoice_number = models.TextField(unique=True)
    invoice_date = models.TextField()
    invoice_type = models.CharField(max_length=10)  # PO | NON_PO | NONE
    client = models.ForeignKey(Client, on_delete=models.DO_NOTHING, db_column="client_id", related_name="+")
    po_number = models.TextField(null=True, blank=True)
    description = models.TextField(null=True, blank=True)
    non_po_ref_no = models.TextField(null=True, blank=True)
    se_number = models.TextField(null=True, blank=True)
    rig_well_name = models.TextField()
    period = models.TextField()
    contract_no = models.TextField(null=True, blank=True)
    currency = models.CharField(max_length=3)
    markup_percent = models.DecimalField(max_digits=5, decimal_places=2, default=10)
    # a set markup value instead of a percentage (markup_percent then holds what it works out to).
    # Column added by migration 0017 (RunSQL).
    markup_amount = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    line_items = models.JSONField(default=list)
    sub_total_a = models.DecimalField(max_digits=20, decimal_places=4)
    service_charge = models.DecimalField(max_digits=20, decimal_places=4)
    apply_vat_on_subtotal = models.BooleanField(default=False, db_column="applyvatonsubtotal")
    sub_total_b = models.DecimalField(max_digits=20, decimal_places=4)
    vat = models.DecimalField(max_digits=20, decimal_places=4)
    total = models.DecimalField(max_digits=20, decimal_places=4)
    is_split = models.BooleanField(default=False)
    split_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    split_currency = models.CharField(max_length=3, null=True, blank=True)
    split_amount = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    split_batch_id = models.TextField(null=True, blank=True)
    prepared_by = models.TextField(null=True, blank=True)
    prepared_by_position = models.TextField(null=True, blank=True)
    prepared_by_signature = models.TextField(null=True, blank=True)
    bank_account = models.ForeignKey(
        BankAccount, on_delete=models.DO_NOTHING, db_column="bank_account_id", null=True, related_name="+"
    )
    bank_account_snapshot = models.JSONField(null=True, blank=True)
    sent_date = models.TextField(null=True, blank=True)
    due_date = models.TextField(null=True, blank=True)
    rejected_date = models.TextField(null=True, blank=True)
    resubmitted_date = models.TextField(null=True, blank=True)
    payment_terms_days = models.IntegerField(null=True, blank=True)  # migration 0029; empty = client's default
    posted = models.BooleanField(default=False)
    sap_sales_order_number = models.TextField(null=True, blank=True)
    # migration 0034: SENDING / UNCERTAIN while a direct SAP send is running or its answer was lost
    sap_send_state = models.TextField(null=True, blank=True)
    vat_rate = models.DecimalField(max_digits=7, decimal_places=4, null=True, blank=True)  # migration 0036
    sap_send_started_at = models.DateTimeField(null=True, blank=True)
    sap_invoice_number = models.TextField(null=True, blank=True)
    paid = models.BooleanField(default=False)
    payment_advice_number = models.TextField(null=True, blank=True)
    # pro forma: no bank details, own numbering (UNL<code>PF...), kept out of SAP/reports/tracking.
    # Column added by migration 0014 (RunSQL).
    is_proforma = models.BooleanField(default=False)
    # value when raised as a pro forma (before VAT), kept after it is converted: what its SEs must cover
    pfi_value = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)  # migration 0031
    pfi_currency = models.CharField(max_length=3, null=True, blank=True)
    # SAP choices (migration 0024): one sales unit for the whole invoice; products per line live in
    # line_items[i]["sapProduct"]; the service-charge line's product here. Empty = automatic.
    sap_sales_unit = models.TextField(null=True, blank=True)
    sap_markup_product = models.TextField(null=True, blank=True)
    # "TRACKER" when added from an uploaded offline tracker. Column added by migration 0019 (RunSQL).
    source = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta(Unmanaged.Meta):
        db_table = "invoices"


class InvoicePayment(PaymentColumns):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, db_column="invoice_id", related_name="+")

    class Meta(PaymentColumns.Meta):
        db_table = "invoice_payments"


class InvoiceDocument(DocumentColumns):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, db_column="invoice_id", related_name="+")

    class Meta(DocumentColumns.Meta):
        db_table = "invoice_documents"


# --------------------------------------------------------------------------
# Location invoices
# --------------------------------------------------------------------------


class LocationInvoice(Unmanaged):
    id = models.AutoField(primary_key=True)
    invoice_number = models.TextField(unique=True)
    kind = models.CharField(max_length=10)  # RIG_RATE | CATERING
    se_number = models.TextField(null=True, blank=True)
    po_number = models.TextField(null=True, blank=True)
    location = models.ForeignKey(Location, on_delete=models.DO_NOTHING, db_column="location_id", related_name="+")
    location_name = models.TextField()
    client = models.ForeignKey(Client, on_delete=models.DO_NOTHING, db_column="client_id", related_name="+")
    client_name = models.TextField()
    period = models.TextField()
    invoice_date = models.TextField()
    currency = models.TextField(default="USD")
    split_batch_id = models.TextField()
    prepared_by = models.TextField(null=True, blank=True)
    prepared_by_position = models.TextField(null=True, blank=True)
    prepared_by_signature = models.TextField(null=True, blank=True)
    split_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    bank_account = models.ForeignKey(
        BankAccount, on_delete=models.DO_NOTHING, db_column="bank_account_id", related_name="+"
    )
    bank_account_snapshot = models.JSONField()
    sub_total = models.DecimalField(max_digits=20, decimal_places=4)
    split_amount = models.DecimalField(max_digits=20, decimal_places=4)
    vat = models.DecimalField(max_digits=20, decimal_places=4)
    total = models.DecimalField(max_digits=20, decimal_places=4)
    posted = models.BooleanField(default=False)
    paid = models.BooleanField(default=False)
    sent_date = models.TextField(null=True, blank=True)
    payment_terms_days = models.IntegerField(null=True, blank=True)  # migration 0029; empty = client's default
    due_date = models.TextField(null=True, blank=True)
    rejected_date = models.TextField(null=True, blank=True)
    resubmitted_date = models.TextField(null=True, blank=True)
    payment_advice_number = models.TextField(null=True, blank=True)
    # Added by migration 0001 (ALTER TABLE): SAP references, like general invoices have.
    sap_sales_order_number = models.TextField(null=True, blank=True)
    # migration 0034: SENDING / UNCERTAIN while a direct SAP send is running or its answer was lost
    sap_send_state = models.TextField(null=True, blank=True)
    vat_rate = models.DecimalField(max_digits=7, decimal_places=4, null=True, blank=True)  # migration 0036
    sap_send_started_at = models.DateTimeField(null=True, blank=True)
    sap_invoice_number = models.TextField(null=True, blank=True)
    # SAP choices (migration 0024). Empty = the location defaults.
    sap_sales_unit = models.TextField(null=True, blank=True)
    sap_product = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta(Unmanaged.Meta):
        db_table = "location_invoices"


class LocationInvoiceRateLine(Unmanaged):
    id = models.AutoField(primary_key=True)
    location_invoice = models.ForeignKey(
        LocationInvoice, on_delete=models.CASCADE, db_column="location_invoice_id", related_name="+"
    )
    rate_name = models.TextField()
    currency = models.CharField(max_length=3, default="USD")
    daily_rate = models.DecimalField(max_digits=20, decimal_places=4)
    hours_worked = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    days = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    company_share_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    billable_days = models.DecimalField(max_digits=10, decimal_places=3)
    amount = models.DecimalField(max_digits=20, decimal_places=4)
    sap_product = models.TextField(null=True, blank=True)  # migration 0028; empty = invoice default

    class Meta(Unmanaged.Meta):
        db_table = "location_invoice_rate_lines"


class LocationInvoiceCateringLine(Unmanaged):
    id = models.AutoField(primary_key=True)
    location_invoice = models.ForeignKey(
        LocationInvoice, on_delete=models.CASCADE, db_column="location_invoice_id", related_name="+"
    )
    category = models.CharField(max_length=40)
    currency = models.CharField(max_length=3, default="USD")
    unit_price = models.DecimalField(max_digits=20, decimal_places=4)
    quantity = models.IntegerField()
    amount = models.DecimalField(max_digits=20, decimal_places=4)
    sap_product = models.TextField(null=True, blank=True)  # migration 0028; empty = invoice default

    class Meta(Unmanaged.Meta):
        db_table = "location_invoice_catering_lines"


class LocationInvoicePayment(PaymentColumns):
    location_invoice = models.ForeignKey(
        LocationInvoice, on_delete=models.CASCADE, db_column="location_invoice_id", related_name="+"
    )

    class Meta(PaymentColumns.Meta):
        db_table = "location_invoice_payments"


class LocationInvoiceDocument(DocumentColumns):
    location_invoice = models.ForeignKey(
        LocationInvoice, on_delete=models.CASCADE, db_column="location_invoice_id", related_name="+"
    )

    class Meta(DocumentColumns.Meta):
        db_table = "location_invoice_documents"


# --------------------------------------------------------------------------
# Debit notes
# --------------------------------------------------------------------------


class DebitNote(Unmanaged):
    id = models.AutoField(primary_key=True)
    debit_note_number = models.TextField(unique=True)
    client = models.ForeignKey(Client, on_delete=models.DO_NOTHING, db_column="client_id", related_name="+")
    date = models.TextField()
    description = models.TextField()
    amount = models.DecimalField(max_digits=20, decimal_places=4)
    currency = models.CharField(max_length=3)
    prepared_by = models.TextField(null=True, blank=True)
    prepared_by_position = models.TextField(null=True, blank=True)
    prepared_by_signature = models.TextField(null=True, blank=True)
    sent_date = models.TextField(null=True, blank=True)
    rejected_date = models.TextField(null=True, blank=True)
    resubmitted_date = models.TextField(null=True, blank=True)
    paid = models.BooleanField(default=False)
    paid_date = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta(Unmanaged.Meta):
        db_table = "debit_notes"


class DebitNotePayment(PaymentColumns):
    debit_note = models.ForeignKey(DebitNote, on_delete=models.CASCADE, db_column="debit_note_id", related_name="+")

    class Meta(PaymentColumns.Meta):
        db_table = "debit_note_payments"


class DebitNoteDocument(DocumentColumns):
    debit_note = models.ForeignKey(DebitNote, on_delete=models.CASCADE, db_column="debit_note_id", related_name="+")

    class Meta(DocumentColumns.Meta):
        db_table = "debit_note_documents"


# --------------------------------------------------------------------------
# WCC (work completion certificates)
# --------------------------------------------------------------------------


class Wcc(Unmanaged):
    id = models.AutoField(primary_key=True)
    wcc_number = models.TextField(unique=True)
    wcc_type = models.CharField(max_length=10, default="NORMAL")
    client = models.ForeignKey(Client, on_delete=models.DO_NOTHING, db_column="client_id", related_name="+")
    vendor_number = models.TextField(null=True, blank=True)
    vendor_name = models.TextField(null=True, blank=True)
    agreement_no = models.TextField(null=True, blank=True)
    po_number = models.TextField(null=True, blank=True)
    well_name = models.TextField(null=True, blank=True)
    job_description = models.TextField(null=True, blank=True)
    service_entry_number = models.TextField(null=True, blank=True)
    network_act = models.TextField(null=True, blank=True)
    remarks = models.TextField(null=True, blank=True)
    total_usd = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    total_ngn = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    prepared_by_name = models.TextField(null=True, blank=True)
    prepared_by_title = models.TextField(null=True, blank=True)
    invoicing_source_type = models.CharField(max_length=20, null=True, blank=True)
    invoicing_source_date = models.TextField(null=True, blank=True)
    location_id = models.IntegerField(null=True, blank=True)  # every WCC belongs to a location. Migration 0020.
    # Currency (migration 0025): the WCC value is in value_currency; split_percent of it goes to the
    # other currency at fx_rate (naira per dollar, the location's rate when it was worked out).
    # alloc_usd / alloc_ngn = what must be covered in each currency (kept for history).
    value_currency = models.TextField(null=True, blank=True)  # USD | NGN | BOTH (dual); empty = older WCC (totals as typed)
    split_enabled = models.BooleanField(default=False)
    split_percent = models.DecimalField(max_digits=7, decimal_places=4, null=True, blank=True)
    fx_rate = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    fx_rate_date = models.DateField(null=True, blank=True)
    alloc_usd = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    alloc_ngn = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta(Unmanaged.Meta):
        db_table = "wccs"


class WccLineItem(Unmanaged):
    id = models.AutoField(primary_key=True)
    wcc = models.ForeignKey(Wcc, on_delete=models.CASCADE, db_column="wcc_id", related_name="+")
    agreement_service_item_number = models.TextField(null=True, blank=True)
    description = models.TextField()
    quantity = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    actual_qty = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    uom = models.TextField(null=True, blank=True)
    split_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    effective_qty = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    rate_usd = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    rate_ngn = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    amount_usd = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    amount_ngn = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    line_role = models.TextField(null=True, blank=True)
    po_number = models.TextField(null=True, blank=True)
    service_entry_number = models.TextField(null=True, blank=True)
    converted_to_po = models.BooleanField(default=False)

    class Meta(Unmanaged.Meta):
        db_table = "wcc_line_items"


class WccDocument(DocumentColumns):
    wcc = models.ForeignKey(Wcc, on_delete=models.CASCADE, db_column="wcc_id", related_name="+")

    class Meta(DocumentColumns.Meta):
        db_table = "wcc_documents"


# --------------------------------------------------------------------------
# NEW tables below are managed by Django migrations (api/migrations).
# --------------------------------------------------------------------------

# Email


class EmailSettings(models.Model):
    """Single row, id=1. General CC applied to every outgoing document email."""

    id = models.AutoField(primary_key=True)
    general_cc = models.JSONField(default=list)
    reply_to = models.TextField(null=True, blank=True)
    # Added by migration 0003. Blank = EMAIL_BACKEND env default. See api/lib/mailer.py.
    provider = models.CharField(max_length=20, blank=True, default="")
    fallback_provider = models.CharField(max_length=20, blank=True, default="")
    # Added by migration 0007: client emails go to an approver first.
    approval_required = models.BooleanField(default=False)
    default_approver_user_id = models.CharField(max_length=64, null=True, blank=True)
    default_approver_email = models.CharField(max_length=320, blank=True, default="")  # migration 0008
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "email_settings"


class EmailApproval(models.Model):
    """
    A client email waiting for a supervisor. The supervisor gets the PDF
    package by email and approves offline (replies / says so); then the
    preparer clicks "Approved - send to client" (one or many at once) and the
    prepared email goes to the client. An approver who is an app user can
    also decide in the app.
    """

    STATUSES = ["PENDING", "SENT", "REJECTED", "FAILED", "REPLACED"]  # REPLACED = resent for approval

    id = models.AutoField(primary_key=True)
    document_type = models.CharField(max_length=20)  # INVOICE | LOCATION_INVOICE | WCC
    bundle_key = models.CharField(max_length=100)  # invoice id / split batch id / wcc id
    document_ids = models.JSONField(default=list)
    client_id = models.IntegerField()
    summary = models.TextField(blank=True, default="")  # e.g. invoice numbers, for lists
    requested_by_user_id = models.CharField(max_length=64)
    approver_user_id = models.CharField(max_length=64, blank=True, default="")  # "" = approver not in the app
    # Added by migration 0008: approver who is not an app user (approves by email/in person).
    approver_email = models.CharField(max_length=320, blank=True, default="")
    approver_name = models.CharField(max_length=200, blank=True, default="")
    to_emails = models.JSONField(default=list)
    cc_emails = models.JSONField(default=list)
    subject = models.TextField()
    body = models.TextField(blank=True, default="")
    mark_as_sent = models.BooleanField(default=True)
    use_effective_quantity_only = models.BooleanField(default=False)
    request_note = models.TextField(blank=True, default="")
    status = models.CharField(max_length=10, default="PENDING")
    decision_note = models.TextField(blank=True, default="")
    decided_by_user_id = models.CharField(max_length=64, null=True, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    sent_log_id = models.IntegerField(null=True, blank=True)
    error = models.TextField(blank=True, default="")
    # PDFs made in the browser: [{"documentId", "objectPath"}]; empty = the server draws them
    attachments = models.JSONField(blank=True, default=list)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "email_approvals"
        indexes = [models.Index(fields=["status", "approver_user_id"], name="email_approvals_status_idx")]


class MicrosoftConnection(models.Model):
    """
    Single row, id=1: the Microsoft account connected with "Connect my Outlook".
    The refresh token is encrypted with a key derived from AUTH_SECRET.
    """

    id = models.AutoField(primary_key=True)
    email = models.CharField(max_length=320)
    display_name = models.CharField(max_length=200, blank=True, default="")
    refresh_token_enc = models.TextField()
    connected_by_user_id = models.CharField(max_length=64, null=True, blank=True)
    connected_at = models.DateTimeField(default=timezone.now)
    last_used_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "microsoft_connections"


class SapConnection(models.Model):
    """
    Single row, id=1: login the app uses to create sales orders in SAP ByD
    (ManageSalesOrderIn web service). Password encrypted (api/lib/crypto.py).
    """

    id = models.AutoField(primary_key=True)
    endpoint_url = models.TextField()
    username = models.CharField(max_length=200)
    password_enc = models.TextField()
    request_element = models.CharField(max_length=200, default="SalesOrderBundleMaintainRequest_sync")
    request_namespace = models.CharField(max_length=300, default="http://sap.com/xi/SAPGlobal20/Global")
    soap_action = models.TextField(blank=True, default="")
    # SAP's Query Sales Orders service (api/sap/lookup.py): its link (blank = next to the manage
    # link) and what its WSDL says the query looks like
    query_endpoint_url = models.TextField(blank=True, default="")
    query_details = models.JSONField(blank=True, default=dict)
    connected_by_user_id = models.CharField(max_length=64, null=True, blank=True)
    connected_at = models.DateTimeField(default=timezone.now)
    last_used_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "sap_connections"


class ClientEmailSettings(models.Model):
    """Per-client 'To' list (and optional extra CC) used when sending to the client."""

    id = models.AutoField(primary_key=True)
    client = models.OneToOneField(Client, on_delete=models.CASCADE, db_column="client_id", related_name="+")
    to_emails = models.JSONField(default=list)
    cc_emails = models.JSONField(default=list)
    reminders_enabled = models.BooleanField(default=True)  # migration 0002
    # statements of account / ageing (vendor services); empty = use to_emails (migration 0015)
    statement_to_emails = models.JSONField(default=list, blank=True)
    statement_cc_emails = models.JSONField(default=list, blank=True)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "client_email_settings"


DOCUMENT_TYPES = ["INVOICE", "PROFORMA", "LOCATION_INVOICE", "WCC", "REMINDER", "STATEMENT", "PAYMENT_ADVICE"]


class EmailTemplate(models.Model):
    """
    Subject + body with {{placeholders}}. Most specific wins: the location's
    template (WCC / location invoice), then the client's, then the default
    (client=NULL).
    """

    id = models.AutoField(primary_key=True)
    client = models.ForeignKey(
        Client, on_delete=models.CASCADE, db_column="client_id", null=True, blank=True, related_name="+"
    )
    document_type = models.CharField(max_length=20)
    # set for a template of one location (WCC / location invoice); client is then that location's client
    location_id = models.IntegerField(null=True, blank=True, db_index=True)
    subject = models.TextField()
    body = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "email_templates"
        constraints = [
            models.UniqueConstraint(
                fields=["client", "document_type"],
                condition=models.Q(client__isnull=False, location_id__isnull=True),
                name="email_templates_client_type_unique",
            ),
            models.UniqueConstraint(
                fields=["location_id", "document_type"],
                condition=models.Q(location_id__isnull=False),
                name="email_templates_location_type_unique",
            ),
            models.UniqueConstraint(
                fields=["document_type"],
                condition=models.Q(client__isnull=True),
                name="email_templates_default_type_unique",
            ),
        ]


class EmailLog(models.Model):
    id = models.AutoField(primary_key=True)
    document_type = models.CharField(max_length=20)
    document_ids = models.JSONField(default=list)
    client = models.ForeignKey(
        Client, on_delete=models.SET_NULL, db_column="client_id", null=True, blank=True, related_name="+"
    )
    sent_by_user_id = models.CharField(max_length=64, null=True, blank=True)
    to_emails = models.JSONField(default=list)
    cc_emails = models.JSONField(default=list)
    subject = models.TextField()
    body = models.TextField()
    attachments = models.JSONField(default=list)
    status = models.CharField(max_length=10)  # SENT | FAILED
    provider = models.CharField(max_length=20, blank=True, default="")  # which provider delivered it
    error = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = "email_logs"


# SAP ByDesign sales-order uploads


class SapSettings(models.Model):
    """Single row, id=1. Defaults for every sales order upload file."""

    id = models.AutoField(primary_key=True)
    ship_from = models.CharField(max_length=20, default="UN1000")
    item_type = models.CharField(max_length=60, default="Service - fixed price without actuals")  # migration 0012
    location_sales_unit = models.CharField(max_length=20, default="U2000")  # catering
    rig_rate_sales_unit = models.CharField(max_length=20, default="U1110")  # drilling; migration 0010
    catering_product_usd = models.CharField(max_length=20, default="6003", blank=True)
    catering_product_ngn = models.CharField(max_length=20, default="6005", blank=True)
    rig_rate_product_usd = models.CharField(max_length=20, default="6001", blank=True)
    rig_rate_product_ngn = models.CharField(max_length=20, default="", blank=True)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "sap_settings"


SAP_CATEGORIES = {
    "RIG_RATE": "Rig rate",
    "CATERING": "Catering",
    "REIMBURSABLE": "Reimbursable",
    "MARKUP": "Markup",
    "SERVICE": "Service (direct)",
}


class SapSalesUnit(models.Model):
    """SAP 'Sales Unit' (the project type): U1110 Drilling, U1120 Well Services Operations, U2000 Catering."""

    id = models.AutoField(primary_key=True)
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=100)
    active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "sap_sales_units"


class SapProduct(models.Model):
    """
    An SAP product ID, the sales unit it belongs to, and its categories
    (Rig rate, Catering, Reimbursable, Markup, Service). A sales order takes
    its sales unit from its products, so there is nothing else to type.
    """

    id = models.AutoField(primary_key=True)
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=150)
    sales_unit = models.ForeignKey(SapSalesUnit, on_delete=models.PROTECT, related_name="products")
    categories = models.JSONField(default=list)
    active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "sap_products"


class SapClientConfig(models.Model):
    """
    How a client's invoices go into SAP ByD.
    General invoices: sales unit + main product, plus the markup product when
    there is a service charge; the no-markup product when there isn't.
    Location invoices use the location settings (global unless overridden here).
    """

    id = models.AutoField(primary_key=True)
    client = models.OneToOneField(Client, on_delete=models.CASCADE, db_column="client_id", related_name="+")
    account_id = models.CharField(max_length=20)
    sales_unit = models.CharField(max_length=20, blank=True, default="")
    main_product = models.CharField(max_length=20, blank=True, default="")
    markup_product = models.CharField(max_length=20, blank=True, default="")
    no_markup_product = models.CharField(max_length=20, blank=True, default="")
    location_sales_unit = models.CharField(max_length=20, blank=True, default="")  # catering
    rig_rate_sales_unit = models.CharField(max_length=20, blank=True, default="")  # migration 0010
    catering_product_usd = models.CharField(max_length=20, blank=True, default="")
    catering_product_ngn = models.CharField(max_length=20, blank=True, default="")
    rig_rate_product_usd = models.CharField(max_length=20, blank=True, default="")
    rig_rate_product_ngn = models.CharField(max_length=20, blank=True, default="")
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "sap_client_configs"


class SapUploadBatch(models.Model):
    id = models.AutoField(primary_key=True)
    posting_date = models.DateField()
    created_by_user_id = models.CharField(max_length=64, null=True, blank=True)
    file_count = models.IntegerField(default=0)
    object_path = models.TextField(null=True, blank=True)  # zip in S3 (private-documents/)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = "sap_upload_batches"


class SapUploadItem(models.Model):
    """One sales order file in a batch. Its existence = 'uploaded, awaiting SAP number'."""

    id = models.AutoField(primary_key=True)
    batch = models.ForeignKey(SapUploadBatch, on_delete=models.CASCADE, db_column="batch_id", related_name="items")
    document_type = models.CharField(max_length=20)  # INVOICE | LOCATION_INVOICE
    document_id = models.IntegerField()
    invoice_number = models.TextField()
    filename = models.TextField()
    sender_id = models.CharField(max_length=40)  # GUID written into the file (I3)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "sap_upload_items"
        indexes = [models.Index(fields=["document_type", "document_id"], name="sap_upload_items_doc_idx")]


# Roles, audit, automations, reports (migration 0002)

ROLES = ["VIEWER", "PREPARER", "APPROVER", "ADMIN"]


class AuditLog(models.Model):
    id = models.BigAutoField(primary_key=True)
    user_id = models.CharField(max_length=64, null=True, blank=True)
    user_email = models.CharField(max_length=320, null=True, blank=True)
    method = models.CharField(max_length=10)
    path = models.TextField()
    status_code = models.IntegerField()
    object_type = models.CharField(max_length=40, null=True, blank=True)
    object_id = models.CharField(max_length=64, null=True, blank=True)
    summary = models.JSONField(null=True, blank=True)  # request body, secrets removed
    ip_address = models.CharField(max_length=100, null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = "audit_logs"
        indexes = [models.Index(fields=["object_type", "object_id"], name="audit_logs_object_idx")]


class AutomationSettings(models.Model):
    """Single row, id=1. Switches and recipients for the scheduled jobs."""

    id = models.AutoField(primary_key=True)
    reminders_enabled = models.BooleanField(default=False)
    reminder_min_days_overdue = models.IntegerField(default=1)
    weekly_report_enabled = models.BooleanField(default=False)
    weekly_report_recipients = models.JSONField(default=list)
    weekly_sap_enabled = models.BooleanField(default=False)
    sap_batch_recipients = models.JSONField(default=list)
    # migration 0047: stuck-documents thresholds {step: days}, daily digest hour, weekly statements
    stuck_days = models.JSONField(default=dict, blank=True)
    digest_hour = models.IntegerField(default=7)  # Lagos time, 0-23
    statements_enabled = models.BooleanField(default=False)
    statements_weekday = models.IntegerField(default=0)  # 0 = Monday
    statements_hour = models.IntegerField(default=9)
    statements_client_ids = models.JSONField(default=list, blank=True)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "automation_settings"


class ClientReportSettings(models.Model):
    """
    How a client appears in the Monday report: a display label (e.g. SPDC
    shown as "Renaissance") and optional split keywords (e.g. SNEPCO split into
    "SNEPCO NATT" / "SNEPCO Q7000" by matching rig/well or location names).
    """

    id = models.AutoField(primary_key=True)
    client = models.OneToOneField(Client, on_delete=models.CASCADE, db_column="client_id", related_name="+")
    label = models.CharField(max_length=100, blank=True, default="")
    split_keywords = models.JSONField(default=list)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "client_report_settings"


# --------------------------------------------------------------------------
# Service entries (SE): WCC -> SE -> invoice
# --------------------------------------------------------------------------


class ServiceEntry(models.Model):
    """
    A service entry raised from a WCC. One WCC can give several SEs; one SE can
    be billed by one or more invoices (e.g. a USD/NGN split), each invoice has at
    most one SE. Invoices are linked by their se_number text (normalised), so
    existing invoices link without changes.
    The SEs of a WCC may add up to more than the WCC: the excess can be applied
    to another WCC later (WccExcessApplication).
    """

    id = models.AutoField(primary_key=True)
    se_number = models.CharField(max_length=60, unique=True)  # stored trimmed and upper-case
    client_id = models.IntegerField(null=True, blank=True, db_index=True)
    wcc_id = models.IntegerField(null=True, blank=True, db_index=True)
    # or the pro forma invoice (PFI) it was issued against: the id of the PFI (first part if split)
    pfi_id = models.IntegerField(null=True, blank=True, db_index=True)
    po_number = models.TextField(blank=True, default="")
    amount_usd = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    amount_ngn = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    se_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "service_entries"


class WccExcessApplication(models.Model):
    """Part of one WCC's SE excess used to knock out (cover) another WCC."""

    id = models.AutoField(primary_key=True)
    from_wcc_id = models.IntegerField(db_index=True)
    to_wcc_id = models.IntegerField(db_index=True)
    currency = models.CharField(max_length=3)  # USD | NGN
    amount = models.DecimalField(max_digits=20, decimal_places=2)
    note = models.TextField(blank=True, default="")
    created_by_user_id = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "wcc_excess_applications"


# --------------------------------------------------------------------------
# Offline tracker upload (the supervisor's Excel trackers)
# --------------------------------------------------------------------------


class TrackerImport(models.Model):
    id = models.AutoField(primary_key=True)
    filename = models.CharField(max_length=255)
    uploaded_by_user_id = models.TextField(blank=True, default="")
    counts = models.JSONField(default=dict, blank=True)
    client_ids = models.JSONField(default=list, blank=True)  # who the tracker was uploaded for
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "tracker_imports"


class TrackerRow(models.Model):
    """One row of an uploaded tracker sheet, kept as-is so it can be shown next to the app."""

    id = models.AutoField(primary_key=True)
    tracker_import_id = models.IntegerField(db_index=True)
    kind = models.CharField(max_length=10, db_index=True)  # OUT_INV, SENT_INV, OUT_WCC, SENT_WCC, PAID, BH_OUT, BH_PAID
    sheet_name = models.CharField(max_length=100)
    row_number = models.IntegerField()
    customer = models.CharField(max_length=200, blank=True, default="")
    customer_key = models.CharField(max_length=200, blank=True, default="", db_index=True)
    client_key = models.CharField(max_length=100, blank=True, default="", db_index=True)  # "3,7": picked client ids
    month_of_service = models.CharField(max_length=60, blank=True, default="")
    service_type = models.CharField(max_length=300, blank=True, default="")
    rig = models.CharField(max_length=100, blank=True, default="")
    invoice_numbers = models.TextField(blank=True, default="")
    matched = models.TextField(blank=True, default="")  # "INVOICE:12, LOCATION_INVOICE:4"
    data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "tracker_rows"


class ClientPaymentSettings(models.Model):
    """How a client deducts from payments (defaults; each payment can change them)."""

    BASES = [("MARKUP_ELSE_NET", "Mark-up, or the amount before VAT when there is no mark-up"),
             ("NET", "Amount before VAT")]

    id = models.AutoField(primary_key=True)
    client_id = models.IntegerField(unique=True)
    deducts_vat = models.BooleanField(default=False)  # client keeps the invoice's VAT
    wht_percent = models.DecimalField(max_digits=6, decimal_places=3, default=Decimal("5"))
    ncd_applies = models.BooleanField(default=False)
    ncd_percent = models.DecimalField(max_digits=6, decimal_places=3, default=Decimal("1"))
    deduction_base = models.CharField(max_length=20, choices=BASES, default="MARKUP_ELSE_NET")  # for NCD
    # what WHT is taken on: the mark-up, the reimbursable part, or both (the amount before VAT)
    wht_on = models.CharField(max_length=10, default="MARKUP")
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "client_payment_settings"


class Receipt(models.Model):
    """
    Money received from a client (one bank credit). It is either knocked off
    against invoices at once, or kept AWAITING_ADVICE until the client's
    payment advice says what it paid for.
    """

    STATUSES = ["AWAITING_ADVICE", "ALLOCATED"]

    id = models.AutoField(primary_key=True)
    # our own payment ID, e.g. PMT-2026-0001 (prefix in Settings -> Company); migration 0039
    internal_id = models.CharField(max_length=40, blank=True, default="", db_index=True)
    client_id = models.IntegerField(db_index=True)
    currency = models.CharField(max_length=3)
    amount = models.DecimalField(max_digits=20, decimal_places=2)
    received_date = models.DateField()
    bank_reference = models.TextField(blank=True, default="")
    payment_advice_number = models.TextField(blank=True, default="")
    status = models.CharField(max_length=20, default="AWAITING_ADVICE", db_index=True)
    items = models.JSONField(default=list, blank=True)  # [{"type": "INVOICE", "id": 1}] picked when logged
    notes = models.TextField(blank=True, default="")
    advice_requested_at = models.DateTimeField(null=True, blank=True)
    created_by_user_id = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "receipts"


class LocationExchangeRate(models.Model):
    """Every exchange rate a location has had (naira per 1 US dollar)."""

    id = models.AutoField(primary_key=True)
    location_id = models.IntegerField(db_index=True)
    rate = models.DecimalField(max_digits=20, decimal_places=4)
    effective_date = models.DateField()
    note = models.TextField(blank=True, default="")
    created_by_user_id = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "location_exchange_rates"


class ArchivedPayment(models.Model):
    """
    Payments and "paid" marks that did not come from a knock-off on Receive Payment, moved out of
    use by migration 0043: only knocked-off payments count, older ones are logged again by hand.
    kind PAYMENT: a payment line (row = its columns); kind PAID_FLAG: the document was marked paid.
    Kept so nothing is lost and anything can be looked up later.
    """

    id = models.AutoField(primary_key=True)
    kind = models.CharField(max_length=10)  # PAYMENT | PAID_FLAG
    document_type = models.CharField(max_length=20)  # INVOICE | LOCATION_INVOICE | DEBIT_NOTE
    document_id = models.IntegerField(db_index=True)
    document_number = models.TextField(blank=True, default="")
    row = models.JSONField(default=dict)
    archived_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "archived_payments"


class SeExcessItem(models.Model):
    """
    Where an SE's excess came from, line by line: e.g. the WCC allowed 6 days of rig rate and the
    SE billed 8, so 2 days x the daily rate. Logged from the suggested comparison (api/lib/excess_lines.py)
    or typed by hand. Removing keeps the row (removed_at) for history.
    """

    id = models.AutoField(primary_key=True)
    se_id = models.IntegerField(db_index=True)
    doc_kind = models.CharField(max_length=3)  # WCC | PFI: the document the SE was issued against
    doc_id = models.IntegerField()
    wcc_line_id = models.IntegerField(null=True, blank=True)  # the WCC line it relates to, if any
    component = models.TextField()  # e.g. "Operating rate" or "Catering - breakfast"
    reason = models.CharField(max_length=12, default="QTY")  # QTY | RATE | NOT_ON_DOC | OTHER
    currency = models.CharField(max_length=3)
    unit = models.CharField(max_length=40, blank=True, default="")  # days, hours, meals...
    allowed_qty = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)
    billed_qty = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)
    excess_qty = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)
    unit_rate = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    amount = models.DecimalField(max_digits=20, decimal_places=2)
    note = models.TextField(blank=True, default="")
    created_by_user_id = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)
    removed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "se_excess_items"
        indexes = [models.Index(fields=["doc_kind", "doc_id"], name="se_excess_doc_idx")]


class SeCoverage(models.Model):
    """
    Part (or all) of an SE used to cover a WCC. DIRECT = the SE's own WCC;
    EXCESS = what the SE had left after its own WCC was covered, used on another
    WCC (that WCC is then paid on arrival: no invoice). The SE amount and the
    WCC amount differ only when one currency covers the other (fx_rate =
    naira per dollar used). Reversing keeps the row (reversed_at) for history.
    """

    id = models.AutoField(primary_key=True)
    se_id = models.IntegerField(db_index=True)
    # the receiving document: a WCC (wcc_id) or a pro forma invoice (pfi_id); target_kind says which
    target_kind = models.CharField(max_length=3, default="WCC")  # WCC | PFI
    wcc_id = models.IntegerField(null=True, blank=True, db_index=True)
    pfi_id = models.IntegerField(null=True, blank=True, db_index=True)
    kind = models.CharField(max_length=10)  # EXCESS (DIRECT rows are history from the manual version)
    se_currency = models.CharField(max_length=3)
    se_amount = models.DecimalField(max_digits=20, decimal_places=2)
    wcc_currency = models.CharField(max_length=3)
    wcc_amount = models.DecimalField(max_digits=20, decimal_places=2)
    fx_rate = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    note = models.TextField(blank=True, default="")
    created_by_user_id = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    reversed_at = models.DateTimeField(null=True, blank=True)
    reversed_by_user_id = models.TextField(blank=True, default="")
    reverse_reason = models.TextField(blank=True, default="")

    class Meta:
        db_table = "se_coverages"


class SeChange(models.Model):
    """History of an SE: created, linked, amount changed, invoiced... (never overwritten)."""

    id = models.AutoField(primary_key=True)
    se_id = models.IntegerField(db_index=True)
    action = models.CharField(max_length=30)
    detail = models.TextField(blank=True, default="")
    user_id = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "se_changes"


class PaymentAdvice(models.Model):
    """
    A payment advice, with our own number internal_id (PA-2026-0001). Every payment has one:
    - LOGGED: a client's advice logged by hand, possibly before the client's own number
      (client_advice_number) is known; linked to the bank receipt once knocked off (receipt_id);
    - RECEIPT: made when a bank receipt is knocked off with no logged advice to link to;
    - DOCUMENT: made when a payment is recorded straight on an invoice or debit note
      (payment_type + payment_line_id name that payment line).
    Items say which documents it pays and how much.
    """

    id = models.AutoField(primary_key=True)
    internal_id = models.CharField(max_length=20, unique=True)
    client_id = models.IntegerField(db_index=True)
    client_advice_number = models.TextField(blank=True, default="", db_index=True)
    advice_date = models.DateField(null=True, blank=True)
    currency = models.CharField(max_length=3)
    amount = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    receipt_id = models.IntegerField(null=True, blank=True, db_index=True)
    source = models.CharField(max_length=10, default="LOGGED", db_index=True)  # LOGGED | RECEIPT | DOCUMENT
    payment_type = models.CharField(max_length=20, blank=True, default="")  # DOCUMENT: INVOICE | LOCATION_INVOICE | DEBIT_NOTE
    payment_line_id = models.IntegerField(null=True, blank=True)  # DOCUMENT: id of the payment line
    notes = models.TextField(blank=True, default="")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    created_by_user_id = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "payment_advices"
        indexes = [models.Index(fields=["payment_type", "payment_line_id"], name="pa_payment_line_idx")]


class PaymentAdviceItem(models.Model):
    """One document an advice pays: INVOICE | LOCATION_INVOICE | DEBIT_NOTE."""

    id = models.AutoField(primary_key=True)
    advice_id = models.IntegerField(db_index=True)
    document_type = models.CharField(max_length=20)
    document_id = models.IntegerField()
    gross = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    vat = models.DecimalField(max_digits=20, decimal_places=2, default=0)  # VAT withheld by the client
    wht = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    ncd = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    net = models.DecimalField(max_digits=20, decimal_places=2, default=0)

    class Meta:
        db_table = "payment_advice_items"
        indexes = [models.Index(fields=["document_type", "document_id"], name="pa_item_doc_idx")]


class Job(models.Model):
    """A long request run in the background (api/lib/jobs.py)."""

    id = models.UUIDField(primary_key=True)
    user_id = models.CharField(max_length=64)
    method = models.CharField(max_length=10)
    path = models.CharField(max_length=300)
    status = models.CharField(max_length=10)  # RUNNING / DONE / FAILED
    http_status = models.IntegerField(null=True, blank=True)
    result = models.JSONField(null=True, blank=True)
    result_path = models.CharField(max_length=400, null=True, blank=True)  # a file answer, in private storage
    result_filename = models.CharField(max_length=200, null=True, blank=True)
    error = models.TextField(null=True, blank=True)
    idempotency_key = models.CharField(max_length=100, null=True, blank=True)
    created_at = models.DateTimeField()
    updated_at = models.DateTimeField()

    class Meta:
        db_table = "jobs"
        constraints = [models.UniqueConstraint(fields=["user_id", "idempotency_key"], name="jobs_user_key_unique")]



class PushSubscription(models.Model):
    """One browser or installed app that asked for notifications (Web Push)."""

    id = models.AutoField(primary_key=True)
    user_id = models.CharField(max_length=64, db_index=True)
    endpoint = models.TextField(unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    device = models.CharField(max_length=200, default="", blank=True)  # e.g. "Chrome on Android"
    muted = models.JSONField(default=list, blank=True)  # event names this person turned off (api/lib/push.py EVENTS)
    created_at = models.DateTimeField(default=timezone.now)
    last_sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "push_subscriptions"


class PushKeys(models.Model):
    """VAPID keys made once on first use. The private key is encrypted (api/lib/crypto.py).
    VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY in the environment win over this row."""

    id = models.AutoField(primary_key=True)
    public_key = models.TextField()
    private_key_encrypted = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "push_keys"


class UserDigest(models.Model):
    """A person's choice for the daily digest (off until they turn it on)."""

    id = models.AutoField(primary_key=True)
    user_id = models.CharField(max_length=64, unique=True)
    by_push = models.BooleanField(default=False)
    by_email = models.BooleanField(default=False)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "user_digests"


class ScheduledRun(models.Model):
    """One row per scheduled job per time slot, so a job runs once even with several servers."""

    id = models.AutoField(primary_key=True)
    job = models.CharField(max_length=40)
    slot = models.CharField(max_length=40)  # e.g. 2026-12-30 (daily) or 2026-W01 (weekly)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    result = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "scheduled_runs"
        constraints = [models.UniqueConstraint(fields=["job", "slot"], name="scheduled_run_once")]


class InvoiceLineLink(models.Model):
    """A person's choice of which WCC / PFI line an invoice line bills, used before the automatic
    match (descriptions on an SE or invoice can be edited, so the app can't always tell)."""

    id = models.AutoField(primary_key=True)
    doc_kind = models.CharField(max_length=4)  # WCC | PFI
    doc_id = models.IntegerField(db_index=True)
    line_ref = models.CharField(max_length=60)  # INVOICE:<id>:<index> | RATE:<id> | CATERING:<id>
    doc_line_key = models.CharField(max_length=40, blank=True, default="")  # W<line id>:<cur> | P<i>:<cur>; "" = not on the doc
    set_by_user_id = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "invoice_line_links"
        constraints = [models.UniqueConstraint(fields=["doc_kind", "doc_id", "line_ref"], name="one_link_per_invoice_line")]


class LineCover(models.Model):
    """
    A person's choice: the excess billed on one WCC / PFI line covers another line of the same
    document that was not (fully) invoiced. Never made automatically: a line nobody covers stays
    "not invoiced". Same currency only. The amount is capped by what is free on both lines.
    """

    id = models.AutoField(primary_key=True)
    doc_kind = models.CharField(max_length=4)  # WCC | PFI
    doc_id = models.IntegerField(db_index=True)
    from_key = models.CharField(max_length=40)  # doc line key with the excess, e.g. W12:USD
    to_key = models.CharField(max_length=40)  # doc line key it covers
    currency = models.CharField(max_length=3)
    amount = models.DecimalField(max_digits=20, decimal_places=2)
    note = models.TextField(blank=True, default="")
    created_by_user_id = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    removed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "line_covers"
