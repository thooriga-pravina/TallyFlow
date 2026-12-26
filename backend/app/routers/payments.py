"""Endpoints for Bill Settlement and Payment Recording with Smart Split overpayment allocation."""

from __future__ import annotations

import re
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from backend.app.db import get_db
from backend.app.models import User
from backend.app.schemas import PaymentDeleteRequest, PaymentEditRequest, PaymentRequest, PaymentResponse, SmartSplitInfo
from backend.app.deps import get_current_active_user, require_permission, verify_company_scope
from backend.app.services import attachments, cash_limit, pending_queue, tally_gateway, voucher_folders
from backend.app.services.tally_gateway import create_payment_transaction, is_tally_reachable

router = APIRouter(prefix="/api/payments", tags=["Payments"])


@router.get("/cash-status")
def cash_status(
    company: str = Query(...),
    vendor: str = Query(...),
    date: str = Query(...),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
) -> dict:
    """Cash rules and the cash already paid to this supplier on that day."""
    verify_company_scope(company, current_user)
    return cash_limit.status_for(db, company, vendor, date)


@router.get("/next-number")
def next_number(company: str = Query(...), date: str = Query(None), current_user: User = Depends(get_current_active_user),
                db: Session = Depends(get_db)) -> dict:
    """The Payment voucher number Tally is expected to give next (its automatic numbering; Tally sets the final number when it is saved)."""
    from datetime import date as _date
    verify_company_scope(company, current_user)
    d = _date.fromisoformat(date) if date else _date.today()
    y = d.year if d.month >= 4 else d.year - 1                    # Tally numbers restart each tax year (April to March)
    frm, to = f"{y}-04-01", f"{y + 1}-03-31"

    def _read():
        from src.tally_service import get_voucher_numbers
        return get_voucher_numbers(company, "Payment", frm, to, tally_gateway._tally_host(), tally_gateway._tally_port())
    try:
        nums = list(tally_gateway.execute_cached_read(f"next_vch|{company}|Payment|{frm}", _read, ttl=10.0))
    except Exception:  # noqa: BLE001 - offline / not open: no number to show
        return {"company": company, "vch_type": "Payment", "next": None, "expected": True}
    # Tally's "Auto Retain" numbering never gives a deleted voucher's number again, and Tally does not tell its counter:
    # the numbers of payments TallyFlow posted (also those deleted since) are counted too.
    from backend.app.models import VoucherRecord
    seen = [r.vch_no for r in db.query(VoucherRecord).filter(VoucherRecord.vch_type == "Payment").all()
            if (r.company or "").strip().lower() == company.strip().lower() and frm.replace("-", "") <= (r.vch_date or "") <= to.replace("-", "")]
    from src.tally_service import next_voucher_number
    return {"company": company, "vch_type": "Payment", "next": next_voucher_number(nums + [str(n or "") for n in seen]),
            "count": len(nums), "expected": True}


def validate_instrument(req: PaymentRequest) -> str:
    """Check UTR / cheque / bank fields for the payment mode. Returns the cleaned reference."""
    pmode = req.payment_mode
    inst_ref = (req.instrument_ref or "").strip()

    if pmode == "UPI":
        if not inst_ref:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="UPI Reference / UTR Number is mandatory",
            )
        if len(inst_ref) != 12 or not inst_ref.isalnum():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"UPI Reference must be exactly 12 alphanumeric characters (received {len(inst_ref)} chars: '{inst_ref}')",
            )

    elif pmode == "Net Banking (NEFT)":
        if not inst_ref:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Bank UTR / Transaction Reference is mandatory for NEFT/RTGS",
            )
        if len(inst_ref) < 8 or not re.match(r"^[A-Za-z0-9_-]+$", inst_ref):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"NEFT/RTGS Reference must be at least 8 alphanumeric characters (received {len(inst_ref)} chars)",
            )

    elif pmode == "Bank Cheque":
        if not inst_ref:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Cheque Number is mandatory for Cheque disbursements",
            )

    # Bank account is mandatory for non-cash disbursements
    if pmode != "Cash" and not req.bank_account:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Bank Account ledger selection is mandatory for {pmode}",
        )
    return inst_ref


def _same_ref(a: object, b: object) -> bool:
    n = lambda x: "".join(str(x or "").split()).lstrip("#").lower()  # noqa: E731
    return n(a) == n(b)


def require_open_bill(db: Session, req: PaymentRequest) -> None:
    """No advance payments: a payment is made against an unpaid bill, and never for more than is due on it.

    The bill is looked up among the unpaid bills read from Tally (or the last copy when Tally is offline) and
    among bills saved in Pending. When nothing can be read at all (offline, no copy) the payment is not blocked.
    """
    if not req.bills:
        _require_open(db, req, (req.ref or "").strip(), req.amount)
        return
    refs = ["".join(b.ref.split()).lstrip("#").lower() for b in req.bills]
    if len(set(refs)) != len(refs):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The same bill is chosen twice.")
    if sum(round(b.amount * 100) for b in req.bills) != round(req.amount * 100):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="The payment amount is not the total of the chosen bills.")
    for b in req.bills:
        _require_open(db, req, b.ref.strip(), b.amount)


def _require_open(db: Session, req: PaymentRequest, ref: str, amount: float) -> None:
    if not ref or ref == "On Account":
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="Choose the bill you are paying. Advance payments are not allowed.")
    due = None
    waiting = pending_queue.waiting_bill(db, req.company, ref, req.vendor)
    if waiting is not None:
        p = pending_queue.payload_of(waiting)
        due = float(p.get("amount") or 0) - float((p.get("tds_posting") or {}).get("tds_amount") or 0)
    else:
        try:
            bills, _ = tally_gateway.fetch_unpaid_bills_or_last_known([req.company])
        except Exception:  # noqa: BLE001 - cannot tell: do not block
            return
        if not bills and not is_tally_reachable():
            return
        mine = [b for b in bills if str(b.get("vendor") or "").strip().lower() == req.vendor.strip().lower() and _same_ref(b.get("ref"), ref)]
        if not mine:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                                detail=f"Bill #{ref} from {req.vendor} is not an unpaid bill in {req.company}. "
                                       "Advance payments are not allowed: pick an unpaid bill.")
        due = float(mine[0].get("amount") or 0)
    if due is not None and amount > due + 0.004:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail=f"Bill #{ref} has only Rs. {due:,.2f} to pay. A payment above the bill (an advance) is not allowed.")


@router.post("", response_model=PaymentResponse, status_code=status.HTTP_201_CREATED)
def record_payment(
    req: PaymentRequest,
    current_user: User = Depends(require_permission("pay_bill")),
    db: Session = Depends(get_db),
) -> PaymentResponse:
    """Record payment settlement with instrument validation and atomic Smart Split allocation.

    Saved and posted later (queued=true) when Tally Prime cannot be reached, or
    when the bill being paid was itself saved offline and is not in Tally yet.
    """
    verify_company_scope(req.company, current_user)

    # 1. Mandatory Banking Instrument Validation
    pmode = req.payment_mode
    inst_ref = validate_instrument(req)
    require_open_bill(db, req)

    # 2. Cash rules: one cash payment above the limit is refused (no exceptions);
    #    the day's cash to a supplier above the day limit needs the user's confirmation.
    notice = {"notice_confirmed": False}
    if pmode == "Cash":
        notice = cash_limit.check_payment(
            db, company=req.company, supplier=req.vendor, date=req.payment_date, amount=req.amount,
            user=current_user, confirm_day_notice=req.confirm_over_limit,
        )

    # Payment proofs (optional): the user's own uploads for this company
    atts = attachments.validate_ids(db, req.attachment_ids, req.company, current_user)
    link_ref = req.ref if req.ref and req.ref != "On Account" else f"{req.vendor} {req.payment_date}"
    refs = [b.ref.strip() for b in req.bills] or [req.ref]
    if req.bills:
        link_ref = refs[0]                                    # proofs are filed under the first of the bills

    # 3. Tally offline, or the bill is still waiting: save now, post later
    reason = None
    waiting = next((r for r in refs if pending_queue.waiting_bill(db, req.company, r)), None)
    if waiting:
        reason = f"bill #{waiting} is waiting to be posted"
    elif not is_tally_reachable():
        reason = "Tally Prime offline"
    if reason:
        entry = pending_queue.enqueue(db, "payment", req.model_dump(), current_user, reason)
        attachments.link(db, atts, kind="payment", ref=link_ref, vendor=req.vendor, user=current_user,
                         pending_id=entry.id)
        voucher_folders.record(db, tag=pending_queue.tag_of(entry), company=req.company, kind="payment",
                               details=payment_details(req.model_dump(), notice.get("notice_confirmed")),
                               user=current_user, atts=atts, posted=False, pending_id=entry.id)
        why = ("Tally Prime is offline" if reason == "Tally Prime offline"
               else f"Bill #{waiting} is not in Tally yet")
        return PaymentResponse(
            success=True,
            queued=True,
            pending_id=entry.id,
            message=f"{why}. The payment is saved and will be posted after it (see Pending).",
            smart_split=SmartSplitInfo(bill_amount_cleared=0.0, advance_amount=0.0),
        )

    # 4. Execute Payment via Tally Gateway
    tag = voucher_folders.new_tag()
    success, msg, split_meta = create_payment_transaction(
        narration_tag=tag,
        company=req.company,
        ref=req.ref,
        vendor=req.vendor,
        payment_mode=pmode,
        payment_date=req.payment_date,
        amount=req.amount,
        bank_account=req.bank_account,
        instrument_ref=inst_ref if pmode != "Cash" else None,
        username=current_user.username,
        role=current_user.role,
        instrument_date=req.instrument_date,
        debit_group=req.debit_group or "Sundry Creditors",
        extra_narration=attachments.narration_note(atts),
        bills=[b.model_dump() for b in req.bills],
    )

    if not success:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg)
    attachments.link(db, atts, kind="payment", ref=link_ref, vendor=req.vendor, user=current_user)
    details = payment_details(req.model_dump(), notice.get("notice_confirmed"), split_meta)
    rec = voucher_folders.record(db, tag=tag, company=req.company, kind="payment", details=details,
                                 user=current_user, atts=atts)

    smart_split = SmartSplitInfo(
        bill_amount_cleared=float(split_meta.get("bill_amount_cleared", req.amount)),
        advance_amount=float(split_meta.get("advance_amount", 0.0)),
        advance_ref=split_meta.get("advance_ref"),
    )

    return PaymentResponse(
        success=True,
        message=msg,
        voucher_no=rec.vch_no,
        vch_type=rec.vch_type,
        folder=voucher_folders.to_dict(rec)["full_path"],
        tally_id=tag,
        smart_split=smart_split,
    )


@router.put("")
def edit_payment(req: PaymentEditRequest, current_user: User = Depends(require_permission("pay_bill")),
                 db: Session = Depends(get_db)) -> dict:
    """Change a plain payment (date, amount, mode, bank, UTR / cheque). The supplier and the bill stay."""
    from backend.app.services import payment_changes
    verify_company_scope(req.company, current_user)
    return payment_changes.edit_payment(db, current_user, req)


@router.delete("")
def delete_payment(req: PaymentDeleteRequest, current_user: User = Depends(require_permission("pay_bill")),
                   db: Session = Depends(get_db)) -> dict:
    """Delete a payment in Tally (by its MasterID); the bill it paid is unpaid again."""
    from backend.app.services import payment_changes
    verify_company_scope(req.company, current_user)
    return payment_changes.delete_payment(db, current_user, req.company, req.vendor, req.master_id, req.reason)


def payment_details(p: dict, notice_confirmed: bool = False, split_meta: dict | None = None) -> dict:
    """What goes into payment_details.pdf."""
    split_meta = split_meta or {}
    cash = p.get("payment_mode") == "Cash"
    return {
        "company": p.get("company"), "date": p.get("payment_date"), "vendor": p.get("vendor"),
        "ref": p.get("ref") or "On Account", "mode": p.get("payment_mode"),
        "account": "Cash" if cash else p.get("bank_account"),
        "instrument_ref": None if cash else p.get("instrument_ref"),
        "instrument_date": p.get("instrument_date") if p.get("payment_mode") == "Bank Cheque" else None,
        "amount": float(p.get("amount") or 0),
        "cleared": split_meta.get("bill_cleared_amount", split_meta.get("bill_amount_cleared")),
        "advance": split_meta.get("advance_amount"),
        "cash_notice": "Confirmed by the user (cash above the day limit)" if notice_confirmed else None,
    }
