"""Excel import of bills, invoices, payments and receipts: template, upload and check, fix, post (a few at a time), result file, undo."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.db import get_db
from backend.app.deps import get_current_active_user, verify_company_scope
from backend.app.models import TdsSection, User
from backend.app.services import excel_import as ei
from backend.app.services import import_templates as tpl
from backend.app.services import tally_gateway

router = APIRouter(prefix="/api/imports", tags=["Excel import"])
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
KIND = "^(bill|invoice|payment|receipt)$"


def _need(user: User, kind: str) -> None:
    if not ei._allowed(user, ei.PERMISSION[kind]):
        raise HTTPException(403, f"Access Denied: Account lacks required permission '{ei.PERMISSION[kind]}'")


def _file(body: bytes, name: str) -> Response:
    return Response(body, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/template")
def template(kind: str = Query(..., pattern=KIND), company: Optional[str] = Query(None),
             current_user: User = Depends(get_current_active_user), db: Session = Depends(get_db)) -> Response:
    """The template. With a company (and Tally open) its suppliers / customers and ledgers are drop-downs."""
    _need(current_user, kind)
    parties, ledgers, groups = [], [], []
    if company:
        verify_company_scope(company, current_user)
        try:
            m = tally_gateway.fetch_masters(company)
            parties = list(m.get("vendors" if kind in ei.SUPPLIER_KINDS else "customers") or [])
            ledgers = list(m.get({"bill": "items", "invoice": "income_ledgers"}.get(kind, "bank_ledgers")) or [])
            groups = list(m.get("groups" if kind == "bill" else "income_groups") or [])
        except Exception:  # noqa: BLE001 - Tally offline: the plain template still works
            pass
    sections = [{"schedule": s.schedule, "serial": s.serial, "category": s.category, "rate_type": s.rate_type, "rate": s.rate,
                 "no_pan_rate": s.no_pan_rate, "threshold_text": s.threshold_text, "tally_ledger": s.tally_ledger}
                for s in db.query(TdsSection).order_by(TdsSection.id).all()] if kind == "bill" else []
    body = tpl.build(kind, sections, parties, ledgers, groups, company or "")
    safe = "".join(c if c.isalnum() else "_" for c in (company or ""))
    return _file(body, f"TallyFlow_{kind.title()}_Import_Template{('_' + safe) if safe else ''}.xlsx")


@router.post("")
async def upload(kind: str = Form(..., pattern=KIND), company: str = Form(...), file: UploadFile = File(...),
                 current_user: User = Depends(get_current_active_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Read and check the file. Nothing goes to Tally."""
    _need(current_user, kind)
    verify_company_scope(company, current_user)
    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(413, "The file is bigger than 10 MB. Split it into smaller files.")
    batch = ei.create(db, current_user, company, kind, file.filename or "", content)
    return ei.to_dict(db, batch)


@router.get("")
def recent(kind: str = Query(..., pattern=KIND), company: str = Query(...),
           current_user: User = Depends(get_current_active_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _need(current_user, kind)
    verify_company_scope(company, current_user)
    return {"imports": ei.list_batches(db, company, kind)}


@router.get("/{batch_id}")
def one(batch_id: str, current_user: User = Depends(get_current_active_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    return ei.to_dict(db, ei.get_batch(db, current_user, batch_id))


class DocChange(BaseModel):
    data: Optional[Dict[str, Any]] = Field(None, description="Changed fields of the bill / invoice (date, party, ref, gst_kind, credit_days, tds, lines ...)")
    include: Optional[bool] = Field(None, description="False = skip this one")
    skip: Optional[bool] = Field(None, description="True = ignore/skip a flagged duplicate or problem row; False = restore a skipped row")
    accept_new: Optional[bool] = Field(None, description="True = the new customer / ledger may be created in Tally")


@router.patch("/{batch_id}/docs/{doc_id}")
def change(batch_id: str, doc_id: int, body: DocChange, current_user: User = Depends(get_current_active_user),
           db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Fix one bill / invoice on the screen; it is checked again at once."""
    b = ei.get_batch(db, current_user, batch_id)
    ei.edit_doc(db, current_user, b, doc_id, body.model_dump(exclude_none=True))
    return ei.to_dict(db, b)


class NameChoice(BaseModel):
    kind: str = Field("party", pattern="^(party|ledger)$", description="party = supplier / customer; ledger = sales ledger")
    name: str = Field(..., min_length=1, description="The name as written in the file")
    action: str = Field(..., pattern="^(create|use|merge|undo)$")
    use: Optional[str] = Field(None, description="action=use: the existing Tally name to use instead; action=merge: the other spelling in this file")
    group: Optional[str] = Field(None, description="action=create: the group in Tally (an existing one)")
    pan: Optional[str] = Field(None, description="action=create, new supplier: its PAN (saved under Supplier PAN)")
    confirm_similar: bool = Field(False, description="action=create: yes, it is different from the look-alike name in Tally")


@router.put("/{batch_id}/names")
def name_choice(batch_id: str, body: NameChoice, current_user: User = Depends(get_current_active_user),
                db: Session = Depends(get_db)) -> Dict[str, Any]:
    """A name that is not in Tally: create it (once for every bill / invoice that uses it) or use an existing name instead."""
    b = ei.get_batch(db, current_user, batch_id)
    ei.decide_name(db, current_user, b, body.kind, body.name, body.action, body.group, body.pan, body.confirm_similar, body.use)
    return ei.to_dict(db, b)


class CreateAll(BaseModel):
    group: Optional[str] = Field(None, description="the group in Tally for all of them (an existing one)")


@router.put("/{batch_id}/names/all")
def create_all_names(batch_id: str, body: CreateAll, current_user: User = Depends(get_current_active_user),
                     db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Allow every new customer / supplier that has nothing like it in Tally or in the file, in one go."""
    b = ei.get_batch(db, current_user, batch_id)
    n = ei.create_all(db, current_user, b, body.group)
    return {**ei.to_dict(db, b), "created_names": n}


@router.post("/{batch_id}/post")
def post(batch_id: str, limit: int = Query(5, ge=1, le=25), retry_failed: bool = Query(False),
         current_user: User = Depends(get_current_active_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Post the next few bills / invoices (the screen calls this until nothing is left; Continue calls it again later).
    `retry_failed`: also try again the ones that failed (after the waiting ones)."""
    return ei.post_some(db, current_user, ei.get_batch(db, current_user, batch_id), limit, retry_failed)


class UndoBody(BaseModel):
    reason: str = Field("", max_length=300)


@router.delete("/{batch_id}")
def undo(batch_id: str, body: UndoBody, current_user: User = Depends(get_current_active_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Undo this import: delete from Tally everything it posted (each by its MasterID)."""
    return ei.undo(db, current_user, ei.get_batch(db, current_user, batch_id), body.reason)


@router.get("/{batch_id}/result")
def result(batch_id: str, current_user: User = Depends(get_current_active_user), db: Session = Depends(get_db)) -> Response:
    b = ei.get_batch(db, current_user, batch_id)
    return _file(ei.result_xlsx(db, b), f"Import_result_{b.id}.xlsx")
