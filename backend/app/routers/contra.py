"""Endpoints for Contra (F4) entries: cash deposit, cash withdrawal, bank transfer."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, Query, status
from sqlalchemy.orm import Session

from backend.app.db import get_db
from backend.app.deps import require_permission, verify_company_scope
from backend.app.models import User
from backend.app.services import contra

router = APIRouter(prefix="/api/contra", tags=["Contra"])
PERM = require_permission("pay_bill")        # whoever handles the company's money


@router.get("")
def list_contra(company: str = Query(...), kind: str = Query(..., pattern="^(deposit|withdraw|transfer)$"),
                current_user: User = Depends(PERM), db: Session = Depends(get_db)) -> Dict[str, Any]:
    """The company's bank and cash accounts, and the recent entries of one kind made in TallyFlow."""
    verify_company_scope(company, current_user)
    return {"accounts": contra.accounts(company), "items": contra.list_recent(db, company, kind)}


@router.post("", status_code=status.HTTP_201_CREATED)
def create_contra(req: contra.ContraRequest, current_user: User = Depends(PERM), db: Session = Depends(get_db)) -> Dict[str, Any]:
    verify_company_scope(req.company, current_user)
    return contra.post(db, current_user, req)


@router.delete("/{entry_id}")
def delete_contra(entry_id: str, body: contra.DeleteContraRequest = Body(...),
                  current_user: User = Depends(PERM), db: Session = Depends(get_db)) -> Dict[str, Any]:
    verify_company_scope(body.company, current_user)
    return contra.delete(db, current_user, body.company, entry_id, body.reason)
