"""Thread-safe gateway for Tally Prime Port 9000 XML communication and state synchronization."""

from __future__ import annotations

import datetime
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from fastapi import HTTPException, status
from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.app.config import settings
from src.audit_service import log_activity
from src import tally_connection
from src.tally_service import (
    check_tally_online,
    get_open_companies,
    get_master_ledgers,
    post_single_bill,
    update_bill_record,
    delete_bill_record,
    post_single_payment,
    ensure_master_ledger,
    set_ledger_pan,
    ensure_tally_group,
    get_vendor_statement,
    append_bill_to_excel,
    append_payment_to_excel,
)

# Global re-entrant lock to serialize all writes to Tally Prime & local JSON files
_tally_write_lock = threading.RLock()

# In-memory read cache with TTL: {cache_key: (timestamp, data)}
_read_cache: Dict[str, Tuple[float, Any]] = {}
CACHE_TTL_SECONDS = 5.0


def _tally_host() -> str:
    """Host of the Tally Prime currently selected (Settings / startup chooser)."""
    return tally_connection.get_active()[0]


def _tally_port() -> int:
    return tally_connection.get_active()[1]


def clear_read_cache() -> None:
    """Drop cached Tally reads, e.g. after switching to another Tally."""
    _read_cache.clear()


def is_tally_reachable() -> bool:
    """Verify if Tally Prime is running and responding on Port 9000."""
    try:
        return check_tally_online(host=_tally_host(), port=_tally_port())
    except Exception:
        return False


def ensure_tally_online() -> None:
    """Raise 503 Service Unavailable if Tally Prime is offline."""
    if not is_tally_reachable():
        hint = ""
        try:  # e.g. a different Tally is open on another port
            _, reason = tally_connection.tally_to_launch()
            if reason.startswith(("Another Tally", "The chosen Tally")):
                hint = " " + reason
        except Exception:
            pass
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Tally Prime is offline or unreachable on {_tally_host()}:{_tally_port()}. Make sure Tally Prime is running with its XML server enabled, or choose another Tally in Settings.{hint}",
        )


def execute_tally_write(func: Callable[..., Any], *args, **kwargs) -> Any:
    """Execute a write transaction to Tally Prime under the serialization lock."""
    ensure_tally_online()
    with _tally_write_lock:
        # Invalidate read cache on any write
        _read_cache.clear()
        try:
            return func(*args, **kwargs)
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Tally Prime transaction failed: {str(e)}",
            )
        finally:
            # The write itself reads Tally first (e.g. the paid-bill check) and that fills the cache with the
            # state from BEFORE the change. Clear again so the next list shows what Tally holds now.
            _read_cache.clear()


def execute_cached_read(cache_key: str, func: Callable[..., Any], ttl: float = CACHE_TTL_SECONDS, *args, **kwargs) -> Any:
    """Fetch read data with TTL caching to avoid overwhelming Tally's single-threaded XML engine."""
    now = time.time()
    if cache_key in _read_cache:
        cached_time, cached_val = _read_cache[cache_key]
        if (now - cached_time) < ttl:
            return cached_val

    ensure_tally_online()
    data = func(*args, **kwargs)
    _read_cache[cache_key] = (now, data)
    return data


# ---------------------------------------------------------------------------
# Last-known Tally data, so Add Bill / Pay Bill still work while Tally is
# offline (entries are then saved and posted later, see pending_queue).
# Kept per Tally (host:port) in <data dir>/.state/tally_snapshot.json.
# ---------------------------------------------------------------------------
_snapshot_lock = threading.Lock()
_snapshot: Optional[Dict[str, Dict[str, Any]]] = None


def _snapshot_file() -> Path:
    from src.app_paths import get_state_dir
    return get_state_dir() / "tally_snapshot.json"


def _snapshot_key(key: str) -> str:
    return f"{_tally_host()}:{_tally_port()}|{key}"


def _load_snapshot() -> Dict[str, Dict[str, Any]]:
    global _snapshot
    if _snapshot is None:
        import json
        try:
            _snapshot = json.loads(_snapshot_file().read_text(encoding="utf-8"))
            if not isinstance(_snapshot, dict):
                _snapshot = {}
        except (OSError, ValueError):
            _snapshot = {}
    return _snapshot


def remember(key: str, data: Any) -> None:
    """Store the latest data read from Tally (written to disk only when it changed)."""
    import json
    from datetime import datetime
    with _snapshot_lock:
        snap = _load_snapshot()
        full = _snapshot_key(key)
        old = snap.get(full)
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        if old and old.get("data") == data:
            old["as_of"] = now  # same data: just refresh the time in memory
            return
        snap[full] = {"as_of": now, "data": data}
        try:
            _snapshot_file().write_text(json.dumps(snap), encoding="utf-8")
        except OSError:
            pass


def last_known(key: str) -> Tuple[Any, Optional[str]]:
    """(data, "YYYY-MM-DD HH:MM") last read from the active Tally, or (None, None)."""
    with _snapshot_lock:
        entry = _load_snapshot().get(_snapshot_key(key))
    if not entry:
        return None, None
    return entry.get("data"), entry.get("as_of")


def fetch_open_companies_or_last_known() -> Tuple[List[str], Optional[str]]:
    """Open companies; when Tally is offline, the last list seen (as_of is set)."""
    try:
        comps = fetch_open_companies()
        if comps:
            remember("open_companies", comps)
        return comps, None
    except HTTPException:
        data, as_of = last_known("open_companies")
        return (list(data), as_of) if data else ([], None)


def fetch_masters_or_last_known(company: str) -> Tuple[Dict[str, Any], Optional[str]]:
    """Ledgers of `company`; when Tally is offline, the last copy seen. Raises if none."""
    try:
        data = fetch_masters(company)
        if data:
            remember(f"masters|{company.lower()}", data)
        return data, None
    except HTTPException:
        data, as_of = last_known(f"masters|{company.lower()}")
        if data is None:
            raise
        return data, as_of


def fetch_unpaid_bills_or_last_known(companies: List[str]) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Unpaid bills; when Tally is offline, the last list seen for each company."""
    try:
        bills = fetch_unpaid_bills(companies)
        for comp in companies:
            remember(f"unpaid|{comp.lower()}", [b for b in bills if str(b.get("company", comp)).lower() == comp.lower()])
        return bills, None
    except HTTPException:
        out: List[Dict[str, Any]] = []
        oldest: Optional[str] = None
        for comp in companies:
            data, as_of = last_known(f"unpaid|{comp.lower()}")
            if data:
                out.extend(data)
                oldest = as_of if oldest is None or (as_of and as_of < oldest) else oldest
        return out, oldest


# Gateway Facade Methods
def fetch_open_companies() -> List[str]:
    return execute_cached_read("open_companies", get_open_companies, ttl=3.0, host=_tally_host(), port=_tally_port())


def _not_open(company: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT,
                         detail=f"Company '{company}' is not open in Tally Prime. Open it in Tally and try again.")


def fetch_masters(company: str) -> Dict[str, Any]:
    try:
        return execute_cached_read(f"masters_{company}", get_master_ledgers, ttl=10.0, company=company, host=_tally_host(), port=_tally_port())
    except LookupError:
        raise _not_open(company)


def _company_unpaid(company: str) -> List[Dict[str, Any]]:
    from backend.app.services import unpaid_bills
    if company not in fetch_open_companies():
        raise _not_open(company)
    vendors = list(fetch_masters(company).get("vendors") or [])
    if not vendors:
        return []
    try:
        per_vendor = fetch_supplier_transactions(company, vendors)
    except LookupError:
        raise _not_open(company)
    except ConnectionError:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Tally Prime is offline or unreachable. Open Tally Prime and try again.")
    return unpaid_bills.from_transactions(company, per_vendor)


def fetch_unpaid_bills(companies: List[str]) -> List[Dict[str, Any]]:
    """Bills not fully paid, per company from ONE read of its vouchers (was 2+ requests per supplier)."""
    out: List[Dict[str, Any]] = []
    for company in companies:
        out.extend(execute_cached_read(f"unpaid_bills_{company}", _company_unpaid, ttl=5.0, company=company))
    return out


def _forget_company_reads(company: str) -> None:
    for key in [k for k in _read_cache if k in (f"unpaid_bills_{company}", f"unpaid_invoices_{company}")
                or k.startswith((f"supplier_tx_{company}_", f"customer_tx_{company}_", f"statement_{company}_", f"bank_entries|{company}|"))]:
        _read_cache.pop(key, None)


def open_bill_for_change(company: str, ref: str, action: str, vendor: Optional[str] = None) -> Dict[str, Any]:
    """The bill as Tally has it now, if it may be edited / deleted: not paid at all.
    Raises 409 when Tally has a payment against it (also one entered in Tally by hand).
    The bill is found by its number AND supplier: two suppliers can use the same bill number. Without a supplier,
    a number that several suppliers' open bills share is refused rather than guessed."""
    from backend.app.services import unpaid_bills
    _forget_company_reads(company)  # decide on a fresh read, never on a cached one
    want = lambda x: str(x or "").strip().lower()  # noqa: E731
    rows = [b for b in fetch_unpaid_bills([company]) if want(b.get("ref")) == want(ref)]
    if vendor and want(vendor):
        rows = [b for b in rows if want(b.get("vendor")) == want(vendor)]
    elif len(rows) > 1:
        names = ", ".join(sorted({str(b.get("vendor") or "?") for b in rows}))
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail=f"Bill '{ref}' is open for more than one supplier in Tally ({names}). "
                                   f"Open it from that supplier's line so the right bill is {action}.")
    row = rows[0] if rows else None
    problem = unpaid_bills.change_problem(row, ref, action)
    if problem:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=problem)
    return row


def create_bill_transaction(
    company: str,
    vendor: str,
    ref: str,
    date: str,
    amount: float,
    item: str,
    username: str,
    role: str = "admin",
    item_group: str = "Fixed Assets",
    narration_tag: str = "",
    extra_narration: str = "",
    credit_days: Optional[int] = None,
    tds_ledger: str = "",
    tds_amount: float = 0.0,
    tds_gross_up: bool = False,
    gst_lines: Optional[list] = None,
    item_lines: Optional[list] = None,
    vendor_group: Optional[str] = None,
) -> Tuple[bool, str]:
    def _call():
        open_comps = fetch_open_companies()
        target_company = company
        if open_comps:
            if company not in open_comps:
                # Check case-insensitive match
                # Same name ignoring case only: never a "similar" company ("TF Test Co" is not "TF Test Co 3").
                matched = [c for c in open_comps if c.strip().lower() == company.strip().lower()]
                if matched:
                    target_company = matched[0]
                else:
                    return False, f"Company '{company}' is not currently loaded in Tally Prime. Active companies: {', '.join(open_comps)}. Please open '{company}' in Tally Prime or select an active company."

        res = post_single_bill(
            company=target_company,
            date_str=date,
            vendor_name=vendor,
            vendor_group=vendor_group or "Sundry Creditors",
            item_name=item,
            item_group=item_group or "Fixed Assets",
            amount=amount,
            invoice_no=ref,
            host=_tally_host(),
            port=_tally_port(),
            narration_tag=narration_tag,
            extra_narration=extra_narration,
            credit_days=credit_days,
            tds_ledger=tds_ledger,
            tds_amount=tds_amount,
            tds_gross_up=tds_gross_up,
            gst_lines=gst_lines,
            item_lines=item_lines,
        )
        success = bool(res.get("success"))
        if success:
            msg = res.get("message") or f"Bill #{ref or 'N/A'} posted successfully to {target_company}."
            log_activity(
                username=username,
                role=role,
                action="BILL_CREATE",
                company=target_company,
                target_ref=ref or res.get("reference", "N/A"),
                new_values={
                    "vendor": vendor,
                    "ref": ref or res.get("reference", "N/A"),
                    "amount": float(amount),
                    "item": item,
                    "date": date,
                    **({"credit_days": int(credit_days)} if credit_days else {}),
                    **({"tds": float(tds_amount), "tds_ledger": tds_ledger} if tds_amount else {}),
                    **({"lines": [{"item": n, "group": g, "amount": float(a)} for n, g, a in item_lines]} if item_lines and len(item_lines) > 1 else {}),
                },
                diff_summary=f"Created Bill #{ref} for Rs. {float(amount):,.2f} ({vendor})"
                             + (f", TDS Rs. {float(tds_amount):,.2f} deducted" if tds_amount else ""),
            )
            append_bill_to_excel(
                date_val=date,
                item_name=item if not (item_lines and len(item_lines) > 1) else f"{item_lines[0][0]} + {len(item_lines) - 1} more",
                vendor_name=vendor,
                amount=amount,
                company=target_company,
            )
        else:
            raw_err = res.get("line_error") or res.get("message")
            if not raw_err:
                raw_err = "Tally rejected the voucher entry."

            if "SVCurrentCompany" in raw_err:
                msg = f"Company '{target_company}' is not open in Tally Prime. Active companies: {', '.join(open_comps) if open_comps else 'None'}. Please open '{target_company}' in Tally Prime."
            elif any(w in raw_err.lower() for w in ["date", "period", "financial year"]):
                msg = (
                    f"Voucher date '{date}' was rejected by Tally Prime for '{target_company}'. "
                    f"Check that the date is not before the company's 'Books beginning from' date and is inside its financial year "
                    f"(press Alt+F2 in Tally Prime to view Current Period)."
                    + ("" if "out of range" in raw_err.lower() else " In Educational Mode (TallyPrime EDU) only the 1st, 2nd or 31st of a month is accepted.")
                )
            else:
                msg = f"Failed to post bill to {target_company}: {raw_err}"

        return success, msg
    return execute_tally_write(_call)


def update_bill_transaction(
    company: str,
    orig_ref: str,
    vendor: str,
    date: str,
    amount: float,
    item: str,
    username: str,
    role: str = "admin",
    item_group: str = "Fixed Assets",
    narration_tag: str = "",
    credit_days: Optional[int] = None,
    extra_narration: str = "",
    tds_ledger: str = "",
    tds_amount: float = 0.0,
    tds_gross_up: bool = False,
    gst_lines: Optional[list] = None,
    item_lines: Optional[list] = None,
    orig_vendor: Optional[str] = None,
) -> Tuple[bool, str]:
    def _call():
        try:
            bill = open_bill_for_change(company, orig_ref, "edited", orig_vendor)
        except HTTPException as exc:
            return False, str(exc.detail)
        old_vch_date = bill.get("date", "")
        old_vch_no = bill.get("voucher_no", "")
        old_amount = bill.get("amount", 0.0)
        old_vendor = bill.get("vendor", "")
        old_item = bill.get("item", "")
        if not bill.get("master_id"):
            return False, f"Could not identify bill '{orig_ref}' exactly in Tally; change it in Tally."

        success, msg = update_bill_record(
            company=company,
            old_bill_ref=orig_ref,
            old_vch_date=old_vch_date,
            old_vch_no=old_vch_no,
            new_vendor=vendor,
            new_item=item,
            new_category=item_group or "Fixed Assets",
            new_amount=amount,
            new_date=date,
            new_bill_ref=orig_ref,
            host=_tally_host(),
            port=_tally_port(),
            narration_tag=narration_tag,
            credit_days=credit_days,
            old_master_id=bill["master_id"],
            extra_narration=extra_narration,
            tds_ledger=tds_ledger,
            tds_amount=tds_amount,
            tds_gross_up=tds_gross_up,
            gst_lines=gst_lines,
            item_lines=item_lines,
        )
        if success:
            log_activity(
                username=username,
                role=role,
                action="BILL_EDIT",
                company=company,
                target_ref=orig_ref,
                old_values={"vendor": old_vendor, "amount": old_amount, "item": old_item, "date": old_vch_date},
                new_values={"vendor": vendor, "amount": amount, "item": item, "date": date,
                            **({"tds": float(tds_amount), "tds_ledger": tds_ledger} if tds_amount else {})},
                diff_summary=f"Updated Bill #{orig_ref}: {msg}",
            )
        return success, msg
    return execute_tally_write(_call)


def delete_bill_transaction(
    company: str,
    ref: str,
    reason: str,
    username: str,
    role: str = "admin",
    vendor: Optional[str] = None,
) -> Tuple[bool, str]:
    def _call():
        try:
            bill = open_bill_for_change(company, ref, "deleted", vendor)
        except HTTPException as exc:
            return False, str(exc.detail)
        vch_date = bill.get("date", "")
        vch_no = bill.get("voucher_no", "")
        amt = bill.get("amount", 0.0)
        bill_vendor = bill.get("vendor", "")
        if not bill.get("master_id"):
            return False, f"Could not identify bill '{ref}' exactly in Tally; delete it in Tally."

        success, msg = delete_bill_record(
            company=company,
            bill_ref=ref,
            vch_date=vch_date,
            vch_no=vch_no,
            host=_tally_host(),
            port=_tally_port(),
            master_id=bill["master_id"],
        )
        if success:
            log_activity(
                username=username,
                role=role,
                action="BILL_DELETE",
                company=company,
                target_ref=ref,
                old_values={"vendor": bill_vendor, "amount": amt, "ref": ref, "date": vch_date},
                diff_summary=f"Permanently deleted Bill #{ref} for Rs. {amt:,.2f} ({reason or 'N/A'})",
            )
        return success, msg
    return execute_tally_write(_call)


def create_payment_transaction(
    company: str,
    ref: str,
    vendor: str,
    payment_mode: str,
    payment_date: str,
    amount: float,
    bank_account: Optional[str],
    instrument_ref: Optional[str],
    username: str,
    role: str = "customer",
    instrument_date: Optional[str] = None,
    debit_group: Optional[str] = "Sundry Creditors",
    narration_tag: str = "",
    extra_narration: str = "",
    bills: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[bool, str, Dict[str, Any]]:
    def _call():
        clean_mode = "Cash" if "Cash" in payment_mode else ("UPI" if "UPI" in payment_mode else ("Cheque" if "Cheque" in payment_mode else "Net Banking"))
        account_ledger = "Cash" if clean_mode == "Cash" else (bank_account or "Bank Accounts")
        res = post_single_payment(
            company=company,
            date_str=payment_date,
            vendor_name=vendor,
            amount=amount,
            payment_mode=clean_mode,
            bank_or_cash_ledger=account_ledger,
            cheque_no=instrument_ref or "",
            cheque_date_str=instrument_date or payment_date,
            linked_bill_ref=ref,
            debit_group=debit_group or "Sundry Creditors",
            host=_tally_host(),
            port=_tally_port(),
            narration_tag=narration_tag,
            extra_narration=extra_narration,
            bill_allocations=[(b["ref"], b["amount"]) for b in bills or []],
        )
        success = bool(res.get("success"))
        raw_err = res.get("line_error") or res.get("message") or "Tally rejected payment voucher"
        if not success:
            if any(w in str(raw_err).lower() for w in ["date", "period", "financial year"]):
                msg = (
                    f"Payment date '{payment_date}' was rejected by Tally Prime for '{company}'. "
                    f"Check that the date is not before the company's 'Books beginning from' date and is inside its financial year "
                    f"(press Alt+F2 in Tally Prime)."
                    + ("" if "out of range" in str(raw_err).lower() else " In Educational Mode (TallyPrime EDU) only the 1st, 2nd or 31st of a month is accepted.")
                )
            else:
                msg = f"Failed to record payment: {raw_err}"
        else:
            msg = res.get("message") or "Payment recorded successfully"
        if success:
            adv_part = float(res.get("advance_amount") or 0.0)
            cleared_part = float(res.get("bill_cleared_amount") or amount)
            diff_msg = f"Paid Rs. {float(amount):,.2f} to {vendor} ({clean_mode}) [Bill #{ref or 'General'}]"
            if adv_part > 0:
                diff_msg = f"Smart Split Payment: Rs. {cleared_part:,.2f} cleared against Bill #{ref} + Rs. {adv_part:,.2f} Advance to {vendor}"

            log_activity(
                username=username,
                role=role,
                action="PAYMENT_RECORDED",
                company=company,
                target_ref=ref or res.get("voucher_no", "N/A"),
                new_values={
                    "vendor": vendor,
                    "amount": float(amount),
                    "mode": clean_mode,
                    "account": account_ledger,
                    "cleared_amount": cleared_part,
                    "advance_amount": adv_part,
                    "cheque_no": instrument_ref or "",
                    "cheque_date": instrument_date or payment_date,
                },
                diff_summary=diff_msg,
            )
            append_payment_to_excel(
                date_val=payment_date,
                vendor_name=vendor,
                bank_or_cash=account_ledger,
                amount=amount,
                company=company,
            )
        return success, msg, res
    return execute_tally_write(_call)


def create_bank_ledger_transaction(company: str, bank_name: str, username: str, role: str = "admin") -> bool:
    def _call():
        res = ensure_master_ledger(
            company=company,
            ledger_name=bank_name,
            parent_group="Bank Accounts",
            host=_tally_host(),
            port=_tally_port(),
        )
        success = bool(res.get("success") or res.get("errors") == 0)
        return success
    return execute_tally_write(_call)


def create_ledger_transaction(company: str, ledger_name: str, parent_group: str, username: str, role: str = "admin") -> bool:
    def _call():
        res = ensure_master_ledger(
            company=company,
            ledger_name=ledger_name,
            parent_group=parent_group,
            host=_tally_host(),
            port=_tally_port(),
        )
        success = bool(res.get("success") or res.get("errors") == 0)
        return success
    return execute_tally_write(_call)


def set_supplier_pan_transaction(company: str, supplier: str, pan: str) -> Tuple[bool, str]:
    """Write the PAN into the supplier's Tally ledger. Optional; unverified on a live Tally (see set_ledger_pan)."""
    def _call():
        res = set_ledger_pan(company=company, ledger_name=supplier, pan=pan, host=_tally_host(), port=_tally_port())
        ok = bool(res.get("success") or (res.get("errors") == 0 and (res.get("altered") or 0) > 0))
        return ok, ("PAN saved in the Tally ledger." if ok else
                    f"Tally did not accept the PAN: {res.get('line_error') or 'no details'}")
    return execute_tally_write(_call)


def set_party_gstin_transaction(company: str, party: str, gstin: str, only_if_missing: bool = False) -> Tuple[bool, str]:
    """Save a vendor's / customer's GST number on the Tally ledger. (ok, reason when not)."""
    def _call():
        from src.tally_service import set_ledger_gstin
        res = set_ledger_gstin(company, party, gstin, host=_tally_host(), port=_tally_port(), only_if_missing=only_if_missing)
        ok = bool(res.get("success") or (res.get("errors") == 0 and (res.get("altered") or 0) > 0))
        return ok, "" if ok else (res.get("line_error") or "Tally did not accept it")
    out = execute_tally_write(_call)
    _forget_company_reads(company)
    return out


def create_group_transaction(company: str, group_name: str, parent_group: str, username: str, role: str = "admin") -> bool:
    def _call():
        res = ensure_tally_group(
            company=company,
            group_name=group_name,
            parent_group=parent_group,
            host=_tally_host(),
            port=_tally_port(),
        )
        success = bool(res.get("success") or res.get("errors") == 0)
        return success
    return execute_tally_write(_call)


def fetch_vendor_statement(company: str, vendor: str) -> Dict[str, Any]:
    try:
        return execute_cached_read(
            f"statement_{company}_{vendor}",
            get_vendor_statement,
            ttl=10.0,
            company=company,
            vendor_name=vendor,
            host=_tally_host(),
            port=_tally_port(),
        )
    except LookupError:
        raise _not_open(company)


def _norm_ref(ref: Any) -> str:
    return "".join(str(ref or "").split()).lower()


def find_existing_bill(company: str, vendor: str, ref: str) -> Optional[Dict[str, Any]]:
    """A bill already in Tally from `vendor` with bill number `ref` (paid or not), else None.

    Matches the voucher's Reference or a bill-wise reference name, ignoring case
    and spaces. Used to warn before posting the same supplier bill twice.
    """
    wanted = _norm_ref(ref)
    if not wanted or not vendor.strip():
        return None
    statement = fetch_vendor_statement(company, vendor.strip())
    for t in statement.get("transactions", []) or []:
        if float(t.get("bill_amount") or 0) <= 0:
            continue  # payments
        names = [t.get("ref")] + [a.get("name") for a in t.get("allocations", []) or []]
        if any(_norm_ref(n) == wanted for n in names if n):
            return {"date": t.get("date"), "amount": float(t.get("bill_amount") or 0),
                    "voucher_no": t.get("voucher_no"), "ref": t.get("ref") or ref}
    return None


def fetch_supplier_transactions(company: str, vendors: List[str]) -> Dict[str, List[Dict[str, Any]]]:
    """All bills and payments of these suppliers, one Tally request (Reports)."""
    from src.tally_service import get_supplier_transactions
    key = f"supplier_tx_{company}_{hash(tuple(sorted(vendors)))}"
    return execute_cached_read(key, get_supplier_transactions, ttl=10.0, company=company, vendors=vendors,
                               host=_tally_host(), port=_tally_port())


def fetch_supplier_vouchers_for_tds(company: str, vendors: List[str]) -> Dict[str, List[Dict[str, Any]]]:
    """The vouchers of these supplier ledgers for the TDS year totals.

    Cached for 30 s (the TDS panel asks again after every change) and cleared by any write to Tally. Raises
    ConnectionError / LookupError when Tally is offline or the company is not open; the caller then falls back
    to TallyFlow's own register.
    """
    from src.tally_service import get_supplier_transactions
    key = f"tds_supplier_tx_{company}_{hash(tuple(sorted(v.strip().lower() for v in vendors)))}"
    return execute_cached_read(key, get_supplier_transactions, ttl=30.0, company=company, vendors=vendors,
                               host=_tally_host(), port=_tally_port())


# ---------------------------------------------------------------------------- customers (debtors)

def fetch_customer_transactions(company: str, customers: List[str]) -> Dict[str, List[Dict[str, Any]]]:
    """All invoices and receipts of these customers, one Tally request."""
    from src.tally_service import get_supplier_transactions
    key = f"customer_tx_{company}_{hash(tuple(sorted(customers)))}"
    try:
        return execute_cached_read(key, get_supplier_transactions, ttl=10.0, company=company, vendors=customers,
                                   host=_tally_host(), port=_tally_port(), side="customer")
    except LookupError:
        raise _not_open(company)
    except ConnectionError:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Tally Prime is offline or unreachable. Open Tally Prime and try again.")


def _company_unpaid_invoices(company: str) -> List[Dict[str, Any]]:
    from backend.app.services import unpaid_bills
    if company not in fetch_open_companies():
        raise _not_open(company)
    customers = list(fetch_masters(company).get("customers") or [])
    if not customers:
        return []
    return unpaid_bills.from_transactions(company, fetch_customer_transactions(company, customers), groups={})


def fetch_unpaid_invoices(companies: List[str]) -> List[Dict[str, Any]]:
    """Sales invoices not fully received, per company from ONE read of its vouchers."""
    out: List[Dict[str, Any]] = []
    for company in companies:
        out.extend(execute_cached_read(f"unpaid_invoices_{company}", _company_unpaid_invoices, ttl=5.0, company=company))
    return out


def fetch_books_from(company: str) -> str:
    """The date the company's books begin (YYYY-MM-DD), '' when unknown (Tally says nothing, or is not reachable)."""
    from src.tally_service import get_books_from
    try:
        return execute_cached_read(f"books_from_{company}", get_books_from, ttl=300.0, company=company, host=_tally_host(), port=_tally_port()) or ""
    except Exception:  # noqa: BLE001 - only a hint for the check; never stops an import
        return ""


def forget_company_reads(company: str) -> None:
    _forget_company_reads(company)


def fetch_gst_vouchers(company: str, date_from: str, date_to: str) -> List[Dict[str, Any]]:
    """Vouchers with their ledger lines for the GST summary (see tally_service.get_gst_vouchers)."""
    from src.tally_service import get_gst_vouchers
    out: List[Dict[str, Any]] = []
    this_month = datetime.date.today().replace(day=1).isoformat()
    for a, b in month_chunks(date_from, date_to):
        # A big company: Tally sends about 1,000 vouchers a second, so a whole year in one request can run past any time limit
        # and keeps Tally busy the whole while. One month at a time each has its own limit; months already over are kept for two
        # minutes (posting through TallyFlow clears them), the month in progress for ten seconds.
        out += execute_cached_read(f"gst_{company}_{a}_{b}", get_gst_vouchers, ttl=(120.0 if b < this_month else 10.0), company=company,
                                   date_from=a, date_to=b, host=_tally_host(), port=_tally_port())
    return out


def month_chunks(date_from: str, date_to: str) -> List[Tuple[str, str]]:
    """YYYY-MM-DD period -> [(first, last)] one pair for each calendar month it touches (the first and last cut to the period)."""
    start, end = datetime.date.fromisoformat(date_from), datetime.date.fromisoformat(date_to)
    out: List[Tuple[str, str]] = []
    while start <= end:
        nxt = (start.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
        out.append((start.isoformat(), min(end, nxt - datetime.timedelta(days=1)).isoformat()))
        start = nxt
    return out


_pl_locks: Dict[str, threading.Lock] = {}


def fetch_profit_loss_data(company: str, date_from: str, date_to: str) -> Dict[str, Any]:
    """Tally's Profit & Loss + Balance Sheet reports for the period. One report at a time per company (a big report
    keeps Tally busy, and posting waits behind it), cached for 15 seconds."""
    from src.tally_service import get_profit_loss_data
    lock = _pl_locks.setdefault(company, threading.Lock())
    with lock:
        try:
            return execute_cached_read(f"pl_{company}_{date_from}_{date_to}", get_profit_loss_data, ttl=15.0, company=company,
                                       date_from=date_from, date_to=date_to, host=_tally_host(), port=_tally_port())
        except LookupError:
            raise _not_open(company)
        except ConnectionError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


def fetch_trial_balance_xml(company: str, date_from: str, date_to: str) -> str:
    """Tally's own Trial Balance report for the period (closing Debit / Credit). One report at a time per company."""
    from src.tally_service import _report_xml
    lock = _pl_locks.setdefault(company, threading.Lock())

    def _read(company, date_from, date_to, host, port):
        if company not in fetch_open_companies():
            raise LookupError(company)
        return _report_xml("Trial Balance", company, date_from, date_to, host, port)
    with lock:
        try:
            return execute_cached_read(f"tb_{company}_{date_from}_{date_to}", _read, ttl=15.0, company=company,
                                       date_from=date_from, date_to=date_to, host=_tally_host(), port=_tally_port())
        except LookupError:
            raise _not_open(company)
        except ConnectionError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


def fetch_ledger_parents(company: str) -> Dict[str, str]:
    from src.tally_service import get_ledger_parents
    return execute_cached_read(f"ledger_parents_{company}", get_ledger_parents, ttl=60.0, company=company,
                               host=_tally_host(), port=_tally_port())


def fetch_group_list(company: str) -> List[Tuple[str, str]]:
    from src.tally_service import _group_list
    return execute_cached_read(f"groups_{company}", _group_list, ttl=60.0, company=company, host=_tally_host(), port=_tally_port())


def pay_tds_challan_transaction(company: str, date: str, bank: str, lines: list, challan_no: str, month_label: str,
                                username: str, role: str) -> Tuple[bool, str, Dict[str, Any]]:
    """Post the TDS challan payment to Tally (Dr TDS Payable ledgers, Cr bank) and write it to the audit log."""
    from src.tally_service import post_tds_challan

    def _call():
        res = post_tds_challan(company, date, bank, lines, challan_no=challan_no,
                               narration=f"TDS deducted in {month_label} paid to the government" + (f" (challan {challan_no})" if challan_no else ""),
                               host=_tally_host(), port=_tally_port())
        ok = bool(res.get("success"))
        if ok:
            log_activity(username=username, role=role, action="TDS_CHALLAN_PAID", company=company, target_ref=challan_no or month_label,
                         new_values={"month": month_label, "bank": bank, "amount": res.get("amount"), "lines": [[n, float(a)] for n, a in lines]},
                         diff_summary=f"Paid TDS of {month_label} Rs. {float(res.get('amount') or 0):,.2f} from {bank}" + (f", challan {challan_no}" if challan_no else ""))
        return ok, (res.get("message") or ("TDS payment posted to Tally." if ok else "Tally did not accept the TDS payment.")), res
    return execute_tally_write(_call)


def pay_gst_transaction(company: str, date: str, setoff_dr: list, setoff_cr: list, cash_lines: list, bank: str, challan_no: str,
                        month_label: str, username: str, role: str) -> Tuple[bool, str, Dict[str, Any]]:
    """Post a month's GST set-off journal and cash payment to Tally and write it to the audit log."""
    from src.tally_service import post_gst_payment

    def _call():
        res = post_gst_payment(company, date, setoff_dr, setoff_cr, cash_lines, bank, challan_no=challan_no, month_label=month_label,
                               host=_tally_host(), port=_tally_port())
        ok = bool(res.get("success"))
        if ok:
            log_activity(username=username, role=role, action="GST_PAID", company=company, target_ref=challan_no or month_label,
                         new_values={"month": month_label, "bank": bank, "setoff": res.get("setoff"), "cash": res.get("cash"),
                                     "journal": res.get("journal_id"), "payment": res.get("payment_id")},
                         diff_summary=f"GST of {month_label}: set off Rs. {float(res.get('setoff') or 0):,.2f}, paid Rs. {float(res.get('cash') or 0):,.2f}"
                                      + (f" from {bank}, challan {challan_no}" if res.get("cash") else ""))
        return ok, res.get("message") or ("GST posted to Tally." if ok else "Tally did not accept the GST payment."), res
    return execute_tally_write(_call)


def undo_gst_transaction(company: str, date: str, journal_id: str, payment_id: str, month_label: str, username: str, role: str) -> Tuple[bool, str]:
    """Delete a month's GST payment and set-off from Tally (by MasterID) and write it to the audit log."""
    from src.tally_service import delete_single_voucher

    def _call():
        for vtype, mid in (("Payment", payment_id), ("Journal", journal_id)):
            if mid:
                res = delete_single_voucher(company, date, vtype, "", _tally_host(), _tally_port(), master_id=str(mid))
                if not res.get("success"):
                    return False, f"Tally did not delete the GST {vtype.lower()}: {res.get('line_error') or res.get('message') or 'unknown reason'}"
        log_activity(username=username, role=role, action="GST_PAYMENT_UNDONE", company=company, target_ref=month_label,
                     new_values={"journal": journal_id, "payment": payment_id}, diff_summary=f"GST payment of {month_label} removed from Tally")
        return True, "Removed from Tally."
    return execute_tally_write(_call)
