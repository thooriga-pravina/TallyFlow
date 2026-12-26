"""Save when Tally is offline: bills and payments waiting to be posted.

When Tally Prime cannot be reached, Add Bill / Pay Bill save the entry here
(table pending_entries) instead of failing. When Tally is back, the user posts
the waiting entries (Pending screen, or "Post all to Tally" on the banner).

Safety rules
* Bills are posted before payments, oldest first, so a payment made against a
  bill that was itself saved offline always finds its bill in Tally.
* Every entry carries a tag (TF-xxxxxxxx) in its Tally narration. Before an
  entry is retried, Tally is asked whether a voucher with that tag already
  exists, so an entry is never posted twice (e.g. if the connection dropped
  just after Tally saved it).
* An entry is only posted to the Tally (host:port) it was saved for.
* Posting stops as soon as Tally goes offline again; nothing is lost.
* Each step is written to the MCA audit log.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from backend.app.models import PendingEntry, User
from backend.app.services import bill_gst, gstin, tally_gateway
from src import tally_connection
from src.audit_service import log_activity

WAITING, POSTING, POSTED, FAILED, CANCELLED = "waiting", "posting", "posted", "failed", "cancelled"
OPEN_STATUSES = (WAITING, POSTING, FAILED)

_post_lock = threading.Lock()  # one "post" run at a time


class TallyWentOffline(Exception):
    """Tally stopped answering in the middle of a post run."""


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def tag_of(entry: PendingEntry) -> str:
    return f"TF-{entry.id}"


def payload_of(entry: PendingEntry) -> Dict[str, Any]:
    try:
        return json.loads(entry.payload)
    except (TypeError, ValueError):
        return {}


DATE_FIELD = {"bill": "date", "payment": "payment_date", "invoice": "invoice_date", "receipt": "receipt_date"}
FIRST_KINDS = ("bill", "invoice")  # posted before the payments / receipts that may be set against them


def entry_date(entry: PendingEntry) -> str:
    p = payload_of(entry)
    return str(p.get(DATE_FIELD.get(entry.kind, "date")) or "")


def _party(p: Dict[str, Any]) -> str:
    return str(p.get("vendor") or p.get("customer") or "")


def _ref(kind: str, p: Dict[str, Any]) -> str:
    return str(p.get("invoice_no") if kind == "invoice" else p.get("invoice_ref") if kind == "receipt" else p.get("ref") or "")


def _amount(kind: str, p: Dict[str, Any]) -> float:
    if kind == "invoice":
        try:
            from backend.app.services.customer_posting import InvoiceRequest, invoice_figures
            return float(invoice_figures(InvoiceRequest(**p))["total"])
        except Exception:
            return 0.0
    return float(p.get("amount") or 0)


def to_dict(entry: PendingEntry) -> Dict[str, Any]:
    p = payload_of(entry)
    return {
        "id": entry.id,
        "tag": tag_of(entry),
        "kind": entry.kind,
        "company": entry.company,
        "status": entry.status,
        "error": entry.error,
        "attempts": entry.attempts,
        "vendor": _party(p),
        "ref": _ref(entry.kind, p),
        "date": entry_date(entry),
        "amount": _amount(entry.kind, p),
        "item": p.get("item"),
        "payment_mode": p.get("payment_mode") or p.get("receipt_mode"),
        "payload": p,
        "tally": f"{entry.tally_host}:{entry.tally_port}",
        "created_by": entry.created_by,
        "created_at": entry.created_at.strftime("%Y-%m-%d %H:%M:%S") if entry.created_at else None,
        "posted_at": entry.posted_at.strftime("%Y-%m-%d %H:%M:%S") if entry.posted_at else None,
        "posted_by": entry.posted_by,
        "result_message": entry.result_message,
    }


def _summary_text(kind: str, p: Dict[str, Any]) -> str:
    amt = _amount(kind, p)
    if kind == "invoice":
        return f"Invoice {p.get('invoice_no') or '(number when posted)'} for Rs. {amt:,.2f} ({p.get('customer')})"
    if kind == "receipt":
        return (f"Receipt of Rs. {amt:,.2f} from {p.get('customer')} ({p.get('receipt_mode')}) "
                f"[Invoice {p.get('invoice_ref') or 'On Account'}]")
    if kind == "bill":
        return f"Bill #{p.get('ref')} for Rs. {amt:,.2f} ({p.get('vendor')})"
    return f"Payment of Rs. {amt:,.2f} to {p.get('vendor')} ({p.get('payment_mode')}) [Bill #{p.get('ref') or 'On Account'}]"


def _audit(user: str, role: str, action: str, entry: PendingEntry, summary: str,
           old: Optional[dict] = None, new: Optional[dict] = None, ok: bool = True) -> None:
    try:
        log_activity(
            username=user,
            role=role,
            action=action,
            company=entry.company,
            target_ref=_ref(entry.kind, payload_of(entry)) or tag_of(entry),
            old_values=old,
            new_values=new if new is not None else {**payload_of(entry), "pending_id": tag_of(entry)},
            diff_summary=summary,
            status="SUCCESS" if ok else "FAILED",
        )
    except Exception:
        pass  # never lose an entry because audit logging failed


def visible_query(db: Session, user: User):
    """Admins see every entry; other users see the entries they saved."""
    q = db.query(PendingEntry)
    if user.role != "admin":
        q = q.filter(PendingEntry.created_by == user.username)
    return q


def get_visible(db: Session, user: User, entry_id: str) -> PendingEntry:
    entry = visible_query(db, user).filter(PendingEntry.id == entry_id).first()
    if not entry:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pending entry not found.")
    return entry


# ---------------------------------------------------------------------------
# saving
# ---------------------------------------------------------------------------
def waiting_bill(db: Session, company: str, ref: str, vendor: Optional[str] = None) -> Optional[PendingEntry]:
    """A bill with this reference (same company, optionally same supplier) that is still waiting."""
    ref_l = (ref or "").strip().lower()
    if not ref_l:
        return None
    for e in db.query(PendingEntry).filter(PendingEntry.kind == "bill", PendingEntry.status.in_(OPEN_STATUSES)).all():
        p = payload_of(e)
        if e.company.strip().lower() != company.strip().lower():
            continue
        if str(p.get("ref", "")).strip().lower() != ref_l:
            continue
        if vendor and str(p.get("vendor", "")).strip().lower() != vendor.strip().lower():
            continue
        return e
    return None


def waiting_invoice(db: Session, company: str, invoice_no: str) -> Optional[PendingEntry]:
    """An invoice with this number saved offline (same company) that is still waiting."""
    no = (invoice_no or "").strip().lower()
    for e in db.query(PendingEntry).filter(PendingEntry.kind == "invoice", PendingEntry.status.in_(OPEN_STATUSES)).all():
        if e.company.strip().lower() == company.strip().lower() and str(payload_of(e).get("invoice_no", "")).strip().lower() == no:
            return e
    return None


def enqueue(db: Session, kind: str, payload: Dict[str, Any], user: User, reason: str) -> PendingEntry:
    """Save a bill/payment to be posted later. `reason` is shown to the user."""
    company = str(payload.get("company") or "").strip()
    if kind == "bill" and waiting_bill(db, company, str(payload.get("ref", "")), str(payload.get("vendor", ""))):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Bill #{payload.get('ref')} from {payload.get('vendor')} is already saved and waiting to be posted (see Pending).",
        )
    host, port = tally_connection.get_active()
    entry = PendingEntry(
        id=uuid.uuid4().hex[:8].upper(),
        kind=kind,
        company=company,
        payload=json.dumps(payload),
        status=WAITING,
        attempts=0,
        tally_host=host,
        tally_port=port,
        created_by=user.username,
        created_role=user.role,
        created_at=datetime.now(),
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    _audit(user.username, user.role, "OFFLINE_SAVED", entry,
           f"Saved while Tally was offline ({reason}): {_summary_text(kind, payload)} [{tag_of(entry)}]")
    return entry


def update_entry(db: Session, entry: PendingEntry, new_payload: Dict[str, Any], user: User) -> PendingEntry:
    if entry.status not in (WAITING, FAILED):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"This entry is {entry.status} and can no longer be changed.")
    if entry.attempts and entry.status == FAILED:
        # It may have reached Tally on an earlier try: refuse edits that could create a second, different voucher.
        _ensure_not_in_tally(entry)
    old = payload_of(entry)
    new_payload = {**new_payload, "company": entry.company}  # company cannot change
    entry.payload = json.dumps(new_payload)
    entry.status = WAITING
    entry.error = None
    entry.updated_at = datetime.now()
    db.commit()
    _audit(user.username, user.role, "OFFLINE_EDITED", entry,
           f"Edited waiting entry [{tag_of(entry)}]: {_summary_text(entry.kind, new_payload)}", old=old, new=new_payload)
    return entry


def cancel_entry(db: Session, entry: PendingEntry, user: User) -> PendingEntry:
    if entry.status not in (WAITING, FAILED):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"This entry is {entry.status} and cannot be deleted.")
    if entry.attempts:
        _ensure_not_in_tally(entry)
    entry.status = CANCELLED
    entry.updated_at = datetime.now()
    db.commit()
    if entry.kind == "bill":
        from backend.app.services import tds_register
        tds_register.void(db, tds_register.for_pending(db, entry.id), user, "saved entry deleted before posting")
    _audit(user.username, user.role, "OFFLINE_CANCELLED", entry,
           f"Deleted waiting entry before posting: {_summary_text(entry.kind, payload_of(entry))} [{tag_of(entry)}]")
    return entry


def _ensure_not_in_tally(entry: PendingEntry) -> None:
    """For entries tried before: refuse if Tally already has it (or cannot be asked)."""
    try:
        found = _already_in_tally(entry)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This entry was sent to Tally before. Open Tally Prime so TallyFlow can check it is not already there, then try again.",
        )
    if found:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"This entry is already in Tally Prime (narration contains {tag_of(entry)}). Post it to mark it done.",
        )


# ---------------------------------------------------------------------------
# posting
# ---------------------------------------------------------------------------
def _already_in_tally(entry: PendingEntry) -> bool:
    from src.tally_service import voucher_with_tag_exists
    return voucher_with_tag_exists(entry.company, entry_date(entry), tag_of(entry),
                                   host=tally_connection.canonical(entry.tally_host), port=entry.tally_port)


def _active_tally_matches(entry: PendingEntry) -> bool:
    host, port = tally_connection.get_active()          # saved as 127.0.0.1 by older versions: the same local Tally
    return tally_connection.same_tally(entry.tally_host, entry.tally_port, host, port)


def _credit_days(db: Session, entry: PendingEntry) -> Optional[int]:
    if entry.kind != "bill":
        return None
    from backend.app.services import credit_terms
    p = payload_of(entry)
    return credit_terms.resolve(db, entry.company, p.get("vendor", ""), p.get("credit_days"))


def _post_customer_entry(db: Session, entry: PendingEntry) -> Tuple[bool, str]:
    """Invoices / receipts saved offline: posted with the same checks as the screens."""
    from backend.app.services import customer_posting as cp
    p = payload_of(entry)
    creator = User(username=entry.created_by, role=entry.created_role)
    try:
        if entry.kind == "invoice":
            r = cp.post_invoice(db, cp.InvoiceRequest(**p), creator, tag_of(entry), invoice_no=p.get("invoice_no") or "", pending_id=entry.id)
        else:
            r = cp.post_receipt(db, cp.ReceiptRequest(**p), creator, tag_of(entry), pending_id=entry.id)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
            raise
        d = exc.detail
        return False, d.get("message", str(d)) if isinstance(d, dict) else str(d)
    return True, r["message"]


def _tds_kwargs(p: Dict[str, Any]) -> Dict[str, Any]:
    """TDS saved with the bill (see tds_register.queue_fields); nothing when no tax was deducted."""
    plan = p.get("tds_posting") or {}
    if not plan.get("tds_amount"):
        return {}
    return {"tds_ledger": plan["tds_ledger"], "tds_amount": float(plan["tds_amount"]), "tds_gross_up": bool(plan.get("gross_up"))}


def _post_to_tally(entry: PendingEntry, credit_days: Optional[int] = None, db: Optional[Session] = None) -> Tuple[bool, str]:
    """Send one entry to Tally using the normal bill / payment / invoice / receipt path."""
    if entry.kind in ("invoice", "receipt"):
        return _post_customer_entry(db, entry)
    p = payload_of(entry)
    tag = tag_of(entry)
    ids = p.get("attachment_ids") or []
    doc_note = f"[Doc: {', '.join(ids)}]" if ids else ""
    if entry.kind == "bill":
        try:
            existing = tally_gateway.find_existing_bill(entry.company, p["vendor"], p["ref"])
        except Exception:
            existing = None
        if existing:
            return False, (f"Bill #{p['ref']} from {p['vendor']} is already in Tally (dated {existing.get('date')}). "
                           "Change the bill number with Edit, or Delete this saved entry.")
        return tally_gateway.create_bill_transaction(
            company=entry.company,
            vendor=p["vendor"],
            ref=p["ref"],
            date=p["date"],
            amount=float(p["amount"]),
            item=p["item"],
            item_group=p.get("group") or "Fixed Assets",
            username=entry.created_by,
            role=entry.created_role,
            narration_tag=tag,
            extra_narration=f"{doc_note} {p.get('tds_note') or ''}".strip(),
            credit_days=credit_days,
            **_tds_kwargs(p),
            **bill_gst.kwargs(p.get("gst_amount"), p.get("tds") or {}, p.get("gst_kind")),
            item_lines=bill_gst.item_lines(p.get("lines")),
            **({"vendor_group": p["vendor_group"]} if p.get("vendor_group") else {}),
        )
    mode = p["payment_mode"]
    ok, msg, _meta = tally_gateway.create_payment_transaction(
        company=entry.company,
        ref=p.get("ref") or "On Account",
        vendor=p["vendor"],
        payment_mode=mode,
        payment_date=p["payment_date"],
        amount=float(p["amount"]),
        bank_account=p.get("bank_account"),
        instrument_ref=(p.get("instrument_ref") or None) if mode != "Cash" else None,
        username=entry.created_by,
        role=entry.created_role,
        instrument_date=p.get("instrument_date"),
        debit_group=p.get("debit_group") or "Sundry Creditors",
        narration_tag=tag,
        extra_narration=doc_note,
        bills=p.get("bills") or [],
    )
    return ok, msg


def post_entry(db: Session, entry: PendingEntry, actor: User) -> Dict[str, Any]:
    """Post one entry. Raises TallyWentOffline if Tally is not reachable."""
    if entry.status not in (WAITING, FAILED, POSTING):
        return to_dict(entry)
    if not _active_tally_matches(entry):
        entry.status = FAILED
        entry.error = (f"Saved for the Tally on {entry.tally_host}:{entry.tally_port}, but TallyFlow is now connected to "
                       f"{':'.join(map(str, tally_connection.get_active()))}. Choose that Tally in Settings to post it.")
        db.commit()
        return to_dict(entry)
    if not tally_gateway.is_tally_reachable():
        raise TallyWentOffline()

    # Tried before (or interrupted mid-way)? Ask Tally whether it already has it.
    if entry.attempts > 0 or entry.status == POSTING:
        try:
            if _already_in_tally(entry):
                _mark_posted(db, entry, actor, "Already in Tally Prime (found by its tag); not posted again.")
                return to_dict(entry)
        except ConnectionError:
            raise TallyWentOffline()

    entry.status = POSTING
    entry.attempts += 1
    entry.error = None
    db.commit()
    try:
        ok, msg = _post_to_tally(entry, _credit_days(db, entry), db)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
            entry.status = WAITING  # attempts > 0, so the next try first checks whether Tally got it
            db.commit()
            raise TallyWentOffline()
        ok, msg = False, str(exc.detail)
    except Exception as exc:  # unexpected: keep the entry, show the reason
        ok, msg = False, f"Unexpected error: {exc}"

    if ok:
        _mark_posted(db, entry, actor, msg)
    else:
        entry.status = FAILED
        entry.error = msg
        entry.updated_at = datetime.now()
        db.commit()
        _audit(actor.username, actor.role, "OFFLINE_POST_FAILED", entry,
               f"Could not post waiting entry [{tag_of(entry)}]: {msg}", ok=False)
    return to_dict(entry)


def _mark_posted(db: Session, entry: PendingEntry, actor: User, msg: str) -> None:
    entry.status = POSTED
    entry.error = None
    entry.result_message = msg
    entry.posted_at = datetime.now()
    entry.posted_by = actor.username
    db.commit()
    if entry.kind not in ("invoice", "receipt"):  # invoices / receipts: the posting recorded the folder
        try:  # voucher folder: Pending_TF-... becomes <Type>_Vch-<No> now that Tally has it
            from backend.app.models import Attachment
            from backend.app.services import voucher_folders
            p = payload_of(entry)
            if entry.kind == "bill":
                details = {"company": entry.company, "date": p.get("date"), "vendor": p.get("vendor"), "ref": p.get("ref"),
                           "item": p.get("item"), "group": p.get("group"), "amount": float(p.get("amount") or 0),
                           **(p.get("tds_details") or {})}
            else:
                from backend.app.routers.payments import payment_details
                details = payment_details(p, bool(p.get("confirm_over_limit")))
            atts = db.query(Attachment).filter(Attachment.pending_id == entry.id).all()
            creator = User(username=entry.created_by, role=entry.created_role)
            rec = voucher_folders.record(db, tag=tag_of(entry), company=entry.company, kind=entry.kind, details=details,
                                         user=creator, atts=atts, posted=True, pending_id=entry.id)
        except Exception:
            rec = None  # the posting itself succeeded; the folder can be refreshed later
        if entry.kind == "bill":
            try:  # the TDS decision saved with the bill becomes final now that the voucher is in Tally
                from backend.app.services import tds_register
                tds_register.mark_posted(db, pending_id=entry.id, voucher_tag=tag_of(entry),
                                         vch_type=getattr(rec, "vch_type", None), vch_no=getattr(rec, "vch_no", None))
            except Exception:
                db.rollback()
            p = payload_of(entry)
            note = gstin.save_after_posting(entry.company, p.get("vendor", ""), p.get("party_gstin"))
            if note:
                entry.result_message = f"{msg}{note}"
                db.commit()
    saved_at = entry.created_at.strftime("%d-%m-%Y %H:%M") if entry.created_at else "?"
    _audit(actor.username, actor.role, "OFFLINE_POSTED", entry,
           f"Posted to Tally (saved offline by {entry.created_by} at {saved_at}): "
           f"{_summary_text(entry.kind, payload_of(entry))} [{tag_of(entry)}]")


def post_order(entries: List[PendingEntry]) -> List[PendingEntry]:
    """Bills and invoices before payments and receipts; oldest first within each."""
    return sorted(entries, key=lambda e: (0 if e.kind in FIRST_KINDS else 1, e.created_at or datetime.min, e.id))


def post_all(db: Session, actor: User, ids: Optional[List[str]] = None) -> Dict[str, Any]:
    """Post every waiting/failed entry the user can see (or just `ids`)."""
    if not _post_lock.acquire(blocking=False):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Posting is already in progress. Please wait.")
    try:
        q = visible_query(db, actor).filter(PendingEntry.status.in_(OPEN_STATUSES))
        if ids:
            q = q.filter(PendingEntry.id.in_(ids))
        entries = post_order(q.all())
        results, stopped = [], False
        for entry in entries:
            if entry.kind == "receipt" and payload_of(entry).get("invoice_ref"):
                inv = waiting_invoice(db, entry.company, str(payload_of(entry).get("invoice_ref")))
                if inv is not None:
                    entry.status = FAILED
                    entry.error = f"Waiting for its invoice {payload_of(inv).get('invoice_no')} to be posted first."
                    db.commit()
                    results.append(to_dict(entry))
                    continue
            if entry.kind == "payment":
                # Its bill failed or is still waiting: posting the payment now would leave it unlinked.
                p = payload_of(entry)
                refs = [b.get("ref") for b in p.get("bills") or []] or [p.get("ref", "")]
                bill = next((w for w in (waiting_bill(db, entry.company, str(r)) for r in refs) if w is not None), None)
                if bill is not None and bill.id != entry.id:
                    entry.status = FAILED
                    entry.error = f"Waiting for its bill #{payload_of(bill).get('ref')} to be posted first."
                    db.commit()
                    results.append(to_dict(entry))
                    continue
            try:
                results.append(post_entry(db, entry, actor))
            except TallyWentOffline:
                stopped = True
                break
        posted = sum(1 for r in results if r["status"] == POSTED)
        failed = sum(1 for r in results if r["status"] == FAILED)
        if posted:
            tally_gateway.clear_read_cache()
        remaining = visible_query(db, actor).filter(PendingEntry.status.in_(OPEN_STATUSES)).count()
        return {"posted": posted, "failed": failed, "remaining": remaining,
                "stopped_offline": stopped, "results": results}
    finally:
        _post_lock.release()


def summary(db: Session, user: User) -> Dict[str, Any]:
    q = visible_query(db, user)
    waiting = q.filter(PendingEntry.status.in_((WAITING, POSTING))).count()
    failed = visible_query(db, user).filter(PendingEntry.status == FAILED).count()
    return {"waiting": waiting, "failed": failed, "total_open": waiting + failed,
            "tally_online": tally_gateway.is_tally_reachable()}
