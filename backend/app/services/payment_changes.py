"""Change or delete a supplier payment already in Tally (the Suppliers side of customer_changes' receipts).

Everything is decided on a fresh read of Tally and a voucher is only ever touched by its MasterID:
  * a payment can be deleted (the bill it settled is open again);
  * a plain payment (one bank / cash ledger, against one bill, no TDS / advance part) can be edited:
    date, amount, mode, bank and UTR / cheque number. The supplier and the bill stay;
  * an edit is "delete the old voucher, post the new one" inside one Tally write; if Tally rejects the
    new voucher the original is posted back, so a failed edit never loses the payment.
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status

from backend.app.services import tally_gateway
from backend.app.services.customer_changes import _409, _log, delete_voucher
from backend.app.services.statement_matching import match_bills_and_payments
from backend.app.services.supplier_report import iso

MODES = {"Cash": "Cash", "UPI": "UPI", "Cheque": "Bank Cheque", "Net Banking": "Net Banking (NEFT)", "NEFT/RTGS": "Net Banking (NEFT)"}
TALLY_MODE = {"Cash": "Cash", "UPI": "UPI", "Bank Cheque": "Cheque", "Net Banking (NEFT)": "Net Banking"}


def resolve_vendor(company: str, name: str) -> str:
    m = tally_gateway.fetch_masters(company)
    hit = next((v for v in m.get("vendors") or [] if v.strip().lower() == (name or "").strip().lower()), None)
    if not hit:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"'{name}' is not a supplier in {company}.")
    return hit


def fresh_transactions(company: str, vendor: str) -> List[Dict[str, Any]]:
    tally_gateway.forget_company_reads(company)
    tally_gateway.clear_read_cache()
    return list(tally_gateway.fetch_supplier_transactions(company, [vendor]).get(vendor, []))


def split(txs: List[Dict[str, Any]]):
    bills = [t for t in txs if float(t.get("bill_amount") or 0) > 0]
    pays = [t for t in txs if float(t.get("bill_amount") or 0) <= 0 and float(t.get("paid_amount") or 0) > 0]
    return bills, pays


def can_delete(raw: Optional[Dict[str, Any]]) -> bool:
    return bool(raw) and str(raw.get("type") or "").strip().lower() == "payment" and not raw.get("is_note") \
        and bool(str(raw.get("master_id") or "").strip()) and not raw.get("is_opening")


def shape(raw: Optional[Dict[str, Any]], vendor: str) -> Optional[Dict[str, Any]]:
    """For a plain payment (one bank / cash ledger credited, the supplier debited, at most one bill):
    {"account", "amount", "bill_ref"}; None when it has more lines than Pay Bill can rebuild (TDS, advance part ...)."""
    if not can_delete(raw):
        return None
    lines = [(n, a) for n, a in raw.get("ledger_amounts") or [] if n.strip().lower() != vendor.strip().lower()]
    credits = [(n, a) for n, a in lines if a > 0]
    allocs = raw.get("allocations") or []
    if len(credits) != 1 or len(lines) != 1 or len(allocs) > 1:
        return None
    ref = ""
    if allocs:
        if str(allocs[0].get("type") or "").lower() != "agst ref":
            return None                                   # an advance: delete it, do not edit it
        ref = str(allocs[0].get("name") or "")
    return {"account": credits[0][0], "amount": round(credits[0][1], 2), "bill_ref": ref}


def prefill(raw: Dict[str, Any], shp: Dict[str, Any], cash_names: set) -> Dict[str, Any]:
    """Mode, bank, UTR / cheque number and cheque date of a payment, for the edit form (read from the voucher and its narration)."""
    narr = raw.get("narration") or ""
    m = re.search(r"\((Cash|UPI|Cheque|Net Banking|NEFT/RTGS)\)", narr)
    mode = MODES.get(m.group(1) if m else "", "")
    if shp["account"].strip().lower() in cash_names:
        mode = "Cash"
    ref = re.search(r"Ref/Inst No:\s*(\S+)", narr)
    dated = re.search(r"dated (\d{8})", narr)
    return {"account": "" if mode == "Cash" else shp["account"], "mode": mode or "Net Banking (NEFT)",
            "instrument_ref": ref.group(1) if ref else str(raw.get("reference") or "").strip(),
            "instrument_date": iso(dated.group(1)) if dated else "", "against": shp["bill_ref"]}


def find_payment(company: str, vendor: str, master_id: str, action: str):
    """(the Tally voucher, all of the supplier's vouchers) for a payment that may be changed; raises 404 / 409 otherwise."""
    txs = fresh_transactions(company, vendor)
    _bills, pays = split(txs)
    raw = next((p for p in pays if str(p.get("master_id") or "").strip() == str(master_id).strip()), None)
    if raw is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This payment is no longer in Tally for this supplier (already changed or deleted).")
    if not can_delete(raw):
        raise _409(f"This is a {raw.get('type') or 'voucher'}, not a payment, so it cannot be {action} here.")
    return raw, txs


def bill_due(txs: List[Dict[str, Any]], bill_ref: str, old_mid: str) -> Optional[float]:
    """What is left to pay on the bill if this payment were not there; None when the bill cannot be found."""
    bills, pays = split(txs)
    others = [p for p in pays if str(p.get("master_id") or "") != old_mid]
    matched, _adv = match_bills_and_payments(bills, others)
    want = bill_ref.strip().lower()
    hit = next((b for b in matched if str(b.bill_ref or "").strip().lower() == want), None)
    return None if hit is None else round(float(hit.balance_amount), 2)


def _restore_fn(company: str, vendor: str, raw: Dict[str, Any], shp: Dict[str, Any], old: Dict[str, Any]):
    def _restore() -> Dict[str, Any]:
        from src.tally_service import post_single_payment
        return post_single_payment(company, raw.get("date") or "", vendor, shp["amount"], TALLY_MODE.get(old["mode"], "Net Banking"),
                                   shp["account"], cheque_no=old["instrument_ref"], cheque_date_str=old["instrument_date"] or "",
                                   narration=raw.get("narration") or "", linked_bill_ref=shp["bill_ref"],
                                   host=tally_gateway._tally_host(), port=tally_gateway._tally_port())
    return _restore


# ----------------------------------------------------------------------------- orchestration (used by the routes)

def delete_payment(db: Any, user: Any, company: str, vendor: str, master_id: str, reason: str) -> Dict[str, Any]:
    from backend.app.services import customer_posting as cp, voucher_folders
    cp.company_open(company)
    vendor = resolve_vendor(company, vendor)
    raw, _txs = find_payment(company, vendor, master_id, "deleted")
    tally_gateway.execute_tally_write(lambda: delete_voucher(company, raw, "Payment"))
    tally_gateway.clear_read_cache()
    tally_gateway.forget_company_reads(company)
    shp = shape(raw, vendor)
    bill = (shp or {}).get("bill_ref") or ", ".join(str(a.get("name")) for a in raw.get("allocations") or [] if a.get("name")) or ""
    voucher_folders.mark_deleted_by_vch(db, company, "payment", str(raw.get("voucher_no") or ""))
    amt = float(raw.get("paid_amount") or 0)
    _log(user, "PAYMENT_DELETED", company, bill or str(raw.get("voucher_no") or ""),
         {"vendor": vendor, "voucher_no": raw.get("voucher_no"), "amount": amt, "date": raw.get("date"), "against": bill,
          "narration": raw.get("narration"), "reason": reason or ""},
         f"Deleted payment {raw.get('voucher_no')} of Rs. {amt:,.2f} to {vendor} ({reason or 'no reason given'})")
    return {"success": True, "message": f"Payment of Rs. {amt:,.2f} deleted." + ((f" Bills {bill} are unpaid again." if len(raw.get("allocations") or []) > 1 else f" Bill {bill} is unpaid again.") if bill else "")}


def edit_payment(db: Any, user: Any, req: Any) -> Dict[str, Any]:
    from backend.app.routers.payments import validate_instrument
    from backend.app.services import cash_limit, customer_posting as cp, voucher_folders
    from src.tally_service import post_single_payment

    cp.company_open(req.company)
    vendor = resolve_vendor(req.company, req.vendor)
    raw, txs = find_payment(req.company, vendor, req.master_id, "changed")
    shp = shape(raw, vendor)
    if shp is None or not shp["bill_ref"]:
        raise _409("This payment covers several bills, or has TDS or an advance part, so it cannot be edited here. Delete it and pay the bill again.")
    if " ".join(req.vendor.split()).lower() != vendor.lower():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "The supplier of a payment cannot be changed.")
    if req.amount <= 0:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Amount must be more than zero.")
    inst_ref = validate_instrument(SimpleNamespace(payment_mode=req.payment_mode, instrument_ref=req.instrument_ref,
                                                   bank_account=req.bank_account))
    due = bill_due(txs, shp["bill_ref"], str(raw.get("master_id") or ""))
    if due is not None and req.amount > due + 0.004:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            f"Bill #{shp['bill_ref']} has only Rs. {due:,.2f} to pay. A payment above the bill (an advance) is not allowed.")

    cash_names = {c.strip().lower() for c in tally_gateway.fetch_masters(req.company).get("cash") or []} | {"cash"}
    old = {"vendor": vendor, "voucher_no": raw.get("voucher_no"), "amount": shp["amount"], "date": raw.get("date"),
           "account": shp["account"], "against": shp["bill_ref"], **{k: v for k, v in prefill(raw, shp, cash_names).items() if k != "account"}}
    if req.payment_mode == "Cash":   # the old payment is going away: do not count it in the day's cash
        was_cash_today = old["mode"] == "Cash" and iso(raw.get("date")) == iso(req.payment_date)
        cash_limit.check_payment(db, company=req.company, supplier=vendor, date=req.payment_date, amount=req.amount, user=user,
                                 confirm_day_notice=req.confirm_over_limit, less=shp["amount"] if was_cash_today else 0.0)

    tag = voucher_folders.tag_for_vch(db, req.company, "payment", str(raw.get("voucher_no") or ""))
    mode = TALLY_MODE[req.payment_mode]
    account = "Cash" if mode == "Cash" else req.bank_account
    restore = _restore_fn(req.company, vendor, raw, shp, old)

    def _post() -> Dict[str, Any]:
        delete_voucher(req.company, raw, "Payment")
        out = post_single_payment(req.company, req.payment_date, vendor, req.amount, mode, account,
                                  cheque_no=inst_ref if mode != "Cash" else "", cheque_date_str=req.instrument_date or req.payment_date,
                                  linked_bill_ref=shp["bill_ref"], narration_tag=tag,
                                  host=tally_gateway._tally_host(), port=tally_gateway._tally_port())
        if not out.get("success"):
            back = restore()
            out["line_error"] = (out.get("line_error") or out.get("message") or "Tally rejected the payment.") + (
                " The original payment was put back unchanged." if back.get("success") else
                " WARNING: the original payment could NOT be put back; enter it again (see the audit log).")
        return out

    res = tally_gateway.execute_tally_write(_post)
    if not res.get("success"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, res.get("line_error") or "Tally rejected the payment.")
    tally_gateway.forget_company_reads(req.company)

    from backend.app.routers.payments import payment_details
    details = payment_details({"company": req.company, "payment_date": req.payment_date, "vendor": vendor, "ref": shp["bill_ref"],
                               "payment_mode": req.payment_mode, "bank_account": account, "instrument_ref": inst_ref,
                               "instrument_date": req.instrument_date, "amount": req.amount})
    rec = voucher_folders.record(db, tag=tag, company=req.company, kind="payment", details=details, user=user)
    from src.audit_service import log_activity
    try:
        log_activity(username=user.username, role=user.role, action="PAYMENT_EDITED", company=req.company, target_ref=shp["bill_ref"],
                     old_values={**old, "reason": req.reason or ""}, new_values=details, status="SUCCESS",
                     diff_summary=f"Edited payment to {vendor} against bill {shp['bill_ref']}: Rs. {shp['amount']:,.2f} on {iso(raw.get('date'))} "
                                  f"-> Rs. {req.amount:,.2f} on {iso(req.payment_date) or req.payment_date} ({req.payment_mode})"
                                  + (f" - {req.reason}" if req.reason else ""))
    except Exception:
        pass
    return {"success": True, "message": f"Payment of Rs. {req.amount:,.2f} to {vendor} changed.", "voucher_no": rec.vch_no}
