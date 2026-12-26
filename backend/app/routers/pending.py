"""Bills and payments saved while Tally Prime was offline (Pending screen)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from backend.app.db import get_db
from backend.app.deps import get_current_active_user, require_permission, verify_company_scope
from backend.app.models import PendingEntry, User
from backend.app.schemas import BillCreateRequest, PaymentRequest
from backend.app.services import customer_posting as cp, pending_queue, tds_register

router = APIRouter(prefix="/api/pending", tags=["Saved while Tally offline"])

_PERMISSION = {"bill": "add_bill", "payment": "pay_bill", "invoice": "add_invoice", "receipt": "receive_payment"}


class PostRequest(BaseModel):
    ids: Optional[List[str]] = None  # omit: post everything waiting


def _check_permission(entry: PendingEntry, user: User) -> None:
    require_permission(_PERMISSION[entry.kind])(user)
    verify_company_scope(entry.company, user)


@router.get("/summary")
def get_summary(current_user: User = Depends(require_permission("pending")), db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Counts for the badge/banner: waiting, failed, and whether Tally is reachable now."""
    return pending_queue.summary(db, current_user)


@router.get("")
def list_entries(
    show: str = Query("open", pattern="^(open|posted|cancelled|all)$"),
    current_user: User = Depends(require_permission("pending")),
    db: Session = Depends(get_db),
) -> List[Dict[str, Any]]:
    """Saved entries, in the order they will be posted (bills first, oldest first)."""
    q = pending_queue.visible_query(db, current_user)
    if show == "open":
        q = q.filter(PendingEntry.status.in_(pending_queue.OPEN_STATUSES))
        entries = pending_queue.post_order(q.all())
    else:
        if show != "all":
            q = q.filter(PendingEntry.status == show)
        entries = q.order_by(PendingEntry.created_at.desc()).limit(500).all()
    return [pending_queue.to_dict(e) for e in entries]


@router.post("/post")
def post_entries(
    req: PostRequest,
    current_user: User = Depends(require_permission("pending")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Post waiting entries to Tally Prime now (all of them, or the given ids)."""
    for entry in pending_queue.visible_query(db, current_user).filter(
            PendingEntry.status.in_(pending_queue.OPEN_STATUSES)).all():
        if not req.ids or entry.id in req.ids:
            _check_permission(entry, current_user)
    result = pending_queue.post_all(db, current_user, req.ids)
    if result["stopped_offline"] and not result["posted"] and not result["failed"]:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Tally Prime is still offline. Your entries are safe and will be posted when it is back.",
        )
    return result


@router.put("/{entry_id}")
def edit_entry(
    entry_id: str,
    payload: Dict[str, Any],
    current_user: User = Depends(require_permission("pending")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Change a waiting (or failed) entry before it is posted. Same checks as Add Bill / Pay Bill."""
    entry = pending_queue.get_visible(db, current_user, entry_id)
    _check_permission(entry, current_user)
    model = {"bill": BillCreateRequest, "payment": PaymentRequest, "invoice": cp.InvoiceRequest, "receipt": cp.ReceiptRequest}[entry.kind]
    old_payload = pending_queue.payload_of(entry)
    if entry.kind in ("invoice", "receipt"):
        payload = {**old_payload, **payload}                               # a field that is not sent keeps its value
        if entry.kind == "invoice":
            payload["invoice_no"] = " ".join(str(payload.get("invoice_no") or old_payload.get("invoice_no") or "").split())
            other = pending_queue.waiting_invoice(db, entry.company, payload["invoice_no"])
            if other is not None and other.id != entry.id:
                raise HTTPException(status.HTTP_409_CONFLICT, f"Invoice {payload['invoice_no']} is already saved and waiting (see Pending).")
        else:
            payload["customer"], payload["invoice_ref"] = old_payload.get("customer"), old_payload.get("invoice_ref", "")  # who and which invoice stay
    if entry.kind == "bill":
        # This screen has no TDS fields: keep the bill's TDS choice and GST, and re-calculate TDS on the new amount below.
        payload = {**{k: old_payload[k] for k in ("tds", "gst_amount", "gst_kind", "party_gstin") if old_payload.get(k) is not None and k not in payload}, **payload}
    try:
        clean = model(**{**payload, "company": entry.company}).model_dump()
    except ValidationError as exc:
        first = exc.errors()[0]
        field = ".".join(str(x) for x in first.get("loc", []))
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"{field}: {first.get('msg')}")
    old_tds_entries = tds_register.for_pending(db, entry.id) if entry.kind == "bill" else []
    new_dec = None
    if entry.kind == "bill" and (clean.get("tds") is not None or old_tds_entries):  # bills saved before TDS was switched on stay as they are
        new_dec = tds_register.decision_for_bill(db, entry.company, clean["vendor"], clean["date"], clean["amount"],
                                                 clean.get("gst_amount"), clean.get("tds"), exclude_ids=[e.id for e in old_tds_entries])
        if new_dec:
            clean.update(tds_register.queue_fields(new_dec))
    if entry.kind == "invoice":
        cp.check_invoice_offline(cp.InvoiceRequest(**clean))
    if entry.kind == "receipt":
        cp.check_receipt_offline(db, cp.ReceiptRequest(**clean))
    if entry.kind == "payment":
        from backend.app.routers.payments import require_open_bill, validate_instrument
        from backend.app.services import cash_limit
        validate_instrument(PaymentRequest(**clean))
        require_open_bill(db, PaymentRequest(**clean))
        if clean.get("payment_mode") == "Cash":
            err = cash_limit.single_limit_error(cash_limit.get_rule(db), clean.get("amount") or 0)
            if err:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=err)
    updated = pending_queue.update_entry(db, entry, clean, current_user)
    if entry.kind == "bill" and (new_dec or old_tds_entries):
        tds_register.void(db, old_tds_entries, current_user, "saved entry edited")
        if new_dec:
            tds_register.record(db, current_user, new_dec, bill_date=tds_register.parse_bill_date(clean["date"]), invoice_no=clean["ref"],
                                status="pending", voucher_tag=pending_queue.tag_of(updated), pending_id=updated.id,
                                supersedes=old_tds_entries[0].id if old_tds_entries else None)
    return pending_queue.to_dict(updated)


@router.delete("/{entry_id}")
def delete_entry(
    entry_id: str,
    current_user: User = Depends(require_permission("pending")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Delete a waiting entry so it is never posted (kept in the audit log)."""
    entry = pending_queue.get_visible(db, current_user, entry_id)
    _check_permission(entry, current_user)
    return pending_queue.to_dict(pending_queue.cancel_entry(db, entry, current_user))
