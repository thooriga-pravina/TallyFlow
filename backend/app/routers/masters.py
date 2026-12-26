"""Endpoints for master ledgers (vendors, items, banks, assets, expenses, taxes) and on-demand ledger creation."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from backend.app.models import User
from backend.app.schemas import MastersResponse, BankCreateRequest, LedgerCreateRequest, GroupCreateRequest, DebitLedgerItem, GstinRequest
from backend.app.deps import get_current_active_user, require_any_permission, verify_company_scope
from backend.app.services.tally_gateway import (
    fetch_masters_or_last_known,
    fetch_masters,
    set_party_gstin_transaction,
    create_bank_ledger_transaction,
    create_ledger_transaction,
    create_group_transaction,
)
from src.audit_service import log_activity

router = APIRouter(prefix="/api/masters", tags=["Masters & Ledgers"])


@router.get("", response_model=MastersResponse)
def get_masters(
    company: str = Query(..., description="Target Tally Prime company"),
    current_user: User = Depends(get_current_active_user),
) -> MastersResponse:
    """Fetch vendor, item, bank, fixed asset, expense, and tax ledgers for autocomplete dropdowns."""
    verify_company_scope(company, current_user)
    as_of = None
    try:
        # Tally offline: last copy of the ledgers (as_of says when); 503 if never seen.
        raw_masters, as_of = fetch_masters_or_last_known(company)
    except HTTPException:
        raise
    except Exception:
        raw_masters = {}

    # Clean items: filter out dummy single-character entries
    raw_items = raw_masters.get("items", [])
    clean_items = [
        item for item in raw_items
        if len(str(item).strip()) > 1 and str(item).strip().lower() not in ["b", "a", "c", "x", "y", "z"]
    ]

    raw_debit_ledgers = raw_masters.get("debit_ledgers", [])
    debit_items = [
        DebitLedgerItem(
            name=d.get("name", ""),
            group=d.get("group", "General Ledger"),
            balance=float(d.get("balance", 0.0) or 0.0),
        )
        for d in raw_debit_ledgers
        if d.get("name")
    ]

    return MastersResponse(
        company=company,
        vendors=sorted(raw_masters.get("vendors", [])),
        customers=sorted(raw_masters.get("customers", []) or []),
        bank_ledgers=sorted(raw_masters.get("bank_ledgers", []) or []),
        bank_balances=dict(raw_masters.get("bank_balances") or {}),
        cash_balances=dict(raw_masters.get("cash_balances") or {}),
        billwise_off=sorted(raw_masters.get("billwise_off", []) or []),
        all_ledgers=sorted(raw_masters.get("all_ledgers", []) or []),
        entry_groups=list(raw_masters.get("entry_groups") or []),
        ledger_groups={n: d.get("parent") or "" for n, d in (raw_masters.get("ledger_details") or {}).items() if d.get("parent")},
        items=sorted(clean_items) if clean_items else ["Goods/Services"],
        banks=sorted(raw_masters.get("banks", [])),
        cash_ledgers=sorted(raw_masters.get("cash_ledgers", [])),
        groups=sorted(raw_masters.get("groups", [])),
        fixed_assets=sorted(raw_masters.get("fixed_assets", [])),
        direct_expenses=sorted(raw_masters.get("direct_expenses", [])),
        indirect_expenses=sorted(raw_masters.get("indirect_expenses", [])),
        duties_and_taxes=sorted(raw_masters.get("duties_and_taxes", [])),
        debit_ledgers=debit_items,
        as_of=as_of,
        gstin=dict(raw_masters.get("gstin") or {}),
    )


@router.put("/gstin")
def save_gstin(
    req: GstinRequest,
    current_user: User = Depends(get_current_active_user),
) -> dict:
    """Save, change or remove the GST number of a vendor or customer (kept on the ledger in Tally)."""
    verify_company_scope(req.company, current_user)
    require_any_permission("add_bill", "add_invoice")(current_user)
    masters = fetch_masters(req.company)
    wanted = req.party.strip().lower()
    party = next((n for n in list(masters.get("vendors") or []) + list(masters.get("customers") or [])
                  if n.strip().lower() == wanted), None)
    if not party:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"'{req.party}' is not a vendor or customer in {req.company}.")
    old = (masters.get("gstin") or {}).get(party, "")
    ok, why = set_party_gstin_transaction(req.company, party, req.gstin)
    if not ok:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Tally did not save the GST number: {why}")
    log_activity(
        username=current_user.username,
        role=current_user.role,
        action="GSTIN_SAVED",
        company=req.company,
        target_ref=party,
        old_values={"gstin": old},
        new_values={"gstin": req.gstin},
        diff_summary=f"GST number of '{party}': {old or 'none'} -> {req.gstin or 'none'}",
        status="SUCCESS",
    )
    return {"success": True, "party": party, "gstin": req.gstin,
            "message": f"GST number of {party} saved in Tally." if req.gstin else f"GST number of {party} removed in Tally."}


@router.post("/banks", status_code=status.HTTP_201_CREATED)
def create_bank(
    req: BankCreateRequest,
    current_user: User = Depends(get_current_active_user),
) -> dict:
    """On-demand creation of a new bank ledger under 'Bank Accounts' in Tally Prime."""
    verify_company_scope(req.company, current_user)
    if current_user.role != "admin" and (current_user.permissions or "").strip() != "ALL":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only an administrator can create a bank account (a new ledger) in Tally.")
    success = create_bank_ledger_transaction(req.company, req.bank_name, current_user.username)

    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Could not create bank ledger '{req.bank_name}' in Tally Prime",
        )

    log_activity(
        username=current_user.username,
        role=current_user.role,
        action="BANK_LEDGER_CREATED",
        company=req.company,
        target_ref=req.bank_name,
        diff_summary=f"Created bank ledger '{req.bank_name}' under Bank Accounts",
        status="SUCCESS",
    )

    return {"success": True, "message": f"Bank ledger '{req.bank_name}' provisioned successfully"}


@router.post("/ledgers", status_code=status.HTTP_201_CREATED)
def create_custom_ledger(
    req: LedgerCreateRequest,
    current_user: User = Depends(get_current_active_user),
) -> dict:
    """On-demand creation of a new ledger under any Tally Group (Fixed Assets, Direct/Indirect Expenses, Duties & Taxes, Sundry Creditors)."""
    verify_company_scope(req.company, current_user)
    require_any_permission("add_bill", "add_invoice", "bank_reconcile", "pay_bill")(current_user)
    success = create_ledger_transaction(
        company=req.company,
        ledger_name=req.ledger_name.strip(),
        parent_group=req.parent_group.strip(),
        username=current_user.username,
        role=current_user.role,
    )

    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Could not create ledger '{req.ledger_name}' under '{req.parent_group}' in Tally Prime",
        )

    log_activity(
        username=current_user.username,
        role=current_user.role,
        action="LEDGER_CREATED",
        company=req.company,
        target_ref=req.ledger_name,
        diff_summary=f"Created ledger '{req.ledger_name}' under '{req.parent_group}'",
        status="SUCCESS",
    )

    return {
        "success": True,
        "message": f"Ledger '{req.ledger_name}' under '{req.parent_group}' created successfully in Tally Prime",
    }


@router.post("/groups", status_code=status.HTTP_201_CREATED)
def create_group(
    req: GroupCreateRequest,
    current_user: User = Depends(get_current_active_user),
) -> dict:
    """On-demand creation of a new Account Group in Tally Prime."""
    verify_company_scope(req.company, current_user)
    require_any_permission("add_bill", "add_invoice", "bank_reconcile", "pay_bill")(current_user)
    parent_to_use = req.parent_group.strip() if (req.parent_group and req.parent_group.strip()) else "Primary"
    success = create_group_transaction(
        company=req.company,
        group_name=req.group_name.strip(),
        parent_group=parent_to_use,
        username=current_user.username,
        role=current_user.role,
    )

    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Could not create group '{req.group_name}' in Tally Prime",
        )

    log_activity(
        username=current_user.username,
        role=current_user.role,
        action="GROUP_CREATED",
        company=req.company,
        target_ref=req.group_name,
        diff_summary=f"Created group '{req.group_name}' under '{parent_to_use}'",
        status="SUCCESS",
    )

    return {
        "success": True,
        "message": f"Group '{req.group_name}' created successfully in Tally Prime",
    }
