"""SQLAlchemy models mapped 1:1 to existing TallyFlow tables."""

from __future__ import annotations

from datetime import datetime
from sqlalchemy import Column, Integer, String, Text, DateTime, Float, UniqueConstraint, func
from backend.app.db import Base


class User(Base):
    """User account model matching the existing 'users' table."""

    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    username = Column(String, unique=True, nullable=False, index=True)
    password_hash = Column(String, nullable=False)
    role = Column(String, nullable=False)  # 'admin' or 'customer'
    full_name = Column(String, nullable=False)
    email = Column(String, nullable=True)
    assigned_companies = Column(String, default="ALL")
    permissions = Column(String, default="ALL")
    is_active = Column(Integer, default=1)
    created_at = Column(DateTime, default=datetime.utcnow, server_default=func.now())
    created_by = Column(String, default="system")


class AuditLog(Base):
    """Audit log entry matching the existing 'audit_logs' table."""

    __tablename__ = "audit_logs"

    log_id = Column(String, primary_key=True, index=True)
    timestamp = Column(DateTime, default=datetime.utcnow, server_default=func.now(), index=True)
    user_id = Column(Integer, nullable=True)
    username = Column(String, nullable=False, index=True)
    role = Column(String, nullable=False)
    action = Column(String, nullable=False, index=True)
    company = Column(String, nullable=False, index=True)
    target_ref = Column(String, nullable=True)
    old_values = Column(Text, nullable=True)
    new_values = Column(Text, nullable=True)
    diff_summary = Column(Text, nullable=True)
    ip_workstation = Column(String, default="127.0.0.1")
    status = Column(String, nullable=False, default="SUCCESS")


class PendingEntry(Base):
    """A bill or payment saved while Tally Prime was offline, waiting to be posted.

    status: waiting -> posting -> posted | failed;  cancelled when deleted.
    `tag` (e.g. TF-1A2B3C4D) is written into the Tally narration so a retry can
    see whether the entry already reached Tally (never posted twice).
    """

    __tablename__ = "pending_entries"

    id = Column(String, primary_key=True, index=True)  # also used for the tag
    kind = Column(String, nullable=False)  # 'bill' or 'payment'
    company = Column(String, nullable=False, index=True)
    payload = Column(Text, nullable=False)  # JSON of the original request
    status = Column(String, nullable=False, default="waiting", index=True)
    error = Column(Text, nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    tally_host = Column(String, nullable=False)
    tally_port = Column(Integer, nullable=False)
    created_by = Column(String, nullable=False, index=True)
    created_role = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=True)
    posted_at = Column(DateTime, nullable=True)
    posted_by = Column(String, nullable=True)
    result_message = Column(Text, nullable=True)


class AppSetting(Base):
    """Small JSON settings set by administrators (e.g. the cash limit rule)."""

    __tablename__ = "app_settings"

    key = Column(String, primary_key=True)
    value = Column(Text, nullable=False)  # JSON
    updated_at = Column(DateTime, nullable=True)
    updated_by = Column(String, nullable=True)


class Attachment(Base):
    """A bill image/PDF or payment proof stored in <data dir>/attachments.

    status: unlinked (uploaded, form not saved yet) -> active; replaced (a newer
    version exists); bill_deleted (its bill was deleted; file kept for audit).
    Files are never deleted by TallyFlow.
    """

    __tablename__ = "attachments"

    id = Column(String, primary_key=True)  # TF-ATT-XXXXXXXX
    company = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=True)  # 'bill' or 'payment'
    ref = Column(String, nullable=True, index=True)  # bill number (payments: the bill paid)
    vendor = Column(String, nullable=True)
    pending_id = Column(String, nullable=True)  # saved while Tally was offline
    original_name = Column(String, nullable=False)
    stored_path = Column(String, nullable=False)  # relative to the attachments folder
    mime = Column(String, nullable=False)
    size = Column(Integer, nullable=False)
    sha256 = Column(String, nullable=False)
    original_sha256 = Column(String, nullable=False)  # before any photo shrinking
    status = Column(String, nullable=False, default="unlinked", index=True)
    replaces = Column(String, nullable=True)
    uploaded_by = Column(String, nullable=False)
    uploaded_at = Column(DateTime, nullable=False, default=datetime.now)
    linked_at = Column(DateTime, nullable=True)


class VoucherRecord(Base):
    """A bill or payment posted (or saved) through TallyFlow and its folder
    <data dir>/vouchers/<Company>/<YYYY-MM-DD>/<VoucherType>_Vch-<No>/.

    `id` is the TF-xxxxxxxx tag written into the Tally narration, so the
    voucher can always be found again even if Tally renumbers it.
    """

    __tablename__ = "voucher_records"

    id = Column(String, primary_key=True)            # TF-XXXXXXXX
    company = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False)              # 'bill' or 'payment'
    ref = Column(String, nullable=True, index=True)     # bill number (payments: bill paid)
    vendor = Column(String, nullable=True)
    vch_type = Column(String, nullable=True)           # as in Tally: Journal, Payment, ...
    vch_no = Column(String, nullable=True)             # as in Tally (None until known)
    vch_date = Column(String, nullable=True)           # YYYYMMDD
    folder = Column(String, nullable=False)            # relative to the vouchers folder
    details = Column(Text, nullable=False)             # JSON
    status = Column(String, nullable=False, default="posted")  # pending / posted / deleted
    pending_id = Column(String, nullable=True)
    created_by = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=True)


class TdsSection(Base):
    """One row of the TDS master (Income-tax Act 2025, section 393 and the 393(4)-(11) exemptions).

    Rates and thresholds are data, never code: administrators can edit them, and every TDS decision
    saves a snapshot of the row it used, so a later change never alters history.
    """

    __tablename__ = "tds_sections"

    id = Column(Integer, primary_key=True, autoincrement=True)
    seed_key = Column(String, unique=True, nullable=True)   # stable id of a built-in row; NULL for custom rows
    schedule = Column(String, nullable=False, index=True)    # '393(1)', '393(2)', '393(3)' or 'EXEMPT'
    serial = Column(String, nullable=False)                  # e.g. 'Sl. 6(i)(b)'
    category = Column(String, nullable=False)                # short label shown in the drop-down
    nature = Column(Text, nullable=False, default="")        # nature of payment / condition
    payer_payee = Column(Text, nullable=False, default="")
    rate_type = Column(String, nullable=False, default="FIXED")  # FIXED / IN_FORCE (user types it) / CUSTOM
    rate = Column(Float, nullable=True)                      # percent; for IN_FORCE rows only a suggestion
    no_pan_rate = Column(Float, nullable=True)               # percent when the payee has no valid PAN
    threshold_type = Column(String, nullable=False, default="NIL")
    threshold_single = Column(Float, nullable=True)
    threshold_annual = Column(Float, nullable=True)
    threshold_text = Column(Text, nullable=False, default="")   # plain-language reason shown to the user
    notes = Column(Text, nullable=False, default="")
    review_note = Column(Text, nullable=False, default="")      # something the CA must confirm for this row
    tally_ledger = Column(String, nullable=False, default="")   # TDS Payable ledger (named by section, not rate)
    company_switch = Column(String, nullable=True)              # e.g. 'goods_buyer': needs a per-company 'applicable' switch
    show_common = Column(Integer, nullable=False, default=0)    # in the 'Common' group
    hidden_default = Column(Integer, nullable=False, default=0)  # hidden until shown in Settings (non-resident, bank-only...)
    is_custom = Column(Integer, nullable=False, default=0)
    active = Column(Integer, nullable=False, default=1)
    ca_verified = Column(Integer, nullable=False, default=0)
    sort_order = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=True)
    updated_by = Column(String, nullable=True)


class VendorTaxProfile(Base):
    """PAN and TDS facts for one supplier (a Tally ledger name) in one company.

    Several supplier names may carry the same PAN; the PAN is what totals are grouped by.
    """

    __tablename__ = "vendor_tax_profiles"
    __table_args__ = (UniqueConstraint("company", "supplier", name="uq_vendor_tax_company_supplier"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    company = Column(String, nullable=False, index=True)
    supplier = Column(String, nullable=False)
    pan = Column(String, nullable=True, index=True)
    deductee_type = Column(String, nullable=True)            # 'INDIVIDUAL_HUF' or 'COMPANY_FIRM_OTHER'
    default_section_id = Column(Integer, nullable=True)
    cert_no = Column(String, nullable=True)                  # lower-deduction certificate
    cert_rate = Column(Float, nullable=True)
    cert_from = Column(String, nullable=True)                # YYYY-MM-DD
    cert_to = Column(String, nullable=True)
    declaration_type = Column(String, nullable=True)         # '15G' / '15H' / NULL
    declaration_valid_to = Column(String, nullable=True)
    tds_default = Column(String, nullable=True)              # 'yes' / 'no': whether bills from this supplier deduct TDS by default (NULL: use the company's)
    updated_at = Column(DateTime, nullable=True)
    updated_by = Column(String, nullable=True)


class TdsEntry(Base):
    """One TDS decision for one supplier bill: the register the CA's Excel is built from.

    Every bill gets a row, including 'no TDS' ones (Below threshold / Exempt / Not applicable), with the reason.
    Rows are never edited: changing a bill voids its row and writes a new one (`supersedes`).
    """

    __tablename__ = "tds_entries"

    id = Column(String, primary_key=True)                     # TDS-XXXXXXXX
    company = Column(String, nullable=False, index=True)
    supplier = Column(String, nullable=False)
    group_key = Column(String, nullable=False, index=True)    # the PAN, or the supplier name (lower case) when there is none
    pan = Column(String, nullable=True, index=True)
    tax_year = Column(String, nullable=False, index=True)     # '2026-27'
    voucher_tag = Column(String, nullable=True, index=True)   # TF-XXXXXXXX: the VoucherRecord / Tally narration tag
    pending_id = Column(String, nullable=True, index=True)    # saved while Tally was offline
    vch_type = Column(String, nullable=True)
    vch_no = Column(String, nullable=True)
    invoice_no = Column(String, nullable=True, index=True)
    bill_date = Column(String, nullable=False)                # YYYY-MM-DD
    gross_amount = Column(Float, nullable=False)
    gst_amount = Column(Float, nullable=False, default=0)
    base_amount = Column(Float, nullable=False)
    mode = Column(String, nullable=False)                     # DEDUCT / EXEMPT / NOT_APPLICABLE
    section_id = Column(Integer, nullable=True, index=True)
    section_label = Column(String, nullable=True)
    outcome = Column(String, nullable=False)                  # DEDUCTED / BELOW_THRESHOLD / EXEMPT / NOT_APPLICABLE
    rate = Column(Float, nullable=False, default=0)
    rate_source = Column(String, nullable=True)
    reason = Column(Text, nullable=False)
    tds_amount = Column(Float, nullable=False, default=0)
    net_payable = Column(Float, nullable=False)
    taxable_base = Column(Float, nullable=False, default=0)
    ytd_before = Column(Float, nullable=False, default=0)
    ytd_after = Column(Float, nullable=False, default=0)
    tds_ytd_after = Column(Float, nullable=False, default=0)
    tds_ledger = Column(String, nullable=True)
    gross_up = Column(Integer, nullable=False, default=0)
    is_override = Column(Integer, nullable=False, default=0)
    override_reason = Column(Text, nullable=True)
    incomplete_check = Column(Integer, nullable=False, default=0)
    choice = Column(Text, nullable=False, default="{}")       # JSON: what the user chose (to re-calculate on an edit)
    warnings = Column(Text, nullable=False, default="[]")     # JSON list
    snapshot = Column(Text, nullable=False, default="{}")     # JSON: the rule and settings used
    status = Column(String, nullable=False, default="posted", index=True)   # pending / posted / void
    supersedes = Column(String, nullable=True)
    created_by = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    posted_at = Column(DateTime, nullable=True)
    voided_by = Column(String, nullable=True)
    voided_at = Column(DateTime, nullable=True)
    void_reason = Column(Text, nullable=True)


class TdsDeposit(Base):
    """A month of TDS the company has paid to the government (ticked on the "What to pay" report)."""

    __tablename__ = "tds_deposits"

    id = Column(Integer, primary_key=True, autoincrement=True)
    company = Column(String, nullable=False, index=True)
    month = Column(String, nullable=False)                    # YYYY-MM: the month the TDS was deducted
    paid_by = Column(String, nullable=False)
    paid_at = Column(DateTime, nullable=False, default=datetime.now)
    # v2.1.8: set when the challan payment was posted to Tally from TallyFlow (empty when only ticked as paid)
    challan_no = Column(String, nullable=True)                # CIN / BSR code + challan serial, as on the challan
    bank_account = Column(String, nullable=True)
    paid_on = Column(String, nullable=True)                   # YYYY-MM-DD, the date on the challan
    amount = Column(Float, nullable=True)
    tally_ref = Column(String, nullable=True)                 # the voucher number Tally gave the payment
    supplier = Column(String, nullable=True)                  # set when the challan covers only this supplier's TDS (empty = the whole month)


class GstPayment(Base):
    """A month of GST paid (or set off) from TallyFlow's GST page: the plan used, the challan, and the Tally vouchers."""

    __tablename__ = "gst_payments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    company = Column(String, nullable=False, index=True)
    month = Column(String, nullable=False)                    # YYYY-MM: the month the GST is for
    plan = Column(Text, nullable=False, default="{}")         # JSON: output, credit, set-off, cash, carry forward by head
    cash = Column(Float, nullable=False, default=0)
    carry = Column(Text, nullable=False, default="{}")        # JSON {IGST, CGST, SGST}: credit left for next month
    challan_no = Column(String, nullable=True)                # CPIN / CIN
    bank_account = Column(String, nullable=True)
    paid_on = Column(String, nullable=True)                   # YYYY-MM-DD
    journal_id = Column(String, nullable=True)                # Tally MasterID of the set-off journal
    payment_id = Column(String, nullable=True)                # Tally MasterID of the cash payment
    paid_by = Column(String, nullable=False)
    paid_at = Column(DateTime, nullable=False, default=datetime.now)


class ImportBatch(Base):
    """One uploaded Excel file of bills or invoices (Excel import): checked first, then posted document by document."""

    __tablename__ = "import_batches"

    id = Column(String, primary_key=True)                       # short random id
    company = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False)                       # 'bill' or 'invoice'
    file_name = Column(String, nullable=False, default="")
    status = Column(String, nullable=False, default="checked")  # checked / posting / done / undone
    created_by = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=True)


class ImportDoc(Base):
    """One bill or invoice of an import (one or more rows of the file): its data (as edited), what the check found,
    and what happened when it was posted (voucher number, or why not)."""

    __tablename__ = "import_docs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    batch_id = Column(String, nullable=False, index=True)
    seq = Column(Integer, nullable=False, default=0)            # posting order: by date, then by row in the file
    rows = Column(Text, nullable=False, default="[]")           # the Excel row numbers it came from (JSON)
    data = Column(Text, nullable=False, default="{}")           # the bill / invoice as read (and edited) (JSON)
    label = Column(String, nullable=False, default="ready")     # ready / check / new / problem
    messages = Column(Text, nullable=False, default="[]")       # [{"level": "problem" | "check" | "new" | "info", "text"}] (JSON)
    include = Column(Integer, nullable=False, default=1)        # 0 = unticked by the user: skipped
    accept_new = Column(Integer, nullable=False, default=0)     # the user allowed new names to be created in Tally
    status = Column(String, nullable=False, default="waiting")  # waiting / posted / pending / failed / skipped / undone
    result = Column(Text, nullable=False, default="{}")         # voucher_no, ref, tally_id, pending_id, tds, message (JSON)


class BankRecon(Base):
    """One bank ledger + one period being reconciled with the bank's statement(s)."""

    __tablename__ = "bank_recons"

    id = Column(String, primary_key=True)
    company = Column(String, nullable=False, index=True)
    bank_ledger = Column(String, nullable=False)
    period_from = Column(String, nullable=False)     # YYYY-MM-DD
    period_to = Column(String, nullable=False)
    status = Column(String, nullable=False, default="open")   # open / finished / undone
    created_by = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    finished_by = Column(String, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    note = Column(Text, nullable=False, default="")
    snapshot = Column(Text, nullable=True)           # finished: the BRS and the matched entries as they were (JSON)


class BankStatement(Base):
    """One uploaded bank statement file of a reconciliation."""

    __tablename__ = "bank_statements"

    id = Column(String, primary_key=True)
    recon_id = Column(String, nullable=False, index=True)
    file_name = Column(String, nullable=False, default="")
    uploaded_by = Column(String, nullable=False)
    uploaded_at = Column(DateTime, nullable=False, default=datetime.now)
    lines = Column(Integer, nullable=False, default=0)
    skipped = Column(Integer, nullable=False, default=0)       # rows without a date / amount (titles, totals)
    duplicates = Column(Integer, nullable=False, default=0)    # lines already uploaded before
    outside = Column(Integer, nullable=False, default=0)       # lines outside the period (left out)
    opening = Column(Float, nullable=True)
    closing = Column(Float, nullable=True)
    first_date = Column(String, nullable=True)
    last_date = Column(String, nullable=True)
    balance_ok = Column(Integer, nullable=True)
    mapping = Column(Text, nullable=False, default="{}")


class BankLine(Base):
    """One line of a bank statement."""

    __tablename__ = "bank_lines"

    id = Column(Integer, primary_key=True, autoincrement=True)
    recon_id = Column(String, nullable=False, index=True)
    statement_id = Column(String, nullable=False, index=True)
    company = Column(String, nullable=False)
    bank_ledger = Column(String, nullable=False)
    dup_key = Column(String, nullable=False, index=True)       # the same line uploaded again has the same key
    row_no = Column(Integer, nullable=False, default=0)
    txn_date = Column(String, nullable=False)
    value_date = Column(String, nullable=True)
    narration = Column(Text, nullable=False, default="")
    ref = Column(String, nullable=False, default="")
    out_amt = Column(Float, nullable=False, default=0)
    in_amt = Column(Float, nullable=False, default=0)
    balance = Column(Float, nullable=True)
    explained = Column(Text, nullable=True)                    # the user's reason for a bank-only line that is not posted


class BankMatch(Base):
    """Bank line(s) <-> Tally voucher(s) (by MasterID) that are the same money."""

    __tablename__ = "bank_matches"

    id = Column(Integer, primary_key=True, autoincrement=True)
    recon_id = Column(String, nullable=False, index=True)
    line_ids = Column(Text, nullable=False, default="[]")
    master_ids = Column(Text, nullable=False, default="[]")
    how = Column(String, nullable=False, default="")
    state = Column(String, nullable=False, default="auto")     # auto / suggested / accepted / manual
    others = Column(Integer, nullable=False, default=0)        # other entries that could also be it (suggestions)
    created_by = Column(String, nullable=False, default="")
    created_at = Column(DateTime, nullable=False, default=datetime.now)


class JournalEntry(Base):
    """Manual Journal (F7) vouchers posted to Tally Prime via TallyFlow."""

    __tablename__ = "journal_entries"

    id = Column(String, primary_key=True, index=True)
    company = Column(String, nullable=False, index=True)
    master_id = Column(String, nullable=False, default="", index=True)
    voucher_date = Column(String, nullable=False)
    reference = Column(String, nullable=False, default="")
    narration = Column(Text, nullable=False, default="")
    total = Column(Float, nullable=False, default=0)
    lines_json = Column(Text, nullable=False, default="[]")
    attachment_ids = Column(Text, nullable=False, default="[]")
    created_by = Column(String, nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    undone_at = Column(DateTime, nullable=True)
    undone_by = Column(String, nullable=True)
    undo_reason = Column(Text, nullable=True)


class ContraEntry(Base):
    """Cash deposits, cash withdrawals and bank transfers posted to Tally Prime via TallyFlow."""

    __tablename__ = "contra_entries"

    id = Column(String, primary_key=True, index=True)
    company = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False, index=True)          # deposit / withdraw / transfer
    master_id = Column(String, nullable=False, default="")
    voucher_date = Column(String, nullable=False)
    from_account = Column(String, nullable=False)
    to_account = Column(String, nullable=False)
    amount = Column(Float, nullable=False, default=0)
    reference = Column(String, nullable=False, default="")
    note = Column(Text, nullable=False, default="")
    created_by = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    undone_at = Column(DateTime, nullable=True)
    undone_by = Column(String, nullable=True)
    undo_reason = Column(Text, nullable=True)
