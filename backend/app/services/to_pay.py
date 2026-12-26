"""What the company needs to pay: supplier bills still open plus TDS deducted but not yet paid to the government."""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.app.models import PendingEntry, TdsDeposit, TdsEntry
from backend.app.services import credit_terms, pending_queue, supplier_report, tds_register, unpaid_bills

WEEK_DAYS = 6  # same "due this week" window as the Unpaid Bills screen (today to 6 days ahead)


def tds_due_date(month: str) -> str:
    """Usual date to pay TDS deducted in `month` (YYYY-MM): the 7th of the next month; for March, 30 April."""
    y, m = int(month[:4]), int(month[5:7])
    if m == 3:
        return date(y, 4, 30).isoformat()
    return date(y + (m == 12), 1 if m == 12 else m + 1, 7).isoformat()


def _status(days: Optional[int], paid: bool = False) -> str:
    if paid:
        return "paid"
    if days is None:
        return "later"
    if days < 0:
        return "late"
    return "week" if days <= WEEK_DAYS else "later"


def _bills(db: Session, company: str, today: str) -> tuple[List[Dict[str, Any]], Optional[str]]:
    rows: List[Dict[str, Any]] = []
    as_of: Optional[str] = None
    try:
        from backend.app.services.tally_gateway import fetch_unpaid_bills_or_last_known
        rows, as_of = fetch_unpaid_bills_or_last_known([company])
        rows = list(rows)
    except Exception:
        rows = []
    for e in db.query(PendingEntry).filter(PendingEntry.kind == "bill", PendingEntry.status.in_(pending_queue.OPEN_STATUSES)).all():
        if e.company.strip().lower() != company.strip().lower():
            continue
        p = pending_queue.payload_of(e)
        plan = p.get("tds_posting") or {}
        payable = float(p.get("amount") or 0) - (float(plan.get("tds_amount") or 0) if not plan.get("gross_up") else 0)
        rows.append({"company": e.company, "vendor": p.get("vendor", ""), "ref": p.get("ref", ""), "date": p.get("date", ""),
                     "amount": round(payable, 2), "item": p.get("item"), "pending": True})
    terms: dict = {}
    def terms_for(c: str):          # one look-up per company, not one per bill
        if c not in terms:
            terms[c] = credit_terms.get_terms(db, c)
        return terms[c]
    unpaid_bills.add_due(rows, terms_for, today)
    return rows, as_of


def _bill_fields(b: Dict[str, Any], company: str, balance: float, te: Any) -> Dict[str, Any]:
    orig = float(b.get("original_amount") or balance)
    return {
        "company": company, "vendor": b.get("vendor") or "", "ref": str(b.get("ref") or ""), "date": b.get("date") or "", "amount": balance,
        "original_amount": orig, "item": b.get("item") or "Goods/Services", "group": b.get("group") or "Fixed Assets",
        "partially_paid": orig > balance + 0.004, "pending": bool(b.get("pending")), "is_opening": bool(b.get("is_opening")),
        "voucher_no": str(b.get("voucher_no")) if b.get("voucher_no") and not b.get("pending") else None,
        "gross_amount": te.gross_amount if te else None, "tds_amount": te.tds_amount if te else None,
        "tds_section": te.section_label if te else None, "tds_outcome": te.outcome if te else None, "gst_amount": te.gst_amount if te else None,
    }


def build(db: Session, company: str, *, kind: str = "all", due: str = "", today: Optional[str] = None, supplier: str = "") -> Dict[str, Any]:
    today = today or date.today().isoformat()
    items: List[Dict[str, Any]] = []
    as_of: Optional[str] = None
    supplier = (supplier or "").strip()
    pick = supplier.lower()
    names: Dict[str, str] = {}          # every supplier of this view (lower case -> name): the drop-down of the screen

    if kind in ("all", "suppliers"):
        bills, as_of = _bills(db, company, today)
        tds_map = tds_register.by_bills(db, {company})
        for b in bills:
            amt = round(float(b.get("amount") or 0), 2)
            if amt <= 0.004:
                continue
            if kind == "suppliers":
                names.setdefault(str(b.get("vendor") or "").strip().lower(), str(b.get("vendor") or "").strip())
            if pick and str(b.get("vendor") or "").strip().lower() != pick:
                continue
            days = b.get("days_to_due")
            items.append({
                "id": f"bill|{b.get('vendor')}|{b.get('ref')}", "kind": "bill", "party": b.get("vendor") or "", "what": f"Bill {b.get('ref') or ''}".strip(),
                "ref": b.get("ref") or "", "date": supplier_report.iso(b.get("date")), "due_date": supplier_report.iso(b.get("due_date")) or "",
                "days_to_due": days, "overdue_days": b.get("overdue_days"), "status": _status(days), "amount": amt, "pending": bool(b.get("pending")),
                # what Edit / Delete / the attachments need (same as the old Unpaid Bills screen)
                "bill": _bill_fields(b, company, amt, tds_map.get((company.strip().lower(), str(b.get("ref") or "").strip().lower(),
                                                                   str(b.get("vendor") or "").strip().lower()))),
            })

    if kind in ("all", "government"):
        deposits = _deposits(db, company)
        months: Dict[str, float] = {}
        who: Dict[str, Dict[str, Dict[str, Any]]] = {}     # month -> supplier -> what that supplier's TDS is made of
        for e in db.query(TdsEntry).filter(TdsEntry.company == company, TdsEntry.status.in_(("posted", "pending")),
                                           TdsEntry.outcome == "DEDUCTED").all():
            if (e.tds_amount or 0) > 0:
                if kind == "government":
                    names.setdefault((e.supplier or "").strip().lower(), (e.supplier or "").strip())
                if pick and (e.supplier or "").strip().lower() != pick:
                    continue
                m = e.bill_date[:7]
                months[m] = months.get(m, 0.0) + float(e.tds_amount)
                row = who.setdefault(m, {}).setdefault((e.supplier or "").strip().lower(), {"supplier": (e.supplier or "").strip(), "pan": e.pan or "", "bills": 0, "tds": 0.0, "base": 0.0, "refs": []})
                row["bills"] += 1
                row["tds"] = round(row["tds"] + float(e.tds_amount), 2)
                row["base"] = round(row["base"] + float(e.base_amount or 0), 2)
                if e.invoice_no:
                    row["refs"].append(e.invoice_no)
                if e.pan and not row["pan"]:
                    row["pan"] = e.pan
        for m, amt in sorted(months.items()):
            dd = tds_due_date(m)
            days = (date.fromisoformat(dd) - date.fromisoformat(today)).days
            whole, by_sup = deposits.get(m, (None, {}))
            sups = sorted(who.get(m, {}).values(), key=lambda r: (-r["tds"], r["supplier"].lower()))
            for r in sups:                                    # each supplier's TDS can be paid on its own challan
                dep = by_sup.get(r["supplier"].lower()) or whole
                r.update({"paid": bool(dep), "challan_no": dep.challan_no if dep else None, "paid_on": dep.paid_on if dep else None,
                          "tally_ref": dep.tally_ref if dep else None})
            is_paid = bool(whole) or (bool(sups) and all(r["paid"] for r in sups))
            left = round(sum(r["tds"] for r in sups if not r["paid"]), 2)
            one = whole or (next(iter(by_sup.values())) if len(by_sup) == 1 and is_paid else None)
            items.append({
                "id": f"tds|{m}", "kind": "tds", "party": "Government", "what": f"TDS deducted in {date(int(m[:4]), int(m[5:7]), 1):%b %Y}",
                "ref": m, "date": f"{m}-01", "due_date": dd, "days_to_due": days, "overdue_days": -days if days < 0 else None,
                # still to pay (part of the month may already be paid supplier by supplier); the full month when it is all paid
                "status": _status(days, is_paid), "amount": round(amt, 2) if is_paid else left, "total_tds": round(amt, 2),
                "pending": False, "paid": is_paid, "suppliers": sups,
                "challan_no": one.challan_no if one else None, "paid_on": one.paid_on if one else None,
                "tally_ref": one.tally_ref if one else None,
            })

    if due == "late":
        items = [i for i in items if i["status"] == "late"]
    elif due == "week":
        items = [i for i in items if i["status"] == "week"]
    items.sort(key=lambda i: (i["status"] == "paid", i["due_date"] or "9999", i["party"].lower()))

    def tot(pred) -> float:
        return round(sum(i["amount"] for i in items if i["status"] != "paid" and pred(i)), 2)

    return {
        "company": company, "today": today, "as_of": as_of, "items": items, "supplier": supplier,
        "vendors": sorted(names.values(), key=str.lower),
        "totals": {
            "total": tot(lambda i: True), "late": tot(lambda i: i["status"] == "late"), "week": tot(lambda i: i["status"] == "week"),
            "later": tot(lambda i: i["status"] == "later"), "suppliers": tot(lambda i: i["kind"] == "bill"),
            "government": tot(lambda i: i["kind"] == "tds"),
            "count": sum(1 for i in items if i["status"] != "paid"), "late_count": sum(1 for i in items if i["status"] == "late"),
        },
    }


def _deposits(db: Session, company: str) -> Dict[str, Any]:
    """month -> (whole-month payment or None, {supplier (lower case): that supplier's payment})."""
    out: Dict[str, Any] = {}
    for d in db.query(TdsDeposit).filter(TdsDeposit.company == company).order_by(TdsDeposit.id).all():
        whole, by_sup = out.get(d.month, (None, {}))
        if (d.supplier or "").strip():
            by_sup[d.supplier.strip().lower()] = d
        else:
            whole = whole or d
        out[d.month] = (whole, by_sup)
    return out


def tds_month(db: Session, company: str, month: str, supplier: Optional[str] = None) -> Dict[str, Any]:
    """What paying the TDS of one month means: one line per TDS Payable ledger (section), the bills behind it, and
    whether some of the month's bills are still waiting in Pending (they are not in Tally yet, so cannot be paid from it).
    With `supplier`, only that supplier's TDS. Without it, the suppliers not paid yet (some may have been paid one by one)."""
    lines: Dict[str, Dict[str, Any]] = {}
    pending = 0
    pick = (supplier or "").strip().lower()
    whole, by_sup = _deposits(db, company).get(month, (None, {}))
    paid_sups = []
    for e in db.query(TdsEntry).filter(TdsEntry.company == company, TdsEntry.outcome == "DEDUCTED",
                                       TdsEntry.status.in_(("posted", "pending"))).all():
        if (e.bill_date or "")[:7] != month or (e.tds_amount or 0) <= 0:
            continue
        who = (e.supplier or "").strip().lower()
        if pick and who != pick:
            continue
        if not pick and who in by_sup:                  # already paid on its own challan
            paid_sups.append(by_sup[who])
            continue
        if e.status == "pending":
            pending += 1
            continue
        ledger = (e.tds_ledger or "").strip() or f"TDS Payable - {e.section_label}"
        row = lines.setdefault(ledger, {"ledger": ledger, "section": e.section_label, "amount": 0.0, "bills": 0, "suppliers": set()})
        row["amount"] = round(row["amount"] + float(e.tds_amount), 2)
        row["bills"] += 1
        row["suppliers"].add((e.supplier or "").strip())
    dep = whole or (by_sup.get(pick) if pick else None) or (paid_sups[0] if not lines and not pending and paid_sups else None)
    out = sorted(({**r, "suppliers": sorted(r["suppliers"])} for r in lines.values()), key=lambda r: -r["amount"])
    return {"company": company, "month": month, "supplier": (supplier or "").strip() or None, "due_date": tds_due_date(month), "lines": out,
            "total": round(sum(r["amount"] for r in out), 2), "pending": pending,
            "paid": bool(dep), "challan_no": dep.challan_no if dep else None, "paid_on": dep.paid_on if dep else None,
            "by_supplier": bool(not whole and not pick and paid_sups and not lines and not pending),   # paid one supplier at a time
            "bank_account": dep.bank_account if dep else None, "posted_to_tally": bool(dep and dep.challan_no is not None and dep.amount)}


def pay_tds(db: Session, company: str, month: str, bank: str, paid_on: str, challan_no: str, user: Any,
            supplier: Optional[str] = None) -> Dict[str, Any]:
    """Post the TDS payment to Tally from `bank` and mark it paid with the challan details: the whole month, or with
    `supplier` only that supplier's TDS (one challan per supplier)."""
    from fastapi import HTTPException
    from backend.app.services import tally_gateway
    supplier = (supplier or "").strip() or None
    info = tds_month(db, company, month, supplier)
    whose = f" for {supplier}" if supplier else ""
    if info["paid"]:
        if info.get("by_supplier"):
            raise HTTPException(409, f"The TDS of {month} is already paid, supplier by supplier, each on its own challan.")
        raise HTTPException(409, f"The TDS of {month}{whose} is already marked paid" + (f" (challan {info['challan_no']})." if info["challan_no"] else ". Untick it first if that was a mistake."))
    if info["pending"]:
        raise HTTPException(409, f"{info['pending']} bill(s) of {month}{whose} with TDS are still waiting in Pending. Post them to Tally first, then pay.")
    if not info["lines"]:
        raise HTTPException(422, f"There is no TDS recorded for {month}{whose}.")
    if not (bank or "").strip():
        raise HTTPException(422, "Choose the bank the challan was paid from.")
    if not challan_no.strip() or len(challan_no.strip()) < 5:
        raise HTTPException(422, "Type the challan number (CIN, or BSR code and challan serial) from the challan.")
    label = f"{date(int(month[:4]), int(month[5:7]), 1):%b %Y}"
    ok, msg, res = tally_gateway.pay_tds_challan_transaction(company, paid_on, bank.strip(), [(r["ledger"], r["amount"]) for r in info["lines"]],
                                                            challan_no.strip(), label + (f" ({supplier})" if supplier else ""), user.username, user.role)
    if not ok:
        raise HTTPException(400, msg)
    db.add(TdsDeposit(company=company, month=month, paid_by=user.username, challan_no=challan_no.strip(), bank_account=bank.strip(),
                      paid_on=paid_on, amount=info["total"], supplier=supplier, tally_ref=str(res.get("last_vch_id") or "") or None))
    db.commit()
    return {"ok": True, "message": f"TDS of {label}{whose} ({info['total']:,.2f}) posted to Tally from {bank} and marked paid.", **tds_month(db, company, month, supplier)}


def set_tds_paid(db: Session, company: str, month: str, paid: bool, user: str, supplier: Optional[str] = None,
                 role: str = "", reason: str = "") -> None:
    """Tick (or untick) TDS as paid: the whole month, or one supplier's part of it. Unticking the month clears every tick of it.
    This only changes TallyFlow's mark; a payment already posted to Tally stays there."""
    supplier = (supplier or "").strip() or None
    q = db.query(TdsDeposit).filter(TdsDeposit.company == company, TdsDeposit.month == month)
    if supplier:
        rows = [r for r in q.all() if (r.supplier or "").strip().lower() == supplier.lower()]
    else:
        rows = q.all() if not paid else [r for r in q.all() if not (r.supplier or "").strip()]
    if paid and not rows:
        db.add(TdsDeposit(company=company, month=month, paid_by=user, supplier=supplier))
    elif not paid:
        lost = [{"supplier": r.supplier, "challan_no": r.challan_no, "bank": r.bank_account, "paid_on": r.paid_on,
                 "amount": r.amount, "tally_ref": r.tally_ref} for r in rows if r.challan_no or r.tally_ref]
        for r in rows:
            db.delete(r)
        if lost:                                          # the challan details are gone from TallyFlow: keep a record of them
            from src.audit_service import log_activity
            who = f" ({supplier})" if supplier else ""
            log_activity(username=user, role=role, action="TDS_MARKED_NOT_PAID", company=company, target_ref=month,
                         old_values={"payments": lost}, new_values={"reason": reason} if reason else None,
                         diff_summary=f"TDS of {month}{who} marked not paid; removed challan "
                                      + ", ".join(str(x["challan_no"] or "-") for x in lost)
                                      + ". Any payment voucher in Tally is still there." + (f" Reason: {reason}" if reason else ""))
    db.commit()


STATUS_TEXT = {"late": "Late", "week": "Due this week", "later": "Later", "paid": "Paid"}


def to_xlsx(rep: Dict[str, Any]) -> bytes:
    from backend.app.services import excel_export as xl
    rows = [[xl.dmy(i["due_date"]), "Government" if i["kind"] == "tds" else "Supplier", i["party"], i["what"],
             STATUS_TEXT.get(i["status"], ""), i["overdue_days"] or "", i["amount"]] for i in rep["items"]]
    t = rep["totals"]
    rows.append(["Total", "", "", "", "", "", t["total"]])
    note = f"As of {xl.dmy(rep['today'])}" + (f" (Tally offline: copy of {rep['as_of']})" if rep.get("as_of") else "")
    sheets = [("To pay", ["Due date", "Type", "Pay to", "For", "Status", "Days late", "Amount"], rows, [7], [12, 12, 28, 28, 16, 10, 14])]
    tds_rows = [[xl.dmy(i["due_date"]), i["what"], r["supplier"], r["pan"] or "none", r["bills"], r["base"], r["tds"], ", ".join(r["refs"])]
                for i in rep["items"] if i["kind"] == "tds" for r in i.get("suppliers", [])]
    if tds_rows:
        sheets.append(("TDS by supplier", ["Due date", "Month", "Supplier", "PAN", "Bills", "Amount before GST", "TDS", "Bill numbers"],
                       tds_rows, [6, 7], [12, 24, 28, 14, 8, 18, 14, 40]))
    return xl.workbook([f"What to pay - {rep['company']}", note, "TDS due dates are the usual ones (7th of the next month; 30 April for March). Confirm with your CA."], sheets)
