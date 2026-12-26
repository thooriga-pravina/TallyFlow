"""Contra (F4): money moving between the company's own cash and bank accounts.

    deposit  : Cash -> Bank         withdraw : Bank -> Cash         transfer : Bank -> another Bank

Each is one Contra voucher in Tally (Dr where the money goes, Cr where it came from). The bank side carries
the reference in its bank details, so bank reconciliation can match it.
"""

from __future__ import annotations

import uuid
from datetime import date as _date, datetime
from typing import Any, Dict, List, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.models import ContraEntry, User
from backend.app.services import tally_gateway
from src.audit_service import log_activity

TAG = "TF-CONTRA"
KINDS = {"deposit": ("cash", "bank", "Cash deposit"), "withdraw": ("bank", "cash", "Cash withdrawal"),
         "transfer": ("bank", "bank", "Bank transfer")}


class ContraRequest(BaseModel):
    company: str = Field(..., min_length=1)
    kind: Literal["deposit", "withdraw", "transfer"]
    date: str = Field(..., min_length=10, max_length=10)
    from_account: str = Field(..., min_length=1, max_length=120)
    to_account: str = Field(..., min_length=1, max_length=120)
    amount: float = Field(..., gt=0)
    reference: str = Field(default="", max_length=60)
    note: str = Field(default="", max_length=200)


class DeleteContraRequest(BaseModel):
    company: str = Field(..., min_length=1)
    reason: str = Field(default="", max_length=300)


def _err(msg: str, code: int = 422) -> HTTPException:
    return HTTPException(code, msg)


def _key(s: str) -> str:
    return " ".join((s or "").split()).lower()


def accounts(company: str) -> Dict[str, List[str]]:
    """The company's own money accounts as Tally has them."""
    m = tally_gateway.fetch_masters(company)
    return {"bank": list(m.get("bank_ledgers") or []), "cash": list(m.get("cash") or [])}


def _to_dict(r: ContraEntry) -> Dict[str, Any]:
    return {"id": r.id, "company": r.company, "kind": r.kind, "date": r.voucher_date, "from_account": r.from_account,
            "to_account": r.to_account, "amount": float(r.amount), "reference": r.reference or "", "note": r.note or "",
            "created_by": r.created_by, "created_at": r.created_at.isoformat() if r.created_at else "",
            "undone": r.undone_at is not None, "undone_by": r.undone_by, "undo_reason": r.undo_reason}


def list_recent(db: Session, company: str, kind: str) -> List[Dict[str, Any]]:
    rows = db.query(ContraEntry).filter(ContraEntry.kind == kind).order_by(ContraEntry.created_at.desc()).all()
    return [_to_dict(r) for r in rows if _key(r.company) == _key(company)][:50]


def post(db: Session, user: User, req: ContraRequest) -> Dict[str, Any]:
    try:
        _date.fromisoformat(req.date)
    except ValueError:
        raise _err("The date must be YYYY-MM-DD.")
    amount = round(float(req.amount), 2)
    if amount <= 0:
        raise _err("The amount must be more than 0.")
    tally_gateway.ensure_tally_online()
    books = tally_gateway.fetch_books_from(req.company)
    if books and req.date < books:
        raise _err(f"The books of {req.company} begin on {books}. Pick a date from then onwards.")

    have = accounts(req.company)
    from_type, to_type, label = KINDS[req.kind]

    def pick(name: str, kind: str, side: str) -> str:
        found = next((x for x in have[kind] if _key(x) == _key(name)), None)
        if not found:
            raise _err(f"{side} must be a {'bank account' if kind == 'bank' else 'cash account'} of {req.company}: '{name}' is not one.")
        return found

    source, target = pick(req.from_account, from_type, "From"), pick(req.to_account, to_type, "To")
    if _key(source) == _key(target):
        raise _err("From and To cannot be the same account.")
    reference, note = req.reference.strip(), " ".join(req.note.split())
    narration = f"{label}: {source} to {target}" + (f" - {note}" if note else "") + (f" (Ref {reference})" if reference else "")

    # the bank line carries the bank details: the bank paid into for a deposit, else the bank paying
    bank, direction, other = (target, "in", source) if req.kind == "deposit" else (source, "out", target)
    from src.tally_service import post_bank_entry
    res = tally_gateway.execute_tally_write(
        post_bank_entry, req.company, req.date, bank, direction, amount, other, reference=reference, narration=narration,
        contra=True, tag=TAG, host=tally_gateway._tally_host(), port=tally_gateway._tally_port())
    if not res.get("success") or not res.get("master_id"):
        raise _err(f"Tally did not accept the entry: {res.get('message') or 'unknown reason'}", 400)

    row = ContraEntry(id=f"ctr_{uuid.uuid4().hex[:12]}", company=req.company, kind=req.kind, master_id=str(res["master_id"]),
                      voucher_date=req.date, from_account=source, to_account=target, amount=amount, reference=reference,
                      note=note, created_by=user.username)
    db.add(row)
    db.commit()
    db.refresh(row)
    log_activity(username=user.username, role=user.role, action="CONTRA_CREATED", company=req.company,
                 target_ref=reference or row.id, new_values=_to_dict(row),
                 diff_summary=f"{label} Rs. {amount:,.2f}: {source} to {target}", status="SUCCESS")
    tally_gateway.forget_company_reads(req.company)
    tally_gateway.clear_read_cache()
    return {**_to_dict(row), "success": True, "message": f"{label} of Rs. {amount:,.2f} saved in Tally: {source} to {target}."}


def delete(db: Session, user: User, company: str, entry_id: str, reason: str = "") -> Dict[str, Any]:
    row = db.get(ContraEntry, entry_id)
    if row is None or _key(row.company) != _key(company):
        raise _err("This contra entry was not found.", 404)
    if row.undone_at is not None:
        raise _err("This entry has already been deleted from Tally.", 409)
    if user.role != "admin" and row.created_by != user.username:
        raise _err("Only an administrator or the person who entered it may delete it.", 403)
    tally_gateway.ensure_tally_online()
    from src.tally_service import delete_single_voucher
    res = tally_gateway.execute_tally_write(
        delete_single_voucher, row.company, row.voucher_date, "Contra", "",
        host=tally_gateway._tally_host(), port=tally_gateway._tally_port(), master_id=row.master_id)
    if not res.get("success"):
        raise _err(res.get("line_error") or res.get("message") or "Tally did not delete the entry.", 400)
    row.undone_at, row.undone_by = datetime.now(), user.username
    row.undo_reason = " ".join(reason.split()) or "Deleted from the Contra screen"
    db.commit()
    log_activity(username=user.username, role=user.role, action="CONTRA_DELETED", company=row.company,
                 target_ref=row.reference or row.id, old_values=_to_dict(row),
                 diff_summary=f"Deleted {KINDS[row.kind][2].lower()} Rs. {row.amount:,.2f}: {row.undo_reason}", status="SUCCESS")
    tally_gateway.forget_company_reads(row.company)
    tally_gateway.clear_read_cache()
    return {"success": True, "id": row.id, "message": "Deleted from Tally Prime."}
