"""Customers (debtors): Add Invoice, Receive Payment, unpaid invoices and customer statements.

Invoices and receipts are posted to Tally (Sales / Receipt vouchers). While Tally is offline they
are saved in Pending and posted later with the same checks (services/customer_posting.py).
"""

from __future__ import annotations

from datetime import date as _date
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from fastapi.responses import Response
from sqlalchemy.orm import Session

from backend.app.db import get_db
from backend.app.deps import require_permission, verify_company_scope, require_any_permission
from backend.app.models import PendingEntry, User
from backend.app.services import attachments
from backend.app.services import (credit_terms, customer_changes, customer_posting as cp, excel_export as xl, invoices, pending_queue,
                                  receipts, tally_gateway, unpaid_bills, voucher_folders)
from backend.app.services.customer_posting import InvoiceRequest, ReceiptRequest  # noqa: F401  (API models)
from backend.app.services.statement_matching import match_bills_and_payments
from backend.app.services.supplier_report import iso

router = APIRouter(prefix="/api/customers", tags=["Customers"])

_company_open = cp.company_open
SORTS = "^(date_new|date_old|due|amount_high|amount_low|name)$"


def _sort(rows: List[Dict[str, Any]], sort: Optional[str], name_key: str) -> List[Dict[str, Any]]:
    if sort == "date_old":
        return sorted(rows, key=lambda r: str(r.get("date") or ""))
    if sort == "due":
        return sorted(rows, key=lambda r: str(r.get("due_date") or "9999"))
    if sort == "amount_high":
        return sorted(rows, key=lambda r: -float(r.get("amount") or 0))
    if sort == "amount_low":
        return sorted(rows, key=lambda r: float(r.get("amount") or 0))
    if sort == "name":
        return sorted(rows, key=lambda r: (str(r.get(name_key) or "").lower(), str(r.get("date") or "")))
    return sorted(rows, key=lambda r: str(r.get("date") or ""), reverse=True)  # date_new (default)


def _pending_invoices(db: Session, company: str) -> List[Dict[str, Any]]:
    out = []
    for e in db.query(PendingEntry).filter(PendingEntry.kind == "invoice", PendingEntry.status.in_(pending_queue.OPEN_STATUSES)).all():
        if e.company.strip().lower() != company.strip().lower():
            continue
        p = pending_queue.payload_of(e)
        total = pending_queue._amount("invoice", p)
        out.append({"company": company, "customer": p.get("customer", ""), "vendor": p.get("customer", ""),
                    "ref": p.get("invoice_no") or "(when posted)", "date": iso(p.get("invoice_date")), "amount": total,
                    "original_amount": total, "paid_amount": 0.0, "notes_amount": 0.0, "voucher_no": "",
                    "payments": [], "is_opening": False, "pending": True, "tally_due": ""})
    return out


@router.get("/unpaid")
def unpaid_invoices(
    company: str = Query(...),
    customer: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    due: Optional[str] = Query(None, pattern="^(late|week)?$"),
    sort: Optional[str] = Query(None, pattern=SORTS),
    format: str = Query("json", pattern="^(json|xlsx)$"),
    current_user: User = Depends(require_any_permission("receive_payment", "customers")),
    db: Session = Depends(get_db),
):
    """Sales invoices not fully received, with due date / late. While Tally is offline: the last copy
    read from Tally (as_of) plus invoices saved in Pending."""
    verify_company_scope(company, current_user)
    as_of = None
    try:
        _company_open(company)
        rows = tally_gateway.fetch_unpaid_invoices([company])
        off = set(tally_gateway.fetch_masters(company).get("billwise_off") or [])
        tally_gateway.remember(f"unpaid_invoices|{company.lower()}", rows)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_503_SERVICE_UNAVAILABLE:
            raise
        rows, as_of = tally_gateway.last_known(f"unpaid_invoices|{company.lower()}")
        if rows is None:
            raise
        rows, off = [dict(r) for r in rows], set()
    rows = rows + _pending_invoices(db, company)
    for r in rows:
        r["customer"] = r.get("customer") or r["vendor"]
    terms = credit_terms.get_terms(db, company, "customer")
    unpaid_bills.add_due(rows, lambda _c: terms)
    if customer:
        rows = [r for r in rows if r["customer"].strip().lower() == customer.strip().lower()]
    if search and search.strip():
        s = search.strip().lower()
        rows = [r for r in rows if s in r["customer"].lower() or s in str(r["ref"]).lower()]
    if due:
        rows = unpaid_bills.due_filter(rows, due)
    keep = ("company", "customer", "ref", "date", "amount", "original_amount", "paid_amount", "notes_amount", "voucher_no",
            "due_date", "due_source", "overdue_days", "days_to_due", "payments", "is_opening", "pending", "master_id", "vch_type")
    items = [{k: r.get(k) for k in keep} for r in rows]
    for i in items:
        i["billwise_off"] = i["customer"] in off
        i["date"] = iso(i["date"])
        i["pending"] = bool(i.get("pending"))
        # may be changed / deleted here: a Sales invoice of Tally with nothing received against it
        i["can_change"] = bool(i.get("master_id")) and not i.get("payments") and not i.get("is_opening") and not i["pending"]             and str(i.get("vch_type") or "").lower() == "sales"
    items = _sort(items, sort, "customer")
    if format == "xlsx":
        sheet = ("Unpaid invoices", ["Invoice date", "Customer", "Invoice no", "Tally Vch", "Amount", "Received", "Credit notes",
                                     "To collect", "Due date", "Days late"],
                 [[xl.dmy(i["date"]), i["customer"], i["ref"], "Opening balance" if i["is_opening"] else
                   ("Not in Tally yet" if i["pending"] else f"Sales {i['voucher_no']}"), i["original_amount"], i["paid_amount"],
                   i.get("notes_amount") or 0, i["amount"], xl.dmy(i["due_date"] or ""), i["overdue_days"] or ""] for i in items]
                 + [["Total", "", "", "", "", "", "", round(sum(i["amount"] for i in items), 2)]],
                 [5, 6, 7, 8], [12, 30, 20, 16, 14, 14, 14, 14, 12, 10])
        body = xl.workbook([f"Unpaid invoices - {company}", f"As of {_date.today():%d-%m-%Y}" + (f" (Tally offline: copy of {as_of})" if as_of else "")], [sheet])
        return Response(body, media_type=xl.XLSX, headers={"Content-Disposition": f'attachment; filename="{xl.safe_name(f"Unpaid_invoices_{company}")}.xlsx"'})
    return {
        "company": company, "items": items, "count": len(items), "as_of": as_of,
        "total": round(sum(i["amount"] for i in items), 2),
        "late_total": round(sum(i["amount"] for i in items if i["overdue_days"]), 2),
        "late_count": sum(1 for i in items if i["overdue_days"]),
    }


def _statement(db: Session, company: str, name: str, txs: List[Dict[str, Any]], off: set) -> Dict[str, Any]:
    invs = [t for t in txs if float(t.get("bill_amount") or 0) > 0]
    recs = [t for t in txs if float(t.get("bill_amount") or 0) <= 0 and float(t.get("paid_amount") or 0) > 0]
    matched, advances = match_bills_and_payments(invs, recs)
    terms = credit_terms.get_terms(db, company, "customer")
    today = _date.today().isoformat()
    rows = []
    by_mid = {str(t.get("master_id") or ""): t for t in recs if t.get("master_id")}

    def _receipt_flags(p: Any) -> Dict[str, Any]:
        raw = by_mid.get(str(getattr(p, "master_id", "") or ""))
        can_del = customer_changes.receipt_can_delete(raw)
        shape = customer_changes.receipt_shape(raw, name) if can_del else None
        can_edit = bool(shape) and abs(shape["amount"] - float(p.amount)) < 0.01
        out = {"master_id": getattr(p, "master_id", "") or "", "can_delete": can_del, "can_edit": can_edit}
        if can_edit:   # what the edit form starts with
            cash = {c.strip().lower() for c in (tally_gateway.fetch_masters(company).get("cash") or [])} | {"cash"}
            out.update(customer_changes.receipt_prefill(raw, shape, cash), against=shape["invoice_ref"])
        return out

    for inv in sorted(matched, key=lambda i: str(i.bill_date), reverse=True):
        d = iso(inv.bill_date)
        due, src = credit_terms.due_date(d, unpaid_bills._tally_due(invs, inv), terms, name)
        open_ = inv.balance_amount > 0.01
        rows.append({
            "invoice_ref": inv.bill_ref, "date": d, "vch_no": inv.voucher_no, "amount": round(inv.bill_amount, 2),
            "received": round(inv.paid_amount, 2), "balance": round(inv.balance_amount, 2),
            "status": {"SETTLED": "Received", "PARTIALLY_PAID": "Partly received"}.get(inv.status, "Not received"),
            "due_date": due if open_ else "", "due_source": src,
            "late_days": (_date.fromisoformat(today) - _date.fromisoformat(due)).days if open_ and due and due < today else 0,
            "receipts": [{"vch_no": p.voucher_no, "date": iso(p.date), "amount": round(p.amount, 2),
                          "ref": p.reference or "", "type": p.voucher_type, "is_note": p.is_note, **_receipt_flags(p)} for p in inv.payments],
            "is_opening": bool(inv.is_opening),
            "master_id": inv.master_id or "",
            "can_change": bool(inv.master_id) and not inv.payments and not inv.is_opening and str(inv.voucher_type).lower() == "sales",
        })
    receipt_dates = [r_["date"] for row in rows for r_ in row["receipts"] if not r_["is_note"] and r_["date"]]
    receipt_dates += [iso(a.date) for a in advances if not a.is_note and iso(a.date)]
    pay_days = []
    for inv, row in ((i, r) for i, r in zip(sorted(matched, key=lambda i: str(i.bill_date), reverse=True), rows)):
        paid = [r_["date"] for r_ in row["receipts"] if not r_["is_note"] and r_["date"]]
        if inv.status == "SETTLED" and row["date"] and paid:
            pay_days.append((_date.fromisoformat(max(paid)) - _date.fromisoformat(row["date"])).days)
    return {
        "last_received": max(receipt_dates) if receipt_dates else "",
        "oldest_late_days": max((r["late_days"] for r in rows), default=0),
        "avg_pay_days": round(sum(pay_days) / len(pay_days)) if pay_days else None,
        "company": company, "customer": name, "invoices": rows,
        "advances": [{"vch_no": a.voucher_no, "date": iso(a.date), "amount": round(a.amount, 2), "ref": a.reference or "",
                      "type": a.voucher_type, "is_note": a.is_note, **_receipt_flags(a)} for a in advances],
        "billwise_off": name in off,
        "total_notes": round(sum(float(t.get("paid_amount") or 0) for t in recs if t.get("is_note")), 2),
        "total_invoiced": round(sum(r["amount"] for r in rows), 2),
        "total_received": round(sum(float(t.get("paid_amount") or 0) for t in recs if not t.get("is_note")), 2),
        "balance": round(sum(float(t.get("bill_amount") or 0) - float(t.get("paid_amount") or 0) for t in txs), 2),
        "late": round(sum(r["balance"] for r in rows if r["late_days"]), 2),
        "open_invoices": sum(1 for r in rows if r["balance"] > 0.01),
    }


@router.get("/summary")
def customers_summary(
    company: str = Query(...),
    current_user: User = Depends(require_permission("customers")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """All customers: invoiced, received, credit notes, still to receive and late (one Tally read)."""
    verify_company_scope(company, current_user)
    _company_open(company)
    m = tally_gateway.fetch_masters(company)
    names = list(m.get("customers") or [])
    off = set(m.get("billwise_off") or [])
    per = tally_gateway.fetch_customer_transactions(company, names) if names else {}
    rows = []
    for n in names:
        st = _statement(db, company, n, per.get(n, []), off)
        rows.append({"customer": n, "invoiced": st["total_invoiced"], "received": st["total_received"],
                     "notes": st["total_notes"], "balance": st["balance"], "late": st["late"],
                     "open_invoices": st["open_invoices"], "billwise_off": n in off,
                     "last_received": st["last_received"], "oldest_late_days": st["oldest_late_days"]})
    rows.sort(key=lambda r: (-r["balance"], r["customer"].lower()))
    keys = ("invoiced", "received", "notes", "balance", "late")
    return {"company": company, "customers": rows, "totals": {k: round(sum(r[k] for r in rows), 2) for k in keys}}


@router.get("/statement-export")
def statement_export(
    company: str = Query(...),
    customer: Optional[str] = Query(None, description="One customer; empty = all customers"),
    current_user: User = Depends(require_permission("customers")),
    db: Session = Depends(get_db),
):
    """Excel: one customer's statement, or all customers (summary + every invoice with its receipts)."""
    verify_company_scope(company, current_user)
    _company_open(company)
    m = tally_gateway.fetch_masters(company)
    names = [customer] if customer else list(m.get("customers") or [])
    off = set(m.get("billwise_off") or [])
    per = tally_gateway.fetch_customer_transactions(company, names) if names else {}
    statements = [_statement(db, company, n, per.get(n, []), off) for n in names]

    inv_rows, rec_rows = [], []
    for st in statements:
        for r in st["invoices"]:
            inv_rows.append([xl.dmy(r["date"]) if r["date"] else "Opening", st["customer"], r["invoice_ref"],
                             "Opening balance" if r["is_opening"] else f"Sales {r['vch_no']}", r["amount"], r["received"],
                             r["balance"], r["status"], xl.dmy(r["due_date"]), r["late_days"] or ""])
            for p in r["receipts"]:
                rec_rows.append([xl.dmy(p["date"]), st["customer"], r["invoice_ref"], f"{p['type']} {p['vch_no']}",
                                 "Return (not money)" if p["is_note"] else "Money", p["amount"], p["ref"]])
        for a in st["advances"]:
            rec_rows.append([xl.dmy(a["date"]), st["customer"], "On account", f"{a['type']} {a['vch_no']}",
                             "Return (not money)" if a["is_note"] else "Advance", a["amount"], a["ref"]])
    sheets = []
    if not customer:
        sheets.append(("Customers", ["Customer", "Invoiced", "Received (money)", "Credit notes", "Still to receive", "Late", "Open invoices"],
                       [[st["customer"], st["total_invoiced"], st["total_received"], st["total_notes"], st["balance"], st["late"],
                         st["open_invoices"]] for st in sorted(statements, key=lambda s: -s["balance"])]
                       + [["Total", round(sum(s["total_invoiced"] for s in statements), 2),
                           round(sum(s["total_received"] for s in statements), 2), round(sum(s["total_notes"] for s in statements), 2),
                           round(sum(s["balance"] for s in statements), 2), round(sum(s["late"] for s in statements), 2)]],
                       [2, 3, 4, 5, 6], [32, 15, 17, 14, 17, 14, 13]))
    sheets.append(("Invoices", ["Date", "Customer", "Invoice no", "Tally Vch", "Amount", "Received + notes", "Still to receive",
                                "Status", "Due date", "Days late"], inv_rows, [5, 6, 7], [12, 28, 18, 16, 14, 16, 16, 16, 12, 10]))
    sheets.append(("Receipts and notes", ["Date", "Customer", "Against invoice", "Tally Vch", "Kind", "Amount", "UTR / Ref"],
                   rec_rows, [6], [12, 28, 18, 18, 18, 14, 22]))
    title = [f"Customer statement - {customer or 'All customers'}", f"{company} - as of {_date.today():%d-%m-%Y}, read from Tally Prime"]
    name = xl.safe_name(f"Customer_statement_{company}_{customer or 'All'}")
    return Response(xl.workbook(title, sheets), media_type=xl.XLSX, headers={"Content-Disposition": f'attachment; filename="{name}.xlsx"'})


@router.get("/{name}/statement")
def customer_statement(
    name: str,
    company: str = Query(...),
    current_user: User = Depends(require_permission("customers")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Every invoice of the customer with the receipts that settled it, and receipts not against an invoice."""
    verify_company_scope(company, current_user)
    _company_open(company)
    txs = tally_gateway.fetch_customer_transactions(company, [name]).get(name, [])
    return _statement(db, company, name, txs, set(tally_gateway.fetch_masters(company).get("billwise_off") or []))


# ---------------------------------------------------------------------------- Receive Payment

@router.get("/receipt-rules")
def receipt_rules(current_user: User = Depends(require_permission("receive_payment")),
                  db: Session = Depends(get_db)) -> Dict[str, Any]:
    return receipts.get_rules(db)


@router.post("/receipts", status_code=status.HTTP_201_CREATED)
def receive_payment(
    req: ReceiptRequest,
    current_user: User = Depends(require_permission("receive_payment")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Record money received as a Tally Receipt. Tally offline: saved in Pending and posted later."""
    verify_company_scope(req.company, current_user)
    if not tally_gateway.is_tally_reachable():
        date_iso = cp.check_receipt_offline(db, req)
        atts = attachments.validate_ids(db, req.attachment_ids, req.company, current_user)
        entry = pending_queue.enqueue(db, "receipt", req.model_dump(), current_user, "Tally Prime is offline")
        link_ref = req.invoice_ref.strip() or "On Account"
        attachments.link(db, atts, kind="receipt", ref=link_ref, vendor=req.customer, user=current_user, pending_id=entry.id)
        voucher_folders.record(
            db, tag=pending_queue.tag_of(entry), company=req.company, kind="receipt",
            details={"company": req.company, "date": date_iso.replace("-", ""), "vendor": req.customer, "ref": link_ref,
                     "mode": req.receipt_mode, "account": req.bank_account or "Cash", "amount": float(req.amount)},
            user=current_user, atts=atts, posted=False, pending_id=entry.id)
        return {"success": True, "queued": True, "pending_id": entry.id, "tally_id": pending_queue.tag_of(entry),
                "message": f"Tally Prime is offline: the receipt of {receipts._money(req.amount)} from {req.customer} "
                           "is saved and will be posted when Tally is back (see Pending)."}
    return cp.post_receipt(db, req, current_user, voucher_folders.new_tag())


# ---------------------------------------------------------------------------- Add Invoice

@router.get("/invoice-setup")
def invoice_setup(
    company: str = Query(...),
    invoice_date: Optional[str] = Query(None),
    current_user: User = Depends(require_permission("add_invoice")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Everything the Add Invoice screen needs. Tally offline: the last copy of the ledgers (as_of)."""
    verify_company_scope(company, current_user)
    d = iso(invoice_date) if invoice_date else _date.today().isoformat()
    as_of = None
    try:
        _company_open(company)
        m = tally_gateway.fetch_masters(company)
        customers = list(m.get("customers") or [])
        refs = invoices.invoice_refs(tally_gateway.fetch_customer_transactions(company, customers) if customers else {})
        tally_gateway.remember(f"invoice_refs|{company.strip().lower()}", refs)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_503_SERVICE_UNAVAILABLE:
            raise
        m, as_of = tally_gateway.last_known(f"masters|{company.lower()}")  # Tally just failed: no second try
        if m is None:
            raise
        customers, refs = list(m.get("customers") or []), _known_refs(company)
    refs += [pending_queue.payload_of(e).get("invoice_no") or "" for e in db.query(PendingEntry).filter(
        PendingEntry.kind == "invoice", PendingEntry.status.in_(pending_queue.OPEN_STATUSES)).all()
        if e.company.strip().lower() == company.strip().lower()]
    return {
        "company": company, "as_of": as_of, "offline": as_of is not None,
        "next_invoice_no": invoices.next_number(db, company, d, refs),
        "prefix": invoices.get_prefix(db, company),
        "customers": customers,
        "gstin": {n: g for n, g in (m.get("gstin") or {}).items() if n in customers},
        "customer_groups": list(m.get("debtor_groups") or ["Sundry Debtors"]),
        "group_of_customer": {n: (m.get("ledger_details") or {}).get(n, {}).get("parent") or "" for n in customers},
        "income_ledgers": list(m.get("income_ledgers") or []),
        "income_groups": list(m.get("income_groups") or cp.INCOME_GROUPS),
        "all_groups": list(m.get("groups") or []),
        "ledger_groups": {n: (m.get("ledger_details") or {}).get(n, {}).get("parent") or "" for n in m.get("income_ledgers") or []},
        "gst_rates": list(invoices.GST_RATES),
        "credit_days": credit_terms.get_terms(db, company, "customer"),
    }


def _known_refs(company: str) -> List[str]:
    """Invoice numbers last seen in Tally (Add Invoice screen and Unpaid Invoices), for numbering offline."""
    key = company.strip().lower()
    refs, _ = tally_gateway.last_known(f"invoice_refs|{key}")
    rows, _ = tally_gateway.last_known(f"unpaid_invoices|{key}")
    return [str(r) for r in (refs or [])] + [str(r.get("ref") or "") for r in (rows or []) if isinstance(r, dict)]


@router.post("/invoices", status_code=status.HTTP_201_CREATED)
def create_invoice(
    req: InvoiceRequest,
    current_user: User = Depends(require_permission("add_invoice")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Post a sales invoice (one or more lines). Tally offline: saved in Pending with its number
    reserved, and posted later with the same checks."""
    verify_company_scope(req.company, current_user)
    return post_invoice_entry(db, current_user, req)


def post_invoice_entry(db: Session, current_user: User, req: InvoiceRequest) -> Dict[str, Any]:
    """Everything Add Invoice does after the permission check (also used by the Excel import, invoice by invoice)."""
    if not tally_gateway.is_tally_reachable():
        d = cp.check_invoice_offline(req)
        atts = attachments.validate_ids(db, req.attachment_ids, req.company, current_user)
        payload = req.model_dump()
        if not payload["invoice_no"].strip():
            waiting = _known_refs(req.company) + [pending_queue.payload_of(e).get("invoice_no") or "" for e in db.query(PendingEntry).filter(
                PendingEntry.kind == "invoice", PendingEntry.status.in_(pending_queue.OPEN_STATUSES)).all()]
            payload["invoice_no"] = invoices.next_number(db, req.company, d, waiting)
        elif pending_queue.waiting_invoice(db, req.company, payload["invoice_no"]):
            raise HTTPException(status.HTTP_409_CONFLICT, f"Invoice {payload['invoice_no']} is already saved and waiting (see Pending).")
        invoices.remember_number(db, req.company, payload["invoice_no"])
        entry = pending_queue.enqueue(db, "invoice", payload, current_user, "Tally Prime is offline")
        attachments.link(db, atts, kind="invoice", ref=payload["invoice_no"], vendor=req.customer, user=current_user, pending_id=entry.id)
        fig = cp.invoice_figures(req)
        voucher_folders.record(
            db, tag=pending_queue.tag_of(entry), company=req.company, kind="invoice",
            details={"company": req.company, "date": d.replace("-", ""), "vendor": req.customer, "ref": payload["invoice_no"],
                     "amount": fig["taxable"], "total": fig["total"]},
            user=current_user, atts=atts, posted=False, pending_id=entry.id)
        total = fig["total"]
        return {"success": True, "queued": True, "pending_id": entry.id, "tally_id": pending_queue.tag_of(entry),
                "invoice_no": payload["invoice_no"], "customer": req.customer, "total": total, "voucher_no": None,
                "created": [],
                "message": f"Tally Prime is offline: invoice {payload['invoice_no']} for {receipts._money(total)} is saved "
                           "and will be posted when Tally is back (see Pending)."}
    return cp.post_invoice(db, req, current_user, voucher_folders.new_tag())


# ---------------------------------------------------------------------------- change / delete (invoices and receipts)

class InvoiceEditRequest(InvoiceRequest):
    original_ref: str = Field(..., min_length=1, description="The invoice being changed (its number stays)")


class ReceiptEditRequest(ReceiptRequest):
    master_id: str = Field(..., min_length=1, description="Tally's id of the receipt being changed")


class InvoiceDeleteRequest(BaseModel):
    company: str
    customer: str
    ref: str = Field(..., min_length=1)
    reason: str = Field("", max_length=300)


class ReceiptDeleteRequest(BaseModel):
    company: str
    customer: str
    master_id: str = Field(..., min_length=1)
    reason: str = Field("", max_length=300)


@router.get("/invoices/detail")
def invoice_detail(
    company: str = Query(...), customer: str = Query(...), ref: str = Query(...),
    current_user: User = Depends(require_permission("add_invoice")),
) -> Dict[str, Any]:
    """An invoice of Tally as Add Invoice needs it to edit it (lines, GST kind, a best-guess GST rate)."""
    verify_company_scope(company, current_user)
    cp.company_open(company)
    cust = customer_changes.resolve_customer(company, customer)
    raw, _item = customer_changes.find_invoice(company, cust, ref, "changed")
    return {"company": company, "customer": cust, **customer_changes.invoice_detail(raw, cust, tally_gateway.fetch_masters(company))}


@router.put("/invoices")
def edit_invoice(req: InvoiceEditRequest, current_user: User = Depends(require_permission("add_invoice")),
                 db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Change an invoice that has nothing received against it: date, lines, GST, credit days (customer and number stay)."""
    verify_company_scope(req.company, current_user)
    return customer_changes.edit_invoice(db, current_user, req)


@router.delete("/invoices")
def delete_invoice(req: InvoiceDeleteRequest, current_user: User = Depends(require_permission("add_invoice")),
                   db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Delete an invoice that has nothing received against it (its number is not given out again)."""
    verify_company_scope(req.company, current_user)
    return customer_changes.delete_invoice(db, current_user, req.company, req.customer, req.ref, req.reason)


@router.put("/receipts")
def edit_receipt(req: ReceiptEditRequest, current_user: User = Depends(require_permission("receive_payment")),
                 db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Change a plain receipt (amount, date, mode, bank, reference). Customer and invoice stay."""
    verify_company_scope(req.company, current_user)
    return customer_changes.edit_receipt(db, current_user, req)


@router.delete("/receipts")
def delete_receipt(req: ReceiptDeleteRequest, current_user: User = Depends(require_permission("receive_payment")),
                   db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Delete a receipt; the invoice it settled is open again."""
    verify_company_scope(req.company, current_user)
    return customer_changes.delete_receipt(db, current_user, req.company, req.customer, req.master_id, req.reason)
