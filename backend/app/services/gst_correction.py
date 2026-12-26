"""GST correction for a bill whose GST was booked inside the item ledger (no Input CGST / SGST / IGST line in Tally).

The bill and its payment stay untouched; one Journal moves the GST to the Input GST ledgers:
    Dr Input CGST + Input SGST (or Input IGST)    Cr <the bill's item ledger>
dated the bill's date (so the input credit falls in that month), Reference = the bill number. Everything is checked on a
fresh read of Tally first, a bill is corrected only once, and a correction can be undone (deleted by its MasterID).
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from backend.app.models import AppSetting, GstPayment, TdsEntry, User
from backend.app.services import bill_gst, tally_gateway
from backend.app.services.gst_summary import gst_head
from backend.app.services.supplier_report import iso


def _key(s: Any) -> str:
    return " ".join(str(s or "").split()).lower()


def _registry(db: Session, company: str) -> Dict[str, Dict[str, Any]]:
    row = db.get(AppSetting, f"gst_fix|{_key(company)}")
    try:
        return json.loads(row.value) if row and row.value else {}
    except ValueError:
        return {}


def _save(db: Session, company: str, reg: Dict[str, Dict[str, Any]]) -> None:
    k = f"gst_fix|{_key(company)}"
    row = db.get(AppSetting, k)
    if row is None:
        db.add(AppSetting(key=k, value=json.dumps(reg)))
    else:
        row.value = json.dumps(reg)
    db.commit()


def _entry(db: Session, company: str, supplier: str, ref: str) -> Optional[TdsEntry]:
    rows = [e for e in db.query(TdsEntry).filter(TdsEntry.status == "posted").all()
            if _key(e.company) == _key(company) and _key(e.supplier) == _key(supplier) and _key(e.invoice_no) == _key(ref)]
    return rows[-1] if rows else None


def _bill(company: str, supplier: str, ref: str) -> Dict[str, Any]:
    """The bill in Tally (fresh read), with its item ledger line and how much of it is paid. 404 / 409 when it cannot be corrected."""
    tally_gateway.forget_company_reads(company)
    tally_gateway.clear_read_cache()
    names = [v for v in (tally_gateway.fetch_masters(company).get("vendors") or []) if _key(v) == _key(supplier)]
    if not names:
        raise HTTPException(404, f"'{supplier}' is not a supplier in {company} in Tally.")
    txs = (tally_gateway.fetch_supplier_transactions(company, names) or {}).get(names[0], [])
    bills = [t for t in txs if float(t.get("bill_amount") or 0) > 0
             and any(_key(r) == _key(ref) for r in [t.get("ref")] + [a.get("name") for a in t.get("allocations") or []] if r)]
    if not bills:
        raise HTTPException(404, f"Bill {ref} of {names[0]} is not in Tally (deleted?). Nothing to correct.")
    if len(bills) > 1:
        raise HTTPException(409, f"Tally has {len(bills)} bills {ref} of {names[0]}; correct it in Tally.")
    b = bills[0]
    lines = b.get("ledger_amounts") or []
    if any(gst_head(n) for n, _a in lines):
        raise HTTPException(409, f"Bill {ref} of {names[0]} already has GST lines in Tally. Nothing to correct.")
    debits = [(n, -a) for n, a in lines if a < 0 and _key(n) != _key(names[0]) and "tds" not in n.lower()]
    if not debits:
        raise HTTPException(409, f"Bill {ref} of {names[0]} has no item / expense line to take the GST from.")
    item, item_amt = max(debits, key=lambda x: x[1])
    paid = 0.0
    for t in txs:
        allocs = t.get("allocations") or []
        mine = [a for a in allocs if _key(a.get("name")) == _key(ref)]
        if mine:   # a payment for several bills counts only its share for this one
            paid += sum(float(a.get("amount") or 0) for a in mine) if len(allocs) > 1 else float(t.get("paid_amount") or 0)
    paid = round(paid, 2)
    return {"supplier": names[0], "ref": ref, "date": iso(b.get("date")), "voucher_no": b.get("voucher_no"), "master_id": b.get("master_id"),
            "type": b.get("type"), "total": round(float(b.get("bill_amount") or 0), 2), "item_ledger": item, "item_amount": round(item_amt, 2),
            "paid": paid}


def preview(db: Session, company: str, supplier: str, ref: str) -> Dict[str, Any]:
    reg = _registry(db, company)
    done = reg.get(f"{_key(supplier)}|{_key(ref)}")
    e = _entry(db, company, supplier, ref)
    gst = round(float(e.gst_amount or 0), 2) if e else 0.0
    kind = bill_gst.kind_of(json.loads(e.choice or "{}") if e else None) or "intra"
    if done:
        return {"done": done, "supplier": supplier, "ref": ref, "gst": gst}
    bill = _bill(company, supplier, ref)
    month = bill["date"][:7]
    paid_month = any(_key(p.company) == _key(company) and p.month == month for p in db.query(GstPayment).all())
    taxable = round(bill["item_amount"] - gst, 2)
    return {"done": None, "bill": bill, "gst": gst, "gst_kind": kind, "taxable": taxable,
            "rate": round(gst / taxable * 100, 2) if taxable > 0 else None, "gst_paid_for_month": paid_month, "date": bill["date"]}


def post(db: Session, user: User, company: str, supplier: str, ref: str, gst_kind: str, gst: float, date: Optional[str] = None) -> Dict[str, Any]:
    key = f"{_key(supplier)}|{_key(ref)}"
    reg = _registry(db, company)
    if key in reg:
        raise HTTPException(409, f"Bill {ref} of {supplier} was already corrected on {reg[key].get('at', '')[:10]} (Journal {reg[key].get('voucher_no') or ''}).")
    if gst_kind not in ("intra", "inter"):
        raise HTTPException(422, "Choose CGST + SGST (same state) or IGST (other state).")
    bill = _bill(company, supplier, ref)
    gst = round(float(gst or 0), 2)
    if gst <= 0 or gst >= bill["item_amount"]:
        raise HTTPException(422, f"The GST must be more than 0 and less than the item amount (Rs. {bill['item_amount']:,.2f}).")
    d = iso(date) or bill["date"]
    if d < bill["date"]:
        raise HTTPException(422, "The correction cannot be dated before the bill.")
    if any(_key(p.company) == _key(company) and p.month == d[:7] for p in db.query(GstPayment).all()):
        raise HTTPException(409, f"The GST of {d[:7]} is already paid from TallyFlow. Date the correction in a month that is not paid yet "
                                 "(the credit is then claimed in that month's return); ask your CA.")
    lines = bill_gst.lines(gst, gst_kind)
    taxable = round(bill["item_amount"] - gst, 2)

    def _call():
        from src.tally_service import post_gst_correction
        return post_gst_correction(company, d, bill["item_ledger"], lines, bill["ref"], bill["supplier"], taxable,
                                   host=tally_gateway._tally_host(), port=tally_gateway._tally_port())
    res = tally_gateway.execute_tally_write(_call)
    if not res.get("success"):
        raise HTTPException(400, f"Tally did not accept the GST correction: {res.get('message')}")
    tally_gateway.forget_company_reads(company)
    vch_no = None
    try:
        from src.tally_service import get_gst_vouchers
        vch_no = next((v["number"] for v in get_gst_vouchers(company, d, d, tally_gateway._tally_host(), tally_gateway._tally_port())
                       if v.get("master_id") == str(res.get("master_id"))), None)
    except Exception:  # noqa: BLE001 - the number is only for the message
        pass
    reg[key] = {"master_id": str(res.get("master_id") or ""), "voucher_no": vch_no, "date": d, "gst": gst, "gst_kind": gst_kind,
                "lines": res.get("lines"), "item_ledger": bill["item_ledger"], "by": user.username, "at": datetime.now().isoformat(timespec="seconds")}
    _save(db, company, reg)
    _audit(user, "GST_CORRECTION_POSTED", company, ref,
           f"GST correction for bill {ref} of {bill['supplier']}: Rs. {gst:,.2f} moved from {bill['item_ledger']} to "
           + " + ".join(f"{n} {a:,.2f}" for n, a in res.get("lines") or []) + f" (Journal {vch_no or '?'}, {d})", new=reg[key])
    return {"success": True, "message": f"GST Rs. {gst:,.2f} of bill {ref} moved to Input GST (Journal {vch_no or 'posted'}, dated {d}).", **reg[key]}


def undo(db: Session, user: User, company: str, supplier: str, ref: str, reason: str = "") -> Dict[str, Any]:
    key = f"{_key(supplier)}|{_key(ref)}"
    reg = _registry(db, company)
    done = reg.get(key)
    if not done:
        raise HTTPException(404, f"No GST correction of bill {ref} of {supplier} was made from TallyFlow.")
    from backend.app.services.customer_changes import delete_voucher
    raw = {"date": (done.get("date") or "").replace("-", ""), "voucher_no": done.get("voucher_no") or "", "master_id": done.get("master_id")}
    tally_gateway.execute_tally_write(lambda: delete_voucher(company, raw, "Journal"))
    tally_gateway.forget_company_reads(company)
    reg.pop(key, None)
    _save(db, company, reg)
    _audit(user, "GST_CORRECTION_UNDONE", company, ref, f"GST correction of bill {ref} of {supplier} deleted (Journal {done.get('voucher_no') or ''})"
           + (f": {reason}" if reason else ""), old=done)
    return {"success": True, "message": f"GST correction of bill {ref} deleted from Tally."}


def _audit(user: User, action: str, company: str, ref: str, summary: str, old: Any = None, new: Any = None) -> None:
    from src.audit_service import log_activity
    try:
        log_activity(username=user.username, role=user.role, action=action, company=company, target_ref=ref,
                     old_values=old, new_values=new, diff_summary=summary, status="SUCCESS")
    except Exception:
        pass
