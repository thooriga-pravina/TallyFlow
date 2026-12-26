"""Pydantic schemas for request and response validation in TallyFlow."""

from __future__ import annotations

import secrets
from datetime import datetime
from typing import List, Optional, Any, Dict
from pydantic import BaseModel, Field, EmailStr, field_validator, model_validator
from backend.app.services.gstin import clean as gstin_clean


# ==============================================================================
# Health & Status
# ==============================================================================
class HealthResponse(BaseModel):
    status: str
    tally_online: bool
    tally_host: str
    tally_port: int
    environment: str
    version: str = ""


# ==============================================================================
# Authentication & User
# ==============================================================================
class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, description="Username / Login ID")
    password: str = Field(..., min_length=1, description="Password")


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: str
    permissions: List[str]
    assigned_companies: List[str]
    full_name: str
    username: str
    must_change_password: bool


class UserMeResponse(BaseModel):
    id: int
    username: str
    role: str
    full_name: str
    email: Optional[str] = None
    assigned_companies: List[str]
    permissions: List[str]
    is_active: bool
    must_change_password: bool


class ChangePasswordRequest(BaseModel):
    old_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=8, description="Minimum 8 characters")


# ==============================================================================
# User Administration
# ==============================================================================
class UserCreateRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=8)
    role: str = Field(default="customer", pattern="^(admin|customer)$")
    full_name: str = Field(..., min_length=2)
    email: Optional[EmailStr] = None
    company_scope_mode: str = Field(default="all", pattern="^(all|specific)$")
    assigned_companies: List[str] = Field(default_factory=list)
    feature_access_mode: str = Field(default="all", pattern="^(all|specific)$")
    permissions: List[str] = Field(default_factory=list)


class UserUpdateRequest(BaseModel):
    full_name: Optional[str] = None
    email: Optional[str] = None
    role: Optional[str] = Field(None, pattern="^(admin|customer)$")
    company_scope_mode: Optional[str] = Field(None, pattern="^(all|specific)$")
    assigned_companies: Optional[List[str]] = None
    feature_access_mode: Optional[str] = Field(None, pattern="^(all|specific)$")
    permissions: Optional[List[str]] = None
    is_active: Optional[bool] = None


class UserResponse(BaseModel):
    id: int
    username: str
    role: str
    full_name: str
    email: Optional[str]
    assigned_companies: List[str]
    permissions: List[str]
    is_active: bool
    created_at: Optional[str]
    created_by: Optional[str]


# ==============================================================================
# Masters & Companies
# ==============================================================================
class CompanyResponse(BaseModel):
    companies: List[str]
    as_of: Optional[str] = None  # set when Tally is offline: last list seen at this time


class CompanyCreateRequest(BaseModel):
    company_name: str = Field(..., min_length=2)
    state: Optional[str] = "Tamil Nadu"
    pincode: Optional[str] = None
    address: Optional[str] = None


class DebitLedgerItem(BaseModel):
    name: str
    group: str
    balance: Optional[float] = 0.0


class MastersResponse(BaseModel):
    company: str
    vendors: List[str]
    customers: List[str] = []
    bank_ledgers: List[str] = []  # bank ledgers that really exist in Tally
    bank_balances: Dict[str, float] = {}  # money in each bank as per Tally (negative = overdrawn)
    cash_balances: Dict[str, float] = {}  # cash in hand as per Tally
    billwise_off: List[str] = []  # suppliers / customers with bill-wise off in Tally
    all_ledgers: List[str] = []  # every ledger (for an entry with no invoice / bill)
    ledger_groups: Dict[str, str] = {}  # the Tally group each ledger is under
    entry_groups: List[str] = []  # groups an entry with no invoice / bill may go under (includes the company's own)
    items: List[str]
    banks: List[str]
    cash_ledgers: List[str]
    groups: List[str] = Field(default_factory=list)
    fixed_assets: List[str] = Field(default_factory=list)
    direct_expenses: List[str] = Field(default_factory=list)
    indirect_expenses: List[str] = Field(default_factory=list)
    duties_and_taxes: List[str] = Field(default_factory=list)
    debit_ledgers: List[DebitLedgerItem] = Field(default_factory=list)
    as_of: Optional[str] = None  # set when Tally is offline: last copy seen at this time
    gstin: Dict[str, str] = {}  # GST number of each ledger that has one


class BankCreateRequest(BaseModel):
    company: str
    bank_name: str = Field(..., min_length=2)


class LedgerCreateRequest(BaseModel):
    company: str
    ledger_name: str = Field(..., min_length=2, max_length=100)
    parent_group: str = Field(..., min_length=2, max_length=100)


class GstinRequest(BaseModel):
    company: str
    party: str = Field(..., min_length=1, description="Vendor or customer ledger")
    gstin: str = Field("", description="Empty removes the number")

    @field_validator("gstin")
    @classmethod
    def _gstin(cls, v):
        return gstin_clean(v)


class GroupCreateRequest(BaseModel):
    company: str
    group_name: str = Field(..., min_length=2, max_length=100)
    parent_group: Optional[str] = Field(default="Primary", max_length=100)


# ==============================================================================
# Bills
# ==============================================================================
class BillItem(BaseModel):
    company: str
    vendor: str
    ref: str
    date: str
    amount: float
    original_amount: Optional[float] = None
    item: Optional[str] = "Goods/Services"
    group: Optional[str] = "Fixed Assets"
    partially_paid: bool = False
    created_at: Optional[str] = None
    time: Optional[str] = None
    pending: bool = False  # saved while Tally was offline, not in Tally yet
    voucher_no: Optional[str] = None  # Tally Vch No. of the bill
    due_date: Optional[str] = None  # YYYY-MM-DD: Tally's own due date, else bill date + credit days
    overdue_days: Optional[int] = None  # days past the due date (None when not late)
    days_to_due: Optional[int] = None
    is_opening: bool = False  # opening-balance bill (entered in the ledger in Tally)
    billwise_off: bool = False  # the supplier keeps no bill-wise details in Tally
    gross_amount: Optional[float] = None  # bills with TDS: the invoice total (`amount` is what is payable after TDS)
    tds_amount: Optional[float] = None
    tds_section: Optional[str] = None
    tds_outcome: Optional[str] = None
    gst_amount: Optional[float] = None
    lines: Optional[List[Dict[str, Any]]] = None   # a bill of several lines (from TallyFlow's record of it)


class PagedBillsResponse(BaseModel):
    items: List[BillItem]
    total: int
    page: int
    pages: int
    page_size: int
    total_amount: float
    as_of: Optional[str] = None  # set when Tally is offline: last list seen at this time


class TdsChoice(BaseModel):
    """What the user chose on the bill form. The server works out the amounts itself."""
    mode: str = Field("DEDUCT", pattern="^(DEDUCT|EXEMPT|NOT_APPLICABLE)$", description="Deduct under a section, exempt, or not applicable")
    section_id: Optional[int] = Field(None, description="DEDUCT: the TDS section. EXEMPT: the exemption row.")
    reference: str = Field("", max_length=500, description="NOT_APPLICABLE: why TDS does not apply")
    typed_rate: Optional[float] = Field(None, ge=0, le=100, description="'Rates in force' sections: the rate that applies")
    rate_override: Optional[float] = Field(None, ge=0, le=100)
    override_reason: str = Field("", max_length=500)
    gross_up: bool = Field(False, description="The payer bears the tax (393(10))")
    gst_kind: Optional[str] = Field(None, pattern="^(intra|inter)$", description="How the GST on the bill is split: intra = CGST + SGST, inter = IGST")


class BillLine(BaseModel):
    """One line of a bill with several items / GST rates (e.g. goods at 5%, goods at 18%, freight)."""
    item: str = Field(..., min_length=2, max_length=200, description="Item / expense ledger in Tally")
    group: str = Field(default="Fixed Assets", min_length=1, description="Tally group of the ledger")
    amount: float = Field(..., gt=0, description="Amount BEFORE GST")
    gst_rate: float = Field(default=0, ge=0, le=100, description="GST % of this line")
    gst_amount: Optional[float] = Field(default=None, ge=0, description="GST of this line as printed on the bill; omit to work it out from the rate")

    @field_validator("item", "group", mode="before")
    @classmethod
    def _strip(cls, v):
        return (v or "").strip() if isinstance(v, str) or v is None else v

    def gst(self) -> float:
        return round(float(self.gst_amount), 2) if self.gst_amount is not None else round(self.amount * self.gst_rate / 100, 2)


def bill_from_lines(data: Any) -> Any:
    """A bill sent with `lines`: its total, GST, item and group come from the lines (the rest of the bill code is unchanged)."""
    if not isinstance(data, dict) or not data.get("lines"):
        return data
    lines = [BillLine.model_validate(x) for x in data["lines"]]
    if len(lines) > 50:
        raise ValueError("A bill can have at most 50 lines.")
    gst = round(sum(x.gst() for x in lines), 2)
    out = {**data, "lines": [x.model_dump() for x in lines], "item": lines[0].item, "group": lines[0].group,
           "amount": round(sum(x.amount for x in lines) + gst, 2), "gst_amount": gst}
    if gst > 0 and out.get("gst_kind") not in ("intra", "inter"):
        out["gst_kind"] = "intra"
    return out


BILL_DATE_FORMATS = ("%Y-%m-%d", "%Y%m%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%b-%Y", "%d-%b-%y", "%d %b %Y")


def real_date(v: str) -> str:
    """A bill date that is not a real day is refused here: Tally must never get a guessed date."""
    for fmt in BILL_DATE_FORMATS:
        try:
            datetime.strptime(str(v).strip(), fmt)
            return str(v).strip()
        except ValueError:
            continue
    raise ValueError(f"'{v}' is not a valid date. Use YYYY-MM-DD, for example 2026-04-15.")


class BillCreateRequest(BaseModel):
    company: str
    vendor: str = Field(..., min_length=1, description="Supplier name is required")
    ref: str = Field(..., min_length=1, description="Invoice / Bill reference is required (or no_number)")
    no_number: bool = Field(default=False, description="The supplier gave no bill number: TallyFlow makes a reference (NB-...). Not allowed with GST")
    date: str = Field(..., description="Date (YYYY-MM-DD or DD-MMM-YYYY)")
    amount: float = Field(..., gt=0, description="Amount must be greater than zero")
    item: str = Field(default="Goods/Services", description="Item / Service description (optional)")
    group: Optional[str] = Field(default="Fixed Assets", description="Tally Group for the product/expense (Fixed Assets, Indirect Expenses, Direct Expenses, Duties & Taxes, Purchase Accounts)")
    allow_duplicate: bool = Field(default=False, description="Post even if this supplier already has a bill with this number in Tally")
    attachment_ids: List[str] = Field(default_factory=list, description="Uploaded bill images / PDFs (POST /api/attachments first)")
    credit_days: Optional[int] = Field(default=None, ge=0, le=365, description="Credit period in days (due date = bill date + days). Omit: the supplier's / company's default (Settings > Credit days)")
    gst_amount: float = Field(default=0, ge=0, description="GST shown separately on the invoice and included in `amount`; TDS is computed without it")
    gst_kind: Optional[str] = Field(default=None, pattern="^(intra|inter)$", description="intra = CGST + SGST, inter = IGST. Omit to post the GST inside the item amount as before")
    tds: Optional[TdsChoice] = Field(default=None, description="Required when TDS is switched on for the company")
    lines: Optional[List[BillLine]] = Field(default=None, description="Several items / GST rates; amount, gst_amount, item and group then come from them")
    vendor_group: Optional[str] = Field(default=None, description="Group for a NEW supplier (inside Sundry Creditors); an existing supplier keeps its group")
    party_gstin: str = Field(default="", description="GST number of a NEW supplier, saved on the ledger after posting")

    @field_validator("party_gstin")
    @classmethod
    def _gstin(cls, v):
        return gstin_clean(v)

    @model_validator(mode="before")
    @classmethod
    def _from_lines(cls, d):
        d = bill_from_lines(d)
        if isinstance(d, dict) and d.get("no_number") and not str(d.get("ref") or "").strip():
            day = "".join(ch for ch in str(d.get("date") or "") if ch.isalnum())[:9]
            d = {**d, "ref": f"NB-{day}-{secrets.token_hex(2).upper()}"}
        return d

    @model_validator(mode="after")
    def _no_number_has_no_gst(self):
        if self.no_number and self.gst_amount > 0:
            raise ValueError("A bill with GST needs the supplier's bill number (it is needed to claim the GST). Type the number, or remove the GST.")
        return self

    @field_validator("date")
    @classmethod
    def _real_date(cls, v):
        return real_date(v)

    @field_validator("item", mode="before")
    @classmethod
    def _item_optional(cls, v):
        v = (v or "").strip() if isinstance(v, str) or v is None else v
        if not v:
            return "Goods/Services"
        if len(v) < 2:
            raise ValueError("Item / Service description must be at least 2 characters (or leave it out)")
        return v


class BillEditRequest(BaseModel):
    company: str
    vendor: str = Field(..., min_length=1)
    date: str = Field(..., min_length=1)
    amount: float = Field(..., gt=0)
    item: str = Field(default="Goods/Services")
    group: Optional[str] = Field(default="Fixed Assets", description="Tally Group for the product/expense")
    credit_days: Optional[int] = Field(default=None, ge=0, le=365, description="Credit period in days; omit for the default")
    gst_amount: Optional[float] = Field(default=None, ge=0, description="GST included in `amount`; omit to keep the bill's earlier GST")
    gst_kind: Optional[str] = Field(default=None, pattern="^(intra|inter)$", description="Omit to keep the bill's earlier GST type")
    tds: Optional[TdsChoice] = Field(default=None, description="Omit to keep the bill's earlier TDS choice and re-calculate it on the new amount")
    lines: Optional[List[BillLine]] = Field(default=None, description="Change the lines of the bill (see BillCreateRequest)")
    original_vendor: Optional[str] = Field(default=None, description="The bill's supplier before this edit (bill numbers are per supplier)")

    @model_validator(mode="before")
    @classmethod
    def _from_lines(cls, d):
        return bill_from_lines(d)

    @field_validator("date")
    @classmethod
    def _real_date(cls, v):
        return real_date(v)

    @field_validator("item", mode="before")
    @classmethod
    def _item_optional(cls, v):
        v = (v or "").strip() if isinstance(v, str) or v is None else v
        if not v:
            return "Goods/Services"
        if len(v) < 2:
            raise ValueError("Item / Service description must be at least 2 characters (or leave it out)")
        return v


class BillDeleteRequest(BaseModel):
    company: str
    reason: str = Field(default="Purged via API", min_length=3)
    vendor: Optional[str] = Field(default=None, description="The bill's supplier (bill numbers are per supplier); strongly recommended")


# ==============================================================================
# Payments
# ==============================================================================
class PaymentEditRequest(BaseModel):
    company: str
    vendor: str = Field(..., min_length=1)
    master_id: str = Field(..., min_length=1, description="Tally's id of the payment being changed")
    payment_mode: str = Field(..., pattern=r"^(Cash|UPI|Bank Cheque|Net Banking \(NEFT\))$")
    payment_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    amount: float = Field(..., gt=0)
    bank_account: Optional[str] = None
    instrument_ref: Optional[str] = None
    instrument_date: Optional[str] = None
    reason: str = Field("", max_length=300)
    confirm_over_limit: bool = False


class PaymentDeleteRequest(BaseModel):
    company: str
    vendor: str = Field(..., min_length=1)
    master_id: str = Field(..., min_length=1)
    reason: str = Field("", max_length=300)


class BillPart(BaseModel):
    ref: str = Field(..., min_length=1)
    amount: float = Field(..., gt=0)


class PaymentRequest(BaseModel):
    company: str
    ref: str = Field(default="On Account", description="Bill reference to settle or 'On Account'")
    vendor: str = Field(..., min_length=1)
    payment_mode: str = Field(..., pattern="^(Cash|UPI|Bank Cheque|Net Banking \\(NEFT\\))$")
    payment_date: str
    amount: float = Field(..., gt=0)
    bank_account: Optional[str] = None
    instrument_ref: Optional[str] = Field(None, description="UTR / Cheque number")
    instrument_date: Optional[str] = Field(None, description="Cheque / Instrument Issue Date (YYYY-MM-DD)")
    debit_group: Optional[str] = Field(default="Sundry Creditors", description="Debit ledger group (Fixed Assets, Direct Expenses, Indirect Expenses, Duties & Taxes, Sundry Creditors)")
    attachment_ids: List[str] = Field(default_factory=list, description="Uploaded payment proofs (UTR screenshot, cheque, bank advice)")
    confirm_over_limit: bool = Field(default=False, description="User confirmed the notice: cash to this supplier today goes above the day limit (s.40A(3))")
    bills: List[BillPart] = Field(default_factory=list, max_length=50,
                                  description="Several bills of one supplier paid by one voucher; `amount` is their total")

    @model_validator(mode="after")
    def _name_the_bills(self) -> "PaymentRequest":
        if self.bills:
            self.ref = ", ".join(b.ref.strip() for b in self.bills)
        return self


class SmartSplitInfo(BaseModel):
    bill_amount_cleared: float
    advance_amount: float
    advance_ref: Optional[str] = None


class PaymentResponse(BaseModel):
    success: bool
    message: str
    voucher_no: Optional[str] = None
    smart_split: SmartSplitInfo
    queued: bool = False  # saved while Tally was offline; posted later
    pending_id: Optional[str] = None
    vch_type: Optional[str] = None  # as in Tally (voucher_no is Tally's Vch No.)
    folder: Optional[str] = None    # <data dir>/vouchers/... folder of this payment
    tally_id: Optional[str] = None  # TF-xxxxxxxx in the Tally narration


# ==============================================================================
# Vendor Statement & Invoice Journey
# ==============================================================================
class PaymentDisbursementDetail(BaseModel):
    voucher_no: str
    date: str
    amount: float
    instrument: str
    bank_account: Optional[str] = None
    reference: Optional[str] = None
    narration: Optional[str] = None
    voucher_type: str = "Payment"  # Payment / Receipt, or Debit Note / Credit Note (a return, not money)
    is_note: bool = False
    master_id: str = ""  # Tally's unique id of the voucher (used to change / delete exactly this voucher)
    can_delete: bool = False      # a payment TallyFlow may delete (by master_id)
    can_edit: bool = False        # a plain payment against one bill: date, amount, mode, bank, UTR can be changed
    edit: Optional[Dict[str, Any]] = None   # what the edit form starts with (mode, account, instrument_ref, instrument_date, against)


class BillJourneyItem(BaseModel):
    bill_id: str
    voucher_no: str
    voucher_type: str = "Journal"
    bill_date: str
    bill_ref: Optional[str] = None
    item_description: str
    bill_amount: float
    paid_amount: float
    balance_amount: float
    status: str  # "SETTLED", "PARTIALLY_PAID", "UNPAID"
    settled_date: Optional[str] = None
    settlement_days: Optional[int] = None
    payments: List[PaymentDisbursementDetail] = Field(default_factory=list)
    is_opening: bool = False  # an opening-balance bill (entered in the ledger in Tally)
    master_id: str = ""


class VendorStatementItem(BaseModel):
    date: str
    voucher_type: str
    voucher_no: str
    reference: str
    amount: float
    instrument: str


class VendorStatementResponse(BaseModel):
    company: str
    vendor: str
    total_paid: float
    total_bills: float = 0.0
    closing_balance: float = 0.0
    total_notes: float = 0.0  # debit / credit notes (returns): settle bills, not money paid
    billwise_off: bool = False  # the ledger keeps no bill-wise details in Tally
    invoices: List[BillJourneyItem] = Field(default_factory=list)
    unlinked_payments: List[PaymentDisbursementDetail] = Field(default_factory=list)
    vouchers: List[VendorStatementItem] = Field(default_factory=list)


# ==============================================================================
# Audit Logs
# ==============================================================================
class AuditLogItem(BaseModel):
    log_id: str
    timestamp: str
    username: str
    role: str
    action: str
    company: str
    target_ref: Optional[str] = None
    diff_summary: Optional[str] = None
    status: str


class PagedAuditLogsResponse(BaseModel):
    items: List[AuditLogItem]
    total: int
    page: int
    pages: int
    page_size: int
