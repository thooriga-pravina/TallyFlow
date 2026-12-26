"""Endpoints for Purchase Bill operations (Unpaid listings with pagination, Add, Edit, Delete)."""

from __future__ import annotations

import json
import math
from typing import Any, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from backend.app.db import get_db
from backend.app.models import PendingEntry, User
from backend.app.schemas import (
    PagedBillsResponse,
    BillItem,
    BillCreateRequest,
    BillEditRequest,
    BillDeleteRequest,
)
from backend.app.deps import (
    require_any_permission,
    get_current_active_user,
    require_permission,
    verify_company_scope,
)
from backend.app.services import attachments, bill_gst, credit_terms, gstin, pending_queue, tds_master, tds_register, unpaid_bills, voucher_folders
from backend.app.services.tally_gateway import (
    fetch_open_companies_or_last_known,
    fetch_unpaid_bills_or_last_known,
    open_bill_for_change,
    is_tally_reachable,
    find_existing_bill,
    create_bill_transaction,
    update_bill_transaction,
    delete_bill_transaction,
)

router = APIRouter(prefix="/api/bills", tags=["Bills"])


def _normalize_date_for_filter(d_val: Any) -> str:
    """Normalize date to comparable string YYYYMMDD."""
    if not d_val:
        return ""
    clean = str(d_val).strip().replace("-", "").replace("/", "")
    if len(clean) == 8 and clean.isdigit():
        if int(clean[:4]) > 1900:  # YYYYMMDD
            return clean
        else:  # DDMMYYYY
            return f"{clean[4:]}{clean[2:4]}{clean[:2]}"
    return clean


def _get_bill_timestamps() -> dict:
    """Load exact creation/update timestamps for bills from UI logs and Forensic Audit Trail."""
    ts_map = {}
    try:
        from src.tally_service import get_ui_vouchers_log
        for l in get_ui_vouchers_log():
            ref = str(l.get("ref") or l.get("invoice_no") or "").strip().lower()
            comp = str(l.get("company") or "").strip().lower()
            ts = l.get("timestamp")
            if ref and ts:
                ts_map[(comp, ref)] = ts
                ts_map[ref] = ts
    except Exception:
        pass

    try:
        from backend.app.db import SessionLocal
        from backend.app.models import AuditLog
        with SessionLocal() as db:
            logs = db.query(AuditLog).filter(AuditLog.action.in_(["BILL_CREATE", "BILL_EDIT"])).all()
            for al in logs:
                r = str(al.target_ref or "").strip().lower()
                c = str(al.company or "").strip().lower()
                if r and al.timestamp:
                    ts_str = al.timestamp.strftime("%Y-%m-%d %H:%M:%S") if hasattr(al.timestamp, "strftime") else str(al.timestamp)
                    ts_map[(c, r)] = ts_str
                    ts_map[r] = ts_str
    except Exception:
        pass
    return ts_map


@router.get("/unpaid", response_model=None)
def get_unpaid_bills(
    company: Optional[str] = Query(None, description="Filter by company, or omit for all assigned companies"),
    search: Optional[str] = Query(None, description="Search by supplier name, bill ref, or item"),
    start_date: Optional[str] = Query(None, description="Filter bills from date (YYYY-MM-DD, DD-MM-YYYY or YYYYMMDD)"),
    end_date: Optional[str] = Query(None, description="Filter bills to date (YYYY-MM-DD, DD-MM-YYYY or YYYYMMDD)"),
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(10, ge=1, le=2000, description="Items per page"),
    due: Optional[str] = Query(None, pattern="^(late|week)?$", description="late: past the due date; week: due in the next 7 days"),
    sort: Optional[str] = Query(None, pattern="^(date_new|date_old|due|amount_high|amount_low|name)$"),
    format: str = Query("json", pattern="^(json|xlsx)$", description="xlsx: download every matching bill"),
    current_user: User = Depends(require_any_permission("pay_bill", "unpaid_bills")),
    db: Session = Depends(get_db),
) -> PagedBillsResponse:
    """Fetch open, unpaid supplier bills with server-side pagination, search, and date range filters."""
    # Company access check must stay outside the try below, otherwise its 403
    # would be swallowed and the request would silently return an empty list.
    specific_company = bool(company and company != "ALL" and company != "🌐 All Companies")
    if specific_company:
        verify_company_scope(company, current_user)

    as_of = None
    target_companies: List[str] = []
    try:
        # Determine company scope
        if specific_company:
            target_companies = [company]
        else:
            open_comps, as_of = fetch_open_companies_or_last_known()
            if current_user.role == "admin" or (current_user.assigned_companies or "ALL") == "ALL":
                target_companies = open_comps
            else:
                allowed = [c.strip().lower() for c in current_user.assigned_companies.split(",") if c.strip()]
                target_companies = [c for c in open_comps if c.strip().lower() in allowed]

        all_unpaid, bills_as_of = fetch_unpaid_bills_or_last_known(target_companies)
        as_of = as_of or bills_as_of
    except Exception:
        all_unpaid = []

    # Bills saved while Tally was offline are unpaid too (marked pending).
    wanted = {c.strip().lower() for c in target_companies}
    for e in db.query(PendingEntry).filter(PendingEntry.kind == "bill",
                                           PendingEntry.status.in_(pending_queue.OPEN_STATUSES)).all():
        if e.company.strip().lower() in wanted:
            p = pending_queue.payload_of(e)
            plan = p.get("tds_posting") or {}
            payable = float(p.get("amount") or 0) - (float(plan.get("tds_amount") or 0) if not plan.get("gross_up") else 0)  # after TDS
            all_unpaid.append({
                "company": e.company, "vendor": p.get("vendor", ""), "ref": p.get("ref", ""),
                "date": p.get("date", ""), "amount": round(payable, 2),
                "original_amount": round(payable, 2), "item": p.get("item"),
                "group": p.get("group"), "pending": True,
                "created_at": e.created_at.strftime("%Y-%m-%d %H:%M:%S") if e.created_at else None,
            })

    # Search filter
    if search and search.strip():
        s = search.strip().lower()
        all_unpaid = [
            b for b in all_unpaid
            if s in str(b.get("vendor", "")).lower()
            or s in str(b.get("ref", "")).lower()
            or s in str(b.get("item", "")).lower()
        ]

    # Date range filter
    if start_date and start_date.strip():
        s_norm = _normalize_date_for_filter(start_date)
        if s_norm:
            all_unpaid = [
                b for b in all_unpaid
                if _normalize_date_for_filter(b.get("date")) >= s_norm
            ]

    if end_date and end_date.strip():
        e_norm = _normalize_date_for_filter(end_date)
        if e_norm:
            all_unpaid = [
                b for b in all_unpaid
                if _normalize_date_for_filter(b.get("date")) <= e_norm
            ]

    # Due date / late (Tally's own due date, else bill date + credit days) and the Late / This week filter
    billwise_off: set = set()
    for c in target_companies:
        try:
            from backend.app.services.tally_gateway import fetch_masters
            billwise_off |= {(c, n) for n in fetch_masters(c).get("billwise_off") or []}
        except Exception:
            pass
    terms_cache: dict = {}
    def terms_for(c: str):          # one look-up per company, not one per bill
        if c not in terms_cache:
            terms_cache[c] = credit_terms.get_terms(db, c)
        return terms_cache[c]
    unpaid_bills.add_due(all_unpaid, terms_for)
    if due:
        all_unpaid = unpaid_bills.due_filter(all_unpaid, due)

    if sort:
        nd = lambda b: _normalize_date_for_filter(b.get("date"))  # noqa: E731
        amt = lambda b: float(b.get("amount") or 0)  # noqa: E731
        keys = {"date_new": (nd, True), "date_old": (nd, False), "due": (lambda b: str(b.get("due_date") or "9999"), False),
                "amount_high": (amt, True), "amount_low": (amt, False),
                "name": (lambda b: (str(b.get("vendor") or "").lower(), nd(b)), False)}
        key, rev = keys[sort]
        all_unpaid = sorted(all_unpaid, key=key, reverse=rev)
    if format == "xlsx":
        from datetime import date as _d
        from fastapi.responses import Response
        from backend.app.services import excel_export as xl
        rows = [[xl.dmy(_normalize_date_for_filter(b.get("date"))), b.get("company", ""), b.get("vendor", ""), b.get("ref", ""),
                 "Opening balance" if b.get("is_opening") else ("Not in Tally yet" if b.get("pending") else f"Journal {b.get('voucher_no') or ''}"),
                 b.get("item") or "", float(b.get("original_amount") or b.get("amount") or 0), float(b.get("amount") or 0),
                 xl.dmy(b.get("due_date") or ""), b.get("overdue_days") or ""] for b in all_unpaid]
        rows.append(["Total", "", "", "", "", "", "", round(sum(float(b.get("amount") or 0) for b in all_unpaid), 2)])
        title = f"Unpaid bills - {company if specific_company else 'all companies'}"
        body = xl.workbook([title, f"As of {_d.today():%d-%m-%Y}" + (f" (Tally offline: copy of {as_of})" if as_of else "")],
                           [("Unpaid bills", ["Bill date", "Company", "Supplier", "Bill no", "Tally Vch", "Item", "Bill amount",
                                              "Still to pay", "Due date", "Days late"], rows, [7, 8], [12, 18, 28, 16, 16, 22, 14, 14, 12, 10])])
        return Response(body, media_type=xl.XLSX, headers={"Content-Disposition":
                        f'attachment; filename="{xl.safe_name("Unpaid_bills_" + (company if specific_company else "All"))}.xlsx"'})

    total_amount = sum(float(b.get("amount", 0.0)) for b in all_unpaid)
    total_count = len(all_unpaid)
    total_pages = max(1, math.ceil(total_count / page_size))

    # Slice for pagination
    start_idx = (page - 1) * page_size
    end_idx = min(start_idx + page_size, total_count)
    paged_slice = all_unpaid[start_idx:end_idx]

    ts_map = _get_bill_timestamps()
    tds_map = tds_register.by_bills(db, {str(b.get("company") or "") for b in paged_slice})
    lines_map = _bill_lines(db, {str(b.get("company") or "").strip().lower() for b in paged_slice})
    items = []
    for b in paged_slice:
        orig = float(b.get("original_amount") or b.get("amount", 0.0))
        amt = float(b.get("amount", 0.0))
        b_ref = str(b.get("ref", "")).strip()
        b_comp = b.get("company", target_companies[0] if target_companies else "Demo")

        # Resolve created_at and 12-hour formatted time
        raw_ts = b.get("created_at") or ts_map.get((b_comp.strip().lower(), b_ref.lower())) or ts_map.get(b_ref.lower())
        formatted_time = None
        if raw_ts and " " in raw_ts:
            parts = raw_ts.split(" ")
            if len(parts) >= 2:
                time_part = parts[1][:5]
                try:
                    hr, mn = map(int, time_part.split(":")[:2])
                    ampm = "AM" if hr < 12 else "PM"
                    hr12 = hr if 1 <= hr <= 12 else (12 if hr == 0 else hr - 12)
                    formatted_time = f"{hr12:02d}:{mn:02d} {ampm}"
                except Exception:
                    formatted_time = time_part

        # Bills entered directly in Tally have no entry time: show none rather than an invented one.

        te = tds_map.get((b_comp.strip().lower(), b_ref.lower(), str(b.get("vendor", "")).strip().lower()))
        # A bill entered directly in Tally is not in TallyFlow's TDS register: take the TDS from its voucher
        tally_tds = 0.0 if te else float(b.get("tally_tds") or 0)
        items.append(
            BillItem(
                gross_amount=te.gross_amount if te else (round(orig + tally_tds, 2) if tally_tds else None),
                tds_amount=te.tds_amount if te else (tally_tds or None),
                tds_section=te.section_label if te else None, tds_outcome=te.outcome if te else None,
                gst_amount=te.gst_amount if te else None,
                company=b_comp,
                vendor=b.get("vendor", "Unknown Vendor"),
                ref=b_ref,
                date=b.get("date") or "",
                amount=amt,
                original_amount=orig,
                item=b.get("item") or "Goods/Services",
                group=b.get("group") or "Fixed Assets",
                partially_paid=(orig > amt),
                created_at=raw_ts,
                time=formatted_time,
                pending=bool(b.get("pending")),
                voucher_no=(str(b.get("voucher_no")) if b.get("voucher_no") and not b.get("pending") else None),
                due_date=b.get("due_date") or None,
                is_opening=bool(b.get("is_opening")),
                billwise_off=(b_comp, b.get("vendor", "")) in billwise_off,
                overdue_days=b.get("overdue_days"),
                days_to_due=b.get("days_to_due"),
                lines=lines_map.get((b_comp.strip().lower(), b_ref.lower())),
            )
        )

    return PagedBillsResponse(
        items=items,
        total=total_count,
        page=page,
        pages=total_pages,
        page_size=page_size,
        total_amount=total_amount,
        as_of=as_of,
    )


@router.post("", status_code=status.HTTP_201_CREATED)
def create_bill(
    req: BillCreateRequest,
    current_user: User = Depends(require_permission("add_bill")),
    db: Session = Depends(get_db),
) -> dict:
    """Create a new purchase bill in Tally Prime and auto-append to Excel.

    If Tally Prime cannot be reached, the bill is saved and posted later
    (response has queued=true); see services/pending_queue.py.
    """
    verify_company_scope(req.company, current_user)
    return post_bill(db, current_user, req)


def post_bill(db: Session, current_user: User, req: BillCreateRequest) -> dict:
    """Everything Add Bill does after the permission check (also used by the Excel import, row by row)."""

    if pending_queue.waiting_bill(db, req.company, req.ref, req.vendor):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Bill #{req.ref} from {req.vendor} is already saved and waiting to be posted (see Pending).",
        )
    atts = attachments.validate_ids(db, req.attachment_ids, req.company, current_user)
    # TDS is decided first, from what the user chose: a wrong choice fails here, before anything is saved or sent to Tally.
    dec = _tds_decision(db, req.company, req.vendor, req.date, req.amount, req.gst_amount, req.tds)
    plan = dec.plan if dec else None

    if not is_tally_reachable():
        payload = req.model_dump(exclude={"allow_duplicate"})
        if dec:
            payload.update(tds_register.queue_fields(dec))
        entry = pending_queue.enqueue(db, "bill", payload, current_user, "Tally Prime offline")
        attachments.link(db, atts, kind="bill", ref=req.ref, vendor=req.vendor, user=current_user, pending_id=entry.id)
        voucher_folders.record(db, tag=pending_queue.tag_of(entry), company=req.company, kind="bill",
                               details=_bill_details(req, dec), user=current_user, atts=atts, posted=False,
                               pending_id=entry.id)
        if dec:
            tds_register.record(db, current_user, dec, bill_date=tds_register.parse_bill_date(req.date), invoice_no=req.ref,
                                status="pending", voucher_tag=pending_queue.tag_of(entry), pending_id=entry.id)
        return {
            "success": True,
            "queued": True,
            "pending_id": entry.id,
            "message": f"Tally Prime is offline. Bill #{req.ref} is saved and will be posted to Tally when it is back (see Pending).",
            "ref": req.ref,
            "company": req.company,
            **({"tds": _tds_summary(dec)} if dec else {}),
        }

    # Same supplier + same bill number already in Tally? Ask before posting it twice.
    if not req.allow_duplicate:
        try:
            existing = find_existing_bill(req.company, req.vendor, req.ref)
        except HTTPException:
            raise
        except Exception:
            existing = None  # could not check: do not block the user
        if existing:
            d = str(existing.get("date") or "")
            if len(d) == 8 and d.isdigit():
                d = f"{d[6:]}-{d[4:6]}-{d[:4]}"
            existing["date"] = d
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "duplicate_bill",
                    "message": (f"Bill #{req.ref} from {req.vendor} is already in Tally "
                                f"(dated {existing.get('date')}, Rs. {existing.get('amount', 0):,.2f}). "
                                "Posting it again would count it twice."),
                    "existing": existing,
                },
            )

    tag = voucher_folders.new_tag()
    success, msg = create_bill_transaction(
        narration_tag=tag,
        company=req.company,
        vendor=req.vendor,
        ref=req.ref,
        date=req.date,
        amount=req.amount,
        item=req.item,
        item_group=req.group or "Fixed Assets",
        username=current_user.username,
        role=current_user.role,
        extra_narration=_narration(attachments.narration_note(atts), dec),
        credit_days=credit_terms.resolve(db, req.company, req.vendor, req.credit_days),
        **_tds_kwargs(plan),
        **bill_gst.kwargs(req.gst_amount, req.tds, req.gst_kind),
        item_lines=bill_gst.item_lines(req.lines),
        **({"vendor_group": req.vendor_group} if req.vendor_group else {}),
    )

    if not success:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg)
    attachments.link(db, atts, kind="bill", ref=req.ref, vendor=req.vendor, user=current_user)
    rec = voucher_folders.record(db, tag=tag, company=req.company, kind="bill", details=_bill_details(req, dec),
                                 user=current_user, atts=atts)
    msg += gstin.save_after_posting(req.company, req.vendor, req.party_gstin)
    out = {"success": True, "message": msg, "ref": req.ref, "company": req.company,
           "attachments": [a.id for a in atts], "voucher_no": rec.vch_no, "vch_type": rec.vch_type,
           "folder": voucher_folders.to_dict(rec)["full_path"], "tally_id": tag}
    if dec:
        out["tds"] = _tds_record_after_posting(db, current_user, dec, req.date, req.ref, tag, rec)
    return out


# ---------------------------------------------------------------------------- TDS helpers

def _tds_decision(db: Session, company: str, vendor: str, date_str: str, gross: float, gst: Optional[float], choice,
                  exclude_ids=()):
    return tds_register.decision_for_bill(db, company, vendor, date_str, gross, gst, choice, exclude_ids)


def _tds_kwargs(plan) -> dict:
    """Extra arguments for the Tally posting; none at all when no tax is deducted (the voucher is then exactly as before)."""
    if not plan:
        return {}
    return {"tds_ledger": plan["tds_ledger"], "tds_amount": plan["tds_amount"], "tds_gross_up": plan["gross_up"]}


def _narration(base: str, dec) -> str:
    return f"{base} {tds_register.narration_note(dec)}".strip() if dec else base


def _tds_summary(dec) -> dict:
    return tds_register.summary(dec)


def _tds_record_after_posting(db: Session, user: User, dec, date_str: str, ref: str, tag: str, rec, supersedes: Optional[str] = None) -> dict:
    """The bill is in Tally: write its TDS record. A failure here is reported, never allowed to hide that the bill was posted."""
    out = _tds_summary(dec)
    try:
        e = tds_register.record(db, user, dec, bill_date=tds_register.parse_bill_date(date_str), invoice_no=ref, status="posted",
                                voucher_tag=tag, supersedes=supersedes)
        tds_register.set_voucher(db, e, vch_type=rec.vch_type, vch_no=rec.vch_no)
        out["entry_id"] = e.id
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        out["record_error"] = (f"The bill was posted to Tally, but its TDS record could not be saved ({exc}). "
                               "Tell your administrator; the TDS is in the Tally voucher's narration.")
    return out


def _bill_details(req, dec=None) -> dict:
    out = {"company": req.company, "date": req.date, "vendor": req.vendor, "ref": req.ref,
           "item": req.item, "group": req.group or "Fixed Assets", "amount": float(req.amount)}
    kind = bill_gst.kind_of(getattr(req, "tds", None), getattr(req, "gst_kind", None))
    if kind and (getattr(req, "gst_amount", 0) or 0) > 0:      # remembered, so an edit keeps the CGST + SGST / IGST split
        out.update({"gst_amount": float(req.gst_amount), "gst_kind": kind})
    lines = bill_gst.lines_for_record(getattr(req, "lines", None))
    if lines:
        out["lines"] = lines
    if dec:
        out.update(tds_register.details_for_voucher(dec))
    return out


@router.put("/{bill_ref}")
def edit_bill(
    bill_ref: str,
    req: BillEditRequest,
    current_user: User = Depends(require_permission("add_bill")),
    db: Session = Depends(get_db),
) -> dict:
    """Modify an existing unpaid bill in Tally Prime (Invoice reference is audit-locked)."""
    verify_company_scope(req.company, current_user)

    # Paid-bill protection, read fresh from Tally: any payment against the bill
    # (also one entered in Tally by hand) blocks the edit (409 with the reason).
    # The bill is found by number AND its supplier (before this edit): numbers are per supplier.
    orig_vendor = (req.original_vendor or "").strip() or None
    old_rec = _bill_record(db, req.company, bill_ref, orig_vendor)
    orig_vendor = orig_vendor or (old_rec.vendor if old_rec else None)
    open_bill_for_change(req.company, bill_ref, "edited", orig_vendor)

    from backend.app.models import VoucherRecord
    tag = old_rec.id if old_rec else voucher_folders.new_tag()

    # TDS: keep the bill's earlier choice unless a new one is given, and re-calculate it on the new amount.
    old_entries = tds_register.live_for_bill(db, req.company, bill_ref, tag=old_rec.id if old_rec else None,
                                             vendor=old_rec.vendor if old_rec else None)
    old_entry = old_entries[0] if old_entries else None
    dec = None
    if old_entry is not None and not tds_master.is_enabled(db, req.company):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This bill has a TDS record. Switch TDS on for the company (Settings) to edit it.")
    choice = req.tds if req.tds is not None else (json.loads(old_entry.choice or "{}") if old_entry else None)
    if choice is not None:
        gst = req.gst_amount if req.gst_amount is not None else (old_entry.gst_amount if old_entry else 0)
        dec = _tds_decision(db, req.company, req.vendor, req.date, req.amount, gst, choice, exclude_ids=[e.id for e in old_entries])
    plan = dec.plan if dec else None
    old_details = json.loads(old_rec.details or "{}") if old_rec else {}
    lines = req.lines
    if lines is None and len(old_details.get("lines") or []) > 1:      # a bill of several lines: they stay as they were
        if abs(float(old_details.get("amount") or 0) - float(req.amount)) > 0.01:
            raise HTTPException(status.HTTP_409_CONFLICT, detail=(
                f"Bill #{bill_ref} has {len(old_details['lines'])} lines. To change its amount, delete the bill and enter it again "
                "with the right lines (date, supplier and credit days can be changed here)."))
        lines = old_details["lines"]
        req = req.model_copy(update={"item": old_details.get("item") or req.item, "group": old_details.get("group") or req.group,
                                     "gst_amount": old_details.get("gst_amount", req.gst_amount)})
    gst = req.gst_amount if req.gst_amount is not None else (old_entry.gst_amount if old_entry else (old_details.get("gst_amount") or 0))
    kind = bill_gst.kind_of(choice, req.gst_kind or None) or old_details.get("gst_kind")
    gst_kw = bill_gst.kwargs(gst, {}, kind)

    success, msg = update_bill_transaction(
        narration_tag=tag,
        company=req.company,
        orig_ref=bill_ref,
        vendor=req.vendor,
        date=req.date,
        amount=req.amount,
        item=req.item,
        item_group=req.group or "Fixed Assets",
        username=current_user.username,
        role=current_user.role,
        credit_days=credit_terms.resolve(db, req.company, req.vendor, req.credit_days),
        **({"extra_narration": _narration("", dec)} if dec else {}),
        **_tds_kwargs(plan),
        **gst_kw,
        item_lines=bill_gst.item_lines(lines),
        orig_vendor=orig_vendor,
    )

    if not success:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg)
    details = {"company": req.company, "date": req.date, "vendor": req.vendor, "ref": bill_ref, "item": req.item,
               "group": req.group or "Fixed Assets", "amount": float(req.amount), "edited": True}
    if kind and gst and float(gst) > 0:
        details.update({"gst_amount": float(gst), "gst_kind": kind})
    if bill_gst.lines_for_record(lines):
        details["lines"] = bill_gst.lines_for_record(lines)
    if dec:
        details.update(tds_register.details_for_voucher(dec))
    rec = voucher_folders.record(db, tag=tag, company=req.company, kind="bill", user=current_user, details=details)
    out = {"success": True, "message": msg, "ref": bill_ref, "voucher_no": rec.vch_no}
    if old_entries:
        tds_register.void(db, old_entries, current_user, "bill edited")
    if dec:
        out["tds"] = _tds_record_after_posting(db, current_user, dec, req.date, bill_ref, tag, rec,
                                               supersedes=old_entry.id if old_entry else None)
    return out


def _bill_lines(db: Session, companies: set) -> dict:
    """(company, bill no) -> the lines of each posted bill that has several (lower case keys)."""
    from backend.app.models import VoucherRecord
    out = {}
    for r in db.query(VoucherRecord).filter(VoucherRecord.kind == "bill", VoucherRecord.status == "posted").all():
        if (r.company or "").strip().lower() in companies and r.details and '"lines"' in r.details:
            try:
                ls = json.loads(r.details).get("lines") or []
            except ValueError:
                continue
            if len(ls) > 1:
                out[((r.company or "").strip().lower(), (r.ref or "").strip().lower())] = ls
    return out


def _bill_record(db: Session, company: str, ref: str, vendor: Optional[str] = None):
    """TallyFlow's record of a posted bill: by number, and by supplier when one is given (numbers are per supplier)."""
    from backend.app.models import VoucherRecord
    return next((r for r in db.query(VoucherRecord).filter(VoucherRecord.kind == "bill", VoucherRecord.status == "posted").all()
                 if r.company.strip().lower() == company.strip().lower()
                 and (r.ref or "").strip().lower() == ref.strip().lower()
                 and (not vendor or (r.vendor or "").strip().lower() == vendor.strip().lower())), None)


@router.delete("/{bill_ref}")
def delete_bill(
    bill_ref: str,
    req: BillDeleteRequest,
    current_user: User = Depends(require_permission("add_bill")),
    db: Session = Depends(get_db),
) -> dict:
    """Delete an open purchase bill from Tally Prime (Paid-bill protection enforced)."""
    verify_company_scope(req.company, current_user)

    # Paid-bill protection, read fresh from Tally (see edit_bill); found by number AND supplier.
    vendor = (req.vendor or "").strip() or None
    open_bill_for_change(req.company, bill_ref, "deleted", vendor)
    del_rec = _bill_record(db, req.company, bill_ref, vendor)
    del_entries = tds_register.live_for_bill(db, req.company, bill_ref, tag=del_rec.id if del_rec else None,
                                             vendor=del_rec.vendor if del_rec else None)

    success, msg = delete_bill_transaction(
        company=req.company,
        ref=bill_ref,
        reason=req.reason,
        username=current_user.username,
        role=current_user.role,
        vendor=vendor,
    )

    if not success:
        # Strict Tally delete verification: 404 when Tally reports DELETED=0
        if "not found" in msg.lower():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=msg)

    attachments.mark_bill_deleted(db, req.company, bill_ref)  # files kept for audit
    voucher_folders.mark_bill_deleted(db, req.company, bill_ref, current_user)
    if del_entries:
        tds_register.void(db, del_entries, current_user, f"bill deleted ({req.reason})")
    return {"success": True, "message": msg, "ref": bill_ref}
