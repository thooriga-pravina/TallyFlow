"""Unpaid bills of a company (Unpaid Bills, Pay Bill, edit / delete checks).

Built from ONE read of the company's vouchers in Tally and the same bill-to-payment
matching as Supplier Statements and Reports, so every screen agrees.
(Before v2.0.12 this asked Tally about each supplier separately: 2+ requests per supplier.)
"""

from __future__ import annotations

from typing import Any, Dict, List

from backend.app.services.statement_matching import match_bills_and_payments
from backend.app.services.tds_totals import tds_credit


def _groups(company: str) -> Dict[str, str]:
    """Tally group chosen for each bill number when it was entered in TallyFlow."""
    from src.tally_service import get_ui_vouchers_log
    out: Dict[str, str] = {}
    clean = (company or "").strip().lower()
    for entry in get_ui_vouchers_log():
        comp = (entry.get("company") or "").strip().lower()
        if comp and clean and comp != clean:
            continue
        r = str(entry.get("ref") or entry.get("invoice_no") or "").strip().lower()
        if r and entry.get("group"):
            out[r] = entry["group"]
    return out


def from_transactions(company: str, per_vendor: Dict[str, List[Dict[str, Any]]],
                      groups: Dict[str, str] | None = None) -> List[Dict[str, Any]]:
    """One row per bill that is not fully paid; per supplier, newest bill first."""
    groups = groups if groups is not None else _groups(company)
    rows: List[Dict[str, Any]] = []
    for vendor in sorted(per_vendor, key=str.lower):
        txs = per_vendor[vendor] or []
        bills = [t for t in txs if float(t.get("bill_amount") or 0) > 0]
        pays = [t for t in txs if float(t.get("bill_amount") or 0) <= 0 and float(t.get("paid_amount") or 0) > 0]
        invoices, _advances = match_bills_and_payments(bills, pays)
        open_bills = [i for i in invoices if i.balance_amount > 0.01]
        open_bills.sort(key=lambda i: (str(i.bill_date), int(i.voucher_no) if str(i.voucher_no).isdigit() else 0), reverse=True)
        for inv in open_bills:
            raw = _raw_bill(bills, inv)
            amt = round(inv.balance_amount, 2)
            orig = round(inv.bill_amount, 2)
            notes = round(sum(p.amount for p in inv.payments if p.is_note), 2)
            paid = round(inv.paid_amount - notes, 2)  # money paid / received; notes are returns
            part = f" (Partially Paid: ₹{amt:,.2f} of ₹{orig:,.2f})" if paid + notes > 0.01 else ""
            rows.append({
                "company": company,
                "vendor": vendor,
                "ref": inv.bill_ref,
                "date": inv.bill_date,
                "amount": amt,
                "original_amount": orig,
                "paid_amount": paid,
                "notes_amount": notes,
                "settled_amount": round(inv.paid_amount, 2),
                "is_opening": bool(raw.get("is_opening")),
                "payments": [{"voucher_no": p.voucher_no, "date": p.date, "amount": round(p.amount, 2),
                              "type": p.voucher_type, "is_note": p.is_note} for p in inv.payments],
                "item": inv.item_description,
                "group": groups.get(str(inv.bill_ref).strip().lower()) or "Fixed Assets",
                "outstanding": amt,
                "voucher_no": inv.voucher_no,
                "master_id": str(raw.get("master_id") or ""),
                "tally_tds": tds_credit(raw, vendor),     # TDS credited in the bill's own voucher
                "vch_type": str(raw.get("type") or ""),
                "tally_due": _tally_due(bills, inv),
                "label": f"Bill #{inv.bill_ref} ({inv.bill_date}) — ₹{amt:,.2f}{part}",
            })
    return rows


def _tally_due(bills: List[Dict[str, Any]], inv) -> str:
    from backend.app.services.supplier_report import _tally_due as due
    return due(bills, inv)


def add_due(rows: List[Dict[str, Any]], terms_for, today: str | None = None) -> List[Dict[str, Any]]:
    """Due date of each row (Tally's own, else bill date + credit days) and how late / how soon.
    `terms_for(company)` gives that company's credit days."""
    from datetime import date as _date
    from backend.app.services import credit_terms, supplier_report
    today = today or _date.today().isoformat()
    for r in rows:
        d = supplier_report.iso(r.get("date"))
        due, source = credit_terms.due_date(d, r.get("tally_due") or "", terms_for(r.get("company") or ""), r.get("vendor") or "")
        r["due_date"], r["due_source"] = due, source
        days = (_date.fromisoformat(due) - _date.fromisoformat(today)).days if due else None
        r["days_to_due"] = days
        r["overdue_days"] = -days if days is not None and days < 0 else None
    return rows


def due_filter(rows: List[Dict[str, Any]], due: str) -> List[Dict[str, Any]]:
    """'late': past the due date; 'week': due from today to 6 days ahead. Soonest first."""
    if due == "late":
        rows = [r for r in rows if r.get("overdue_days")]
    elif due == "week":
        rows = [r for r in rows if r.get("days_to_due") is not None and 0 <= r["days_to_due"] <= 6]
    else:
        return rows
    return sorted(rows, key=lambda r: (r.get("due_date") or "9999", str(r.get("vendor", "")).lower()))


def _raw_bill(bills: List[Dict[str, Any]], inv) -> Dict[str, Any]:
    """The Tally transaction a matched bill came from (same order as passed to the matching)."""
    try:
        return bills[int(str(inv.bill_id).rsplit("-", 1)[1])]
    except (IndexError, ValueError):
        return {}


def change_problem(row: Dict[str, Any] | None, ref: str, action: str) -> str:
    """Why a bill may not be edited / deleted (paid in Tally, or not found), '' if it may."""
    if row is None:
        return (f"Bill '{ref}' cannot be {action} because it is already paid or settled in Tally Prime, "
                "or it is not in Tally.")
    if row.get("is_opening"):
        return (f"Bill '{ref}' is an opening balance (entered in the supplier's ledger in Tally). "
                "Change it in the ledger in Tally.")
    settled = float(row.get("settled_amount", row.get("paid_amount")) or 0)
    if settled > 0.01:
        vchs = ", ".join(f"{p.get('type') or 'Payment'} {p['voucher_no']}" for p in row.get("payments") or [] if p.get("voucher_no"))
        return (f"Bill '{ref}' cannot be {action}: Tally has payments against it "
                f"(₹{settled:,.2f} of ₹{row['original_amount']:,.2f} settled{': ' + vchs if vchs else ''}). "
                "Delete or change that payment in Tally first.")
    return ""
