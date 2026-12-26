"""Reports for the accountant / CA."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from sqlalchemy.orm import Session

from backend.app.db import get_db
from backend.app.deps import get_current_active_user, require_admin, require_permission, verify_company_scope
from backend.app.models import PendingEntry, User
from pydantic import BaseModel, Field

from backend.app.services import balance_sheet, trial_balance, cash_limit, credit_terms, pending_queue, profit_loss, supplier_report, tally_gateway, to_pay

router = APIRouter(prefix="/api/reports", tags=["Reports"])


@router.get("/cash-day")
def cash_day_report(
    company: str = Query(...),
    date_from: str = Query(..., description="YYYY-MM-DD"),
    date_to: str = Query(..., description="YYYY-MM-DD"),
    format: str = Query("json", pattern="^(json|xlsx)$"),
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Suppliers paid more than the day limit in cash on one day (Income Tax s.40A(3)),
    read from Tally, with who confirmed the notice in TallyFlow."""
    verify_company_scope(company, current_user)
    report: Dict[str, Any] = cash_limit.day_report(db, company, date_from, date_to)
    if format == "xlsx":
        name = f"Cash_above_limit_{company}_{report['date_from']}_{report['date_to']}.xlsx".replace(" ", "_")
        return Response(cash_limit.day_report_xlsx(report),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})
    return report


_MEDIA = {"xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "pdf": "application/pdf"}


@router.get("/bills-payments")
def bills_payments_report(
    company: str = Query(...),
    date_from: str = Query(..., description="YYYY-MM-DD"),
    date_to: str = Query(..., description="YYYY-MM-DD"),
    vendor: Optional[str] = Query(None, description="One supplier; omit for all suppliers"),
    status_filter: str = Query("all", alias="status", pattern="^(all|paid|part|unpaid|open)$"),
    format: str = Query("json", pattern="^(json|xlsx|pdf)$"),
    current_user: User = Depends(require_permission("reports")),
    db: Session = Depends(get_db),
):
    """Bills dated in the period (paid / remaining as of today) and the ledger view
    (opening due, bills and payments in the period, closing due), per supplier."""
    verify_company_scope(company, current_user)
    d_from, d_to = supplier_report.iso(date_from), supplier_report.iso(date_to)
    if not d_from or not d_to or d_from > d_to:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="Choose a valid period: the From date must be on or before the To date.")
    vendor = (vendor or "").strip() or None
    tally_gateway.ensure_tally_online()
    if company not in tally_gateway.fetch_open_companies():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail=f"Company '{company}' is not open in Tally Prime. Open it in Tally and try again.")
    vendors = [vendor] if vendor else list(tally_gateway.fetch_masters(company).get("vendors") or [])
    try:
        per_vendor = tally_gateway.fetch_supplier_transactions(company, vendors) if vendors else {}
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except ConnectionError:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Tally Prime is offline. Open Tally Prime and try again.")
    entries = pending_queue.visible_query(db, current_user).filter(
        PendingEntry.company == company, PendingEntry.status.in_(pending_queue.OPEN_STATUSES)).all()
    report = supplier_report.compute(company, per_vendor, d_from, d_to, status_filter,
                                     pending=supplier_report.pending_rows(entries, d_from, d_to, vendor),
                                     terms=credit_terms.get_terms(db, company))
    report["vendor"] = vendor
    if format == "json":
        return report
    body = supplier_report.to_xlsx(report, vendor) if format == "xlsx" else supplier_report.to_pdf(report, vendor)
    name = f"Bills_Payments_{company}_{vendor or 'All'}_{d_from}_{d_to}.{format}"
    name = "".join(c if c.isalnum() or c in "._-" else "_" for c in name)
    return Response(body, media_type=_MEDIA[format], headers={"Content-Disposition": f'attachment; filename="{name}"'})


def _pl_period(company: str, date_from: str, date_to: str):
    d_from, d_to = supplier_report.iso(date_from), supplier_report.iso(date_to)
    if not d_from or not d_to or d_from > d_to:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="Choose a valid period: the From date must be on or before the To date.")
    return d_from, d_to


@router.get("/profit-loss")
def profit_loss_report(
    company: str = Query(...),
    date_from: str = Query(..., description="YYYY-MM-DD"),
    date_to: str = Query(..., description="YYYY-MM-DD"),
    format: str = Query("json", pattern="^(json|xlsx|pdf)$"),
    view: str = Query("t", pattern="^(t|vertical)$", description="t = Dr | Cr as Tally prints it; vertical = one column"),
    detail: str = Query("detailed", pattern="^(detailed|condensed)$", description="condensed = group totals only"),
    show_zero: bool = Query(False, description="also list ledgers with nothing in the period"),
    current_user: User = Depends(require_permission("reports")),
    db: Session = Depends(get_db),
):
    """Profit & Loss A/c (Trading + P&L) for the period, read from Tally's own report. Also as an Excel file or a PDF."""
    verify_company_scope(company, current_user)
    d_from, d_to = _pl_period(company, date_from, date_to)
    tally_gateway.ensure_tally_online()
    data = tally_gateway.fetch_profit_loss_data(company, d_from, d_to)
    books = data.get("books_from") or ""
    note = []
    if books and d_from < books:
        note.append(f"The books begin on {books}; the report starts from then.")
        d_from = books
        if d_from > d_to:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"The books of {company} begin on {books}. Choose a period from then.")
        data = tally_gateway.fetch_profit_loss_data(company, d_from, d_to)
    pending = db.query(PendingEntry).filter(
        PendingEntry.company == company, PendingEntry.kind.in_(pending_queue.FIRST_KINDS),
        PendingEntry.status.in_(pending_queue.OPEN_STATUSES)).count()
    try:
        report = profit_loss.build(company, d_from, d_to, data["pl_xml"], data["groups"], data["bs_xml"], books, pending)
    except Exception:  # noqa: BLE001 - a reply that cannot be read is Tally's, not ours to guess at
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Tally's Profit & Loss reply could not be read. Try again, or check the report in Tally.")
    report["warnings"] = note + report["warnings"]
    if format != "json":
        detailed = detail == "detailed"
        body = (profit_loss.to_xlsx if format == "xlsx" else profit_loss.to_pdf)(report, view, show_zero, detailed)
        name = "".join(c if c.isalnum() or c in "._-" else "_" for c in f"Profit_Loss_{company}_{report['date_from']}_{report['date_to']}.{format}")
        return Response(body, media_type=_MEDIA[format], headers={"Content-Disposition": f'attachment; filename="{name}"'})
    report["layout"] = profit_loss.layout(report)
    return profit_loss.to_json(report)


@router.get("/balance-sheet")
def balance_sheet_report(
    company: str = Query(...),
    as_on: str = Query(..., description="YYYY-MM-DD"),
    format: str = Query("json", pattern="^(json|xlsx|pdf)$"),
    detail: str = Query("detailed", pattern="^(detailed|condensed)$"),
    show_zero: bool = Query(False, description="also list lines with nothing"),
    current_user: User = Depends(require_permission("reports")),
    db: Session = Depends(get_db),
):
    """Balance Sheet as on a date, read from Tally's own report, with three self-checks (sides equal, nett profit agrees with
    the Profit & Loss, every group equals its lines)."""
    verify_company_scope(company, current_user)
    day = supplier_report.iso(as_on)
    if not day:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Choose a valid date for the Balance Sheet.")
    fy_from = balance_sheet.fy_start(day)
    tally_gateway.ensure_tally_online()
    data = tally_gateway.fetch_profit_loss_data(company, fy_from, day)
    books = data.get("books_from") or ""
    if books and day < books:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"The books of {company} begin on {books}. Choose a date from then.")
    if books and fy_from < books:                      # the company began part-way through this year: the report starts from then
        fy_from = books
        data = tally_gateway.fetch_profit_loss_data(company, fy_from, day)
    pending = db.query(PendingEntry).filter(
        PendingEntry.company == company, PendingEntry.kind.in_(pending_queue.FIRST_KINDS),
        PendingEntry.status.in_(pending_queue.OPEN_STATUSES)).count()
    try:
        report = balance_sheet.build(company, day, fy_from, data["bs_xml"], data["pl_xml"], data["groups"], books, pending)
        if report["totals"]["difference"] != 0 and books:         # does the gap equal Tally's difference in opening balances?
            try:
                before = trial_balance.day_before(books)
                pre = tally_gateway.fetch_trial_balance_xml(company, f"{int(before[:4]) - 1}{before[4:]}", before)
                opening_diff = -trial_balance.net_of(pre, data["groups"])
            except Exception:  # noqa: BLE001 - only explains a difference; the difference itself is still shown
                opening_diff = None
            if opening_diff is not None:
                report = balance_sheet.build(company, day, fy_from, data["bs_xml"], data["pl_xml"], data["groups"], books, pending, opening_diff)
    except Exception:  # noqa: BLE001 - a reply that cannot be read is Tally's, not ours to guess at
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Tally's Balance Sheet reply could not be read. Try again, or check the report in Tally.")
    if format != "json":
        try:
            body = (balance_sheet.to_xlsx if format == "xlsx" else balance_sheet.to_pdf)(report, show_zero, detail == "detailed")
        except Exception:  # noqa: BLE001
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Could not make the {'Excel file' if format == 'xlsx' else 'PDF'}. Try again.")
        name = "".join(c if c.isalnum() or c in "._-" else "_" for c in f"Balance_Sheet_{company}_{day}.{format}")
        return Response(body, media_type=_MEDIA[format], headers={"Content-Disposition": f'attachment; filename="{name}"'})
    return balance_sheet.to_json(report)


@router.get("/trial-balance")
def trial_balance_report(
    company: str = Query(...),
    date_from: str = Query(..., description="YYYY-MM-DD"),
    date_to: str = Query(..., description="YYYY-MM-DD"),
    view: str = Query("closing", pattern="^(closing|full)$", description="full adds Opening | Transactions | Closing for every line"),
    format: str = Query("json", pattern="^(json|xlsx|pdf)$"),
    detail: str = Query("detailed", pattern="^(detailed|condensed)$", description="condensed = group totals only"),
    show_zero: bool = Query(False, description="also list lines with nothing"),
    current_user: User = Depends(require_permission("reports")),
    db: Session = Depends(get_db),
):
    """Trial Balance (closing Debit / Credit) for the period, read from Tally's own report, with self-checks."""
    verify_company_scope(company, current_user)
    d_from, d_to = _pl_period(company, date_from, date_to)
    tally_gateway.ensure_tally_online()
    data = tally_gateway.fetch_profit_loss_data(company, d_from, d_to)
    books = data.get("books_from") or ""
    if books and d_from < books:
        d_from = books
        if d_from > d_to:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"The books of {company} begin on {books}. Choose a period from then.")
        data = tally_gateway.fetch_profit_loss_data(company, d_from, d_to)
    groups = data["groups"]
    tb_xml = tally_gateway.fetch_trial_balance_xml(company, d_from, d_to)
    pre_xml = ""
    try:
        if books and trial_balance.net_of(tb_xml, groups) != trial_balance.ZERO:
            before = trial_balance.day_before(books)
            pre_xml = tally_gateway.fetch_trial_balance_xml(company, f"{int(before[:4]) - 1}{before[4:]}", before)
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - only explains a difference; the difference itself is still shown
        pre_xml = ""
    pending = db.query(PendingEntry).filter(
        PendingEntry.company == company, PendingEntry.kind.in_(pending_queue.FIRST_KINDS),
        PendingEntry.status.in_(pending_queue.OPEN_STATUSES)).count()
    try:
        report = trial_balance.build(company, d_from, d_to, tb_xml, groups, books, pre_xml, data["pl_xml"], data["bs_xml"], pending)
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Tally's Trial Balance reply could not be read. Try again, or check the report in Tally.")
    if view == "full":
        try:
            vouchers = tally_gateway.fetch_gst_vouchers(company, d_from, d_to)
            parents = tally_gateway.fetch_ledger_parents(company)
        except ConnectionError:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Tally Prime is offline. Open Tally Prime and try again.")
        prior_xml = ""
        if books and d_from > books:                      # Tally's own balances the day before, to compare the Opening with
            try:
                prior_xml = tally_gateway.fetch_trial_balance_xml(company, books, trial_balance.day_before(d_from))
            except HTTPException:
                prior_xml = ""
        try:
            trial_balance.add_full(report, vouchers, parents, groups, prior_xml)
        except Exception:  # noqa: BLE001
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="The Opening / Transactions view could not be built. Try again, or use Closing only.")
    if format != "json":
        try:
            body = (trial_balance.to_xlsx if format == "xlsx" else trial_balance.to_pdf)(report, view, show_zero, detail == "detailed")
        except Exception:  # noqa: BLE001
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Could not make the {'Excel file' if format == 'xlsx' else 'PDF'}. Try again.")
        name = "".join(c if c.isalnum() or c in "._-" else "_" for c in f"Trial_Balance_{company}_{report['date_from']}_{report['date_to']}.{format}")
        return Response(body, media_type=_MEDIA[format], headers={"Content-Disposition": f'attachment; filename="{name}"'})
    return trial_balance.to_json(report)


@router.get("/profit-loss/vouchers")
def profit_loss_vouchers(
    company: str = Query(...),
    date_from: str = Query(...),
    date_to: str = Query(...),
    name: str = Query(..., min_length=1, description="A ledger, or a group, from the statement"),
    current_user: User = Depends(require_permission("reports")),
    db: Session = Depends(get_db),
):
    """The vouchers behind one line of the statement. A group gives the vouchers of every ledger inside it."""
    verify_company_scope(company, current_user)
    d_from, d_to = _pl_period(company, date_from, date_to)
    tally_gateway.ensure_tally_online()
    if company not in tally_gateway.fetch_open_companies():
        raise tally_gateway._not_open(company)
    groups = tally_gateway.fetch_group_list(company)
    names = [name]
    if name.strip().lower() in {g.strip().lower() for g, _ in groups}:
        names = profit_loss.group_ledgers(name, tally_gateway.fetch_ledger_parents(company), groups)
    try:
        vouchers = tally_gateway.fetch_gst_vouchers(company, d_from, d_to)
    except ConnectionError:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Tally Prime is offline. Open Tally Prime and try again.")
    rows = profit_loss.ledger_vouchers(vouchers, names)
    return {"company": company, "name": name, "date_from": d_from, "date_to": d_to, "ledgers": len(names),
            "vouchers": [{**r, "amount": float(r["amount"])} for r in rows], "total": float(sum((r["amount"] for r in rows), profit_loss.ZERO))}


def _perms(user: User) -> set:
    raw = (user.permissions or "").strip()
    return {p.strip().lower() for p in raw.split(",") if p.strip()} | ({"reports", "unpaid_bills"} if raw == "ALL" or user.role == "admin" else set())


def _can_see_to_pay(current_user: User = Depends(get_current_active_user)) -> User:
    """What to Pay replaces the Unpaid Bills screen: it is open to whoever had Unpaid Bills or Reports."""
    if _perms(current_user) & {"reports", "unpaid_bills"}:
        return current_user
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access Denied: Account lacks required permission 'unpaid_bills'")


@router.get("/to-pay")
def what_to_pay(
    company: str = Query(...),
    kind: str = Query("all", pattern="^(all|suppliers|government)$"),
    due: str = Query("", pattern="^(late|week)?$"),
    supplier: str = Query("", description="Only this supplier (their bills, or their part of the TDS)"),
    format: str = Query("json", pattern="^(json|xlsx)$"),
    current_user: User = Depends(_can_see_to_pay),
    db: Session = Depends(get_db),
):
    """Everything the company has to pay: supplier bills still open and TDS deducted but not yet paid to the government.
    Without the Reports permission only the supplier bills are shown (the TDS rows come from the TDS register)."""
    verify_company_scope(company, current_user)
    if "reports" not in _perms(current_user):
        if kind == "government":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access Denied: Account lacks required permission 'reports'")
        kind = "suppliers"
    rep = to_pay.build(db, company, kind=kind, due=due, supplier=supplier)
    if format == "xlsx":
        return Response(to_pay.to_xlsx(rep), media_type=_MEDIA["xlsx"],
                        headers={"Content-Disposition": f'attachment; filename="What_to_pay_{company}.xlsx"'.replace(" ", "_")})
    return rep


@router.get("/to-pay/tds-month")
def tds_month(company: str = Query(...), month: str = Query(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$"), supplier: Optional[str] = Query(None),
              current_user: User = Depends(require_permission("reports")), db: Session = Depends(get_db)):
    """The TDS of one month by section (TDS Payable ledger), before paying it: the whole month, or one supplier's part."""
    verify_company_scope(company, current_user)
    return to_pay.tds_month(db, company, month, supplier)


class TdsPayBody(BaseModel):
    company: str
    month: str = Field(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    bank_account: str = Field(..., min_length=1)
    paid_on: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$", description="Date on the challan")
    challan_no: str = Field(..., min_length=1, max_length=60)
    supplier: Optional[str] = Field(None, description="Pay only this supplier's TDS (one challan per supplier)")


@router.post("/to-pay/tds-pay")
def pay_tds(body: TdsPayBody, current_user: User = Depends(require_permission("reports")), db: Session = Depends(get_db)):
    """Pay the TDS of a month: posts a Payment voucher in Tally (Dr each TDS Payable ledger, Cr the bank) and marks the month paid."""
    verify_company_scope(body.company, current_user)
    return to_pay.pay_tds(db, body.company, body.month, body.bank_account, body.paid_on, body.challan_no, current_user, body.supplier)


@router.get("/entries-export")
def entries_export(company: str = Query(...), current_user: User = Depends(require_permission("reports")), db: Session = Depends(get_db)):
    """Excel of every bill, payment, invoice and receipt entered through TallyFlow for this company (from SQLite), with its status."""
    from backend.app.services import entries
    verify_company_scope(company, current_user)
    name = "".join(c if c.isalnum() or c in "._-" else "_" for c in f"TallyFlow_Entries_{company}.xlsx")
    return Response(entries.workbook_bytes(db, company), media_type=_MEDIA["xlsx"], headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/gst-summary")
def gst_summary(
    company: str = Query(...),
    date_from: str = Query(..., description="YYYY-MM-DD"),
    date_to: str = Query(..., description="YYYY-MM-DD"),
    format: str = Query("json", pattern="^(json|xlsx)$"),
    current_user: User = Depends(require_permission("reports")),
    db: Session = Depends(get_db),
):
    """GST collected on sales and paid on purchases, by month and by rate, read from Tally's vouchers."""
    from backend.app.models import TdsEntry
    from backend.app.services import gst_summary as gs
    verify_company_scope(company, current_user)
    d_from, d_to = supplier_report.iso(date_from), supplier_report.iso(date_to)
    if not d_from or not d_to or d_from > d_to:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Choose a valid period: the From date must be on or before the To date.")
    tally_gateway.ensure_tally_online()
    if company not in tally_gateway.fetch_open_companies():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Company '{company}' is not open in Tally Prime. Open it in Tally and try again.")
    try:
        vouchers = tally_gateway.fetch_gst_vouchers(company, d_from, d_to)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except ConnectionError:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Tally Prime is offline. Open Tally Prime and try again.")
    m = tally_gateway.fetch_masters(company)
    parties = list(m.get("vendors") or []) + list(m.get("customers") or [])
    # bills posted through TallyFlow with GST inside the item amount (no CGST / SGST / IGST line in Tally): input GST not claimed
    with_gst_lines = {(v.get("ref") or "").strip().lower() for v in vouchers if any(gs.gst_head(n) for n, _a in v["lines"])}
    from backend.app.services import gst_correction
    fixed = set(gst_correction._registry(db, company))   # already corrected by a GST correction Journal (maybe in a later month)
    k = gst_correction._key
    missing = []
    for e in db.query(TdsEntry).filter(TdsEntry.company == company, TdsEntry.status == "posted").all():
        if (e.gst_amount or 0) > 0.004 and d_from <= (e.bill_date or "") <= d_to and (e.invoice_no or "").strip().lower() not in with_gst_lines                 and f"{k(e.supplier)}|{k(e.invoice_no)}" not in fixed:
            missing.append({"ref": e.invoice_no, "supplier": e.supplier, "date": e.bill_date, "gst": float(e.gst_amount)})
    rep = gs.compute(company, vouchers, parties, d_from, d_to, missing, m.get("gstin"))
    if format == "xlsx":
        name = "".join(c if c.isalnum() or c in "._-" else "_" for c in f"GST_summary_{company}_{d_from}_{d_to}.xlsx")
        return Response(gs.to_xlsx(rep), media_type=_MEDIA["xlsx"], headers={"Content-Disposition": f'attachment; filename="{name}"'})
    return rep


def _month_vouchers(company: str, d_from: str, d_to: str) -> list:
    """The GST vouchers of a period from Tally, with the usual 'open Tally / open the company' answers."""
    tally_gateway.ensure_tally_online()
    if company not in tally_gateway.fetch_open_companies():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Company '{company}' is not open in Tally Prime. Open it in Tally and try again.")
    try:
        return tally_gateway.fetch_gst_vouchers(company, d_from, d_to)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except ConnectionError:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Tally Prime is offline. Open Tally Prime and try again.")


def _gst_plan(db: Session, company: str, month: str, opening: Optional[Dict[str, float]]):
    from backend.app.services import gst_payment
    d_from, d_to = gst_payment.month_range(month)
    vouchers = _month_vouchers(company, d_from, d_to)
    m = tally_gateway.fetch_masters(company)
    parties = list(m.get("vendors") or []) + list(m.get("customers") or [])
    taxes = list(m.get("duties_and_taxes") or m.get("tax_ledgers") or [])
    return gst_payment.plan(db, company, month, vouchers, parties, taxes, opening)


_MONTH = r"^\d{4}-(0[1-9]|1[0-2])$"


@router.get("/gst-pay")
def gst_pay_plan(company: str = Query(...), month: str = Query(..., pattern=_MONTH),
                 opening_igst: Optional[float] = Query(None, ge=0), opening_cgst: Optional[float] = Query(None, ge=0), opening_sgst: Optional[float] = Query(None, ge=0),
                 current_user: User = Depends(require_permission("reports")), db: Session = Depends(get_db)):
    """What paying a month's GST means: credit used against each tax, cash to pay, credit carried forward, and the Tally entries.
    The credit brought forward comes from the last GST payment made in TallyFlow unless it is typed (opening_*)."""
    verify_company_scope(company, current_user)
    typed = None if opening_igst is None and opening_cgst is None and opening_sgst is None else {"IGST": opening_igst or 0, "CGST": opening_cgst or 0, "SGST": opening_sgst or 0}
    return _gst_plan(db, company, month, typed)


class GstPayBody(BaseModel):
    company: str
    month: str = Field(..., pattern=_MONTH)
    opening: Optional[Dict[str, float]] = Field(None, description="Credit brought forward {IGST, CGST, SGST}; empty = from the last GST payment")
    bank_account: str = ""
    paid_on: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    challan_no: str = Field("", max_length=60)


class GstFixBody(BaseModel):
    company: str
    supplier: str
    ref: str
    gst_kind: str = "intra"
    gst: float = 0
    date: Optional[str] = None


class GstFixUndo(BaseModel):
    company: str
    supplier: str
    ref: str
    reason: str = ""


@router.get("/gst-correction")
def gst_correction_preview(company: str = Query(...), supplier: str = Query(...), ref: str = Query(...),
                           current_user: User = Depends(require_permission("reports")), db: Session = Depends(get_db)):
    """A bill with its GST inside the item amount: what the correction Journal would be (read fresh from Tally; nothing posted)."""
    from backend.app.services import gst_correction
    verify_company_scope(company, current_user)
    return gst_correction.preview(db, company, supplier, ref)


@router.post("/gst-correction")
def gst_correction_post(body: GstFixBody, current_user: User = Depends(require_permission("reports")), db: Session = Depends(get_db)):
    """Move the GST of that bill to the Input GST ledgers with one Journal (the bill and its payment are not changed)."""
    from backend.app.services import gst_correction
    verify_company_scope(body.company, current_user)
    return gst_correction.post(db, current_user, body.company, body.supplier, body.ref, body.gst_kind, body.gst, body.date)


@router.delete("/gst-correction")
def gst_correction_undo(body: GstFixUndo, current_user: User = Depends(require_permission("reports")), db: Session = Depends(get_db)):
    """Delete a GST correction made from TallyFlow (by its MasterID)."""
    from backend.app.services import gst_correction
    verify_company_scope(body.company, current_user)
    return gst_correction.undo(db, current_user, body.company, body.supplier, body.ref, body.reason)


@router.post("/gst-pay")
def gst_pay(body: GstPayBody, current_user: User = Depends(require_permission("reports")), db: Session = Depends(get_db)):
    """Pay a month's GST: a set-off Journal (Dr Output, Cr Input) and a Payment for the cash part (Dr Output, Cr bank) in Tally."""
    from backend.app.services import gst_payment
    verify_company_scope(body.company, current_user)
    opening = None if body.opening is None else {h: max(0.0, float(body.opening.get(h) or 0)) for h in ("IGST", "CGST", "SGST")}
    p = _gst_plan(db, body.company, body.month, opening)
    return gst_payment.pay(db, body.company, body.month, p, body.bank_account, body.paid_on, body.challan_no, current_user)


@router.delete("/gst-pay")
def gst_pay_undo(company: str = Query(...), month: str = Query(..., pattern=_MONTH),
                 current_user: User = Depends(require_permission("reports")), db: Session = Depends(get_db)):
    """Undo a month's GST payment: deletes its journal and payment from Tally (by MasterID)."""
    from backend.app.services import gst_payment
    verify_company_scope(company, current_user)
    return gst_payment.undo(db, company, month, current_user)


@router.get("/gst-payments")
def gst_payments(company: str = Query(...), current_user: User = Depends(require_permission("reports")), db: Session = Depends(get_db)):
    """The months whose GST was paid from TallyFlow."""
    from backend.app.services import gst_payment
    verify_company_scope(company, current_user)
    return {"company": company, "months": gst_payment.paid_months(db, company)}


@router.get("/tds-return")
def tds_return(company: str = Query(...), fy: str = Query(..., pattern=r"^\d{4}-\d{2}$"), quarter: int = Query(..., ge=1, le=4),
               format: str = Query("json", pattern="^(json|xlsx)$"),
               current_user: User = Depends(require_permission("reports")), db: Session = Depends(get_db)):
    """The quarterly TDS return data: one row per bill with TDS, the challans, the supplier certificates, and what to fix first."""
    from backend.app.services import tds_return as tr
    verify_company_scope(company, current_user)
    if int(fy[5:]) != (int(fy[:4]) + 1) % 100:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The tax year must look like 2026-27.")
    rep = tr.build(db, company, fy, quarter)
    if format == "xlsx":
        name = "".join(c if c.isalnum() or c in "._-" else "_" for c in f"TDS_return_{company}_{fy}_Q{quarter}.xlsx")
        return Response(tr.to_xlsx(rep), media_type=_MEDIA["xlsx"], headers={"Content-Disposition": f'attachment; filename="{name}"'})
    return rep


class TdsPaidBody(BaseModel):
    company: str
    month: str
    paid: bool = True
    supplier: Optional[str] = None     # tick only this supplier's TDS of the month
    reason: str = ""                   # why it is unticked (goes in the audit log)


@router.put("/to-pay/tds-paid")
def mark_tds_paid(body: TdsPaidBody, current_user: User = Depends(require_permission("reports")), db: Session = Depends(get_db)):
    """Tick (or untick) a month of TDS as paid to the government."""
    import re
    verify_company_scope(body.company, current_user)
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", body.month):
        raise HTTPException(status_code=422, detail="Month must look like 2026-11.")
    to_pay.set_tds_paid(db, body.company, body.month, body.paid, current_user.username, body.supplier,
                        role=str(getattr(current_user, "role", "") or ""), reason=body.reason.strip()[:300])
    return {"ok": True}
