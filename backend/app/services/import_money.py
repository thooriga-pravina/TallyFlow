"""Excel import of payments and receipts (one row = one voucher). The file handling, screen and posting loop are in
excel_import.py; here are the checks, and posting / undo through the same code as Pay Bill and Receive Payment."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List

from fastapi import HTTPException

from backend.app.models import PendingEntry
from backend.app.services import tally_gateway

KINDS = ("payment", "receipt")
EDITABLE = {"date", "party", "ref", "amount", "mode", "bank_account", "instrument_ref", "instrument_date"}
RECEIPT_EXTRA = {"tds_amount", "writeoff_amount", "roundoff_amount"}
_MODES = {"cash": "Cash", "upi": "UPI", "cheque": "Bank Cheque", "bankcheque": "Bank Cheque", "chq": "Bank Cheque",
          "neft": "Net Banking (NEFT)", "rtgs": "Net Banking (NEFT)", "neft/rtgs": "Net Banking (NEFT)", "netbanking": "Net Banking (NEFT)",
          "netbanking(neft)": "Net Banking (NEFT)", "imps": "Net Banking (NEFT)", "banktransfer": "Net Banking (NEFT)"}


def _key(s: Any) -> str:
    return " ".join(str(s or "").split()).lower()


def _ref_key(s: Any) -> str:
    return "".join(str(s or "").split()).lstrip("#").lower()


def mode_of(value: Any) -> str:
    """The screens' name of the payment mode, '' when it is not one."""
    return _MODES.get("".join(str(value or "").split()).lower(), "")


def _rupees(x: float) -> str:
    return f"Rs. {x:,.2f}"


def _why(exc: HTTPException) -> str:
    return exc.detail if isinstance(exc.detail, str) else (exc.detail or {}).get("message", "refused")


def load(ctx: Any, docs: List[Dict[str, Any]]) -> None:
    """What the checks need from Tally, read once."""
    m = tally_gateway.fetch_masters(ctx.company)
    ctx.banks = {_key(b): b for b in m.get("bank_ledgers") or []}
    ctx.cash_names = {_key(c) for c in m.get("cash") or [] if c} | {"cash"}
    names = sorted({ctx.resolve(d.get("party"))[0] for d in docs if ctx.resolve(d.get("party"))[0]})
    if ctx.kind == "payment":
        tally_gateway.forget_company_reads(ctx.company)
        rows = tally_gateway.fetch_unpaid_bills([ctx.company])
        txs = tally_gateway.fetch_supplier_transactions(ctx.company, names) if names else {}
    else:
        tally_gateway.forget_company_reads(ctx.company)
        rows = tally_gateway.fetch_unpaid_invoices([ctx.company])
        txs = tally_gateway.fetch_customer_transactions(ctx.company, names) if names else {}
    ctx.open: Dict[tuple, float] = {}
    for r in rows:
        k = (_key(r.get("vendor")), _ref_key(r.get("ref")))
        ctx.open[k] = round(ctx.open.get(k, 0.0) + float(r.get("amount") or 0), 2)
    ctx.txs = {_key(n): t for n, t in (txs or {}).items()}


def same_entry(a: Dict[str, Any], b: Dict[str, Any], party_a: str, party_b: str) -> bool:
    """Two rows that would record the same money twice."""
    return (party_a == party_b and _ref_key(a.get("ref")) == _ref_key(b.get("ref")) and a.get("date") == b.get("date")
            and abs(float(a.get("amount") or 0) - float(b.get("amount") or 0)) < 0.005
            and _key(a.get("instrument_ref")) == _key(b.get("instrument_ref")))


def _settles(d: Dict[str, Any]) -> float:
    """How much of the bill / invoice a row closes."""
    return round(float(d.get("amount") or 0) + float(d.get("tds_amount") or 0) + float(d.get("writeoff_amount") or 0)
                 - float(d.get("roundoff_amount") or 0), 2)


def check(ctx: Any, data: Dict[str, Any], earlier: List[Dict[str, Any]], P, C, I, preview: Dict[str, Any]) -> None:
    """`earlier`: the rows above this one in the file that are going to be posted."""
    paying = ctx.kind == "payment"
    who, word, doc = ("Supplier", "payment", "bill") if paying else ("Customer", "receipt", "invoice")
    preview["new"] = []
    name, how = ctx.resolve(data.get("party"))
    preview["party"] = name or data.get("party")
    if not data.get("party"):
        P(f"The {who.lower()} name is missing.")
    elif not name:
        near = ctx.closest(data["party"])
        P(f"{who} '{data['party']}' is not in Tally." + (f" Did you mean: {', '.join(near)}?" if near else "") + " Correct the name with Edit.")
    elif how == "memory":
        I(f"'{data['party']}' is read as '{name}' (chosen in an earlier import).")
    amount = float(data.get("amount") or 0)
    if not amount > 0:
        P("The amount is missing or not more than 0.")
    mode = data.get("mode")
    if not mode:
        P("How it was paid is missing or not one of Cash, UPI, Cheque, NEFT.")
        return
    from backend.app.routers.payments import validate_instrument
    try:
        validate_instrument(SimpleNamespace(payment_mode=mode, instrument_ref=data.get("instrument_ref"), bank_account=data.get("bank_account")))
    except HTTPException as exc:
        P(_why(exc) + ".")
    bank = data.get("bank_account")
    if mode != "Cash" and bank and _key(bank) not in ctx.banks:
        P(f"'{bank}' is not a bank ledger in Tally. Use one of: {', '.join(ctx.banks.values()) or 'none (create it in Tally)'}.")
    ref = data.get("ref") or ""
    if not name or not amount > 0 or not data.get("date"):
        if paying and not ref:
            P("The bill number is missing: advance payments are not allowed.")
        return

    day = data["date"].replace("-", "")
    before = [o for o in earlier if ctx.resolve(o.get("party"))[0] == name]
    against = [o for o in before if _ref_key(o.get("ref")) == _ref_key(ref)]
    for t in ctx.txs.get(_key(name), []):
        names = [_ref_key(a.get("name")) for a in t.get("allocations") or []]
        if (float(t.get("bill_amount") or 0) <= 0 and abs(float(t.get("paid_amount") or 0) - amount) < 0.005 and str(t.get("date")) == day
                and (_ref_key(ref) in names if ref else True)):
            P(f"A {word} of {_rupees(amount)} on this date{f' against {doc} {ref}' if ref else ''} is already in Tally, so it is not posted again. "
              f"If it really is a second one, enter it on the {'Pay Bill' if paying else 'Receive Payment'} screen.")
            break
    for e in ctx.db.query(PendingEntry).filter(PendingEntry.kind == ctx.kind, PendingEntry.status.in_(("waiting", "failed", "posting"))).all():
        from backend.app.services import pending_queue
        p = pending_queue.payload_of(e)
        if (e.company.strip().lower() == ctx.company.strip().lower() and _key(p.get("vendor") or p.get("customer")) == _key(name)
                and _ref_key(p.get("ref") or p.get("invoice_ref")) == _ref_key(ref) and abs(float(p.get("amount") or 0) - amount) < 0.005):
            P(f"This {word} is already saved in Pending, waiting for Tally.")
            break

    due = ctx.open.get((_key(name), _ref_key(ref))) if ref else None
    used = round(sum(_settles(o) for o in against), 2)
    if paying:
        if not ref:
            P("The bill number is missing: advance payments are not allowed.")
        elif due is None:
            P(f"Bill {ref} of {name} is not an unpaid bill in Tally (already paid, or not there). Advance payments are not allowed.")
        elif amount > due - used + 0.004:
            P(f"Bill {ref} has only {_rupees(max(0.0, due - used))} left to pay" + (" after the rows above" if used else "") + ".")
        if mode == "Cash":
            from backend.app.services import cash_limit
            rule = cash_limit.get_rule(ctx.db)
            err = cash_limit.single_limit_error(rule, amount)
            if err:
                P(err)
            elif rule["day_notice"]:
                paid, _checked = cash_limit.cash_paid_on_day(ctx.db, ctx.company, name, data["date"])
                paid += sum(float(o.get("amount") or 0) for o in before if o.get("mode") == "Cash" and o.get("date") == data["date"])
                if paid + amount > rule["day_limit"] + 0.001:
                    P(f"Cash to {name} on this day would be {_rupees(paid + amount)}, above the day limit of {_rupees(rule['day_limit'])}. "
                      "Enter it on the Pay Bill screen, where you can confirm the notice, or pay by bank.")
        return

    from backend.app.services import receipts
    invoice = None
    if ref:
        if due is None:
            P(f"Invoice {ref} of {name} is not open in Tally (already received in full, or not there).")
            return
        invoice = {"amount": round(due - used, 2)}
    else:
        C("No invoice number: this is recorded as an advance (money on account).")
    try:
        receipts.check_amounts(amount, float(data.get("tds_amount") or 0), float(data.get("writeoff_amount") or 0), invoice, ref,
                               receipts.get_rules(ctx.db), roundoff=float(data.get("roundoff_amount") or 0))
        if mode == "Cash":
            already = receipts.cash_received_on(ctx.txs.get(_key(name), []), data["date"], ctx.cash_names)
            already += sum(float(o.get("amount") or 0) for o in before if o.get("mode") == "Cash" and o.get("date") == data["date"])
            receipts.check_cash(amount, already, name, f"{day[6:]}-{day[4:6]}-{day[:4]}")
    except HTTPException as exc:
        P(_why(exc))


def post(db: Any, user: Any, ctx: Any, company: str, data: Dict[str, Any], party: str) -> Dict[str, Any]:
    """Post one row exactly as the Pay Bill / Receive Payment screen does (queued when Tally went offline)."""
    mode = data["mode"]
    bank = None if mode == "Cash" else ctx.banks.get(_key(data.get("bank_account")), data.get("bank_account"))
    common = {"company": company, "amount": data["amount"], "bank_account": bank,
              "instrument_ref": None if mode == "Cash" else (data.get("instrument_ref") or None),
              "instrument_date": data.get("instrument_date") if mode == "Bank Cheque" else None}
    if ctx.kind == "payment":
        from backend.app.routers.payments import record_payment
        from backend.app.schemas import PaymentRequest
        req = PaymentRequest(vendor=party, ref=data["ref"], payment_mode=mode, payment_date=data["date"], **common)
        return record_payment(req, current_user=user, db=db).model_dump()
    from backend.app.routers.customers import receive_payment
    from backend.app.services.customer_posting import ReceiptRequest
    req = ReceiptRequest(customer=party, invoice_ref=data.get("ref") or "", receipt_mode=mode, receipt_date=data["date"],
                         **{k: float(data.get(k) or 0) for k in RECEIPT_EXTRA}, **common)
    return receive_payment(req, current_user=user, db=db)


def undo(db: Any, user: Any, kind: str, company: str, party: str, tag: str, reason: str) -> None:
    """Delete the voucher this row posted: found in Tally by the TallyFlow id in its narration, deleted by its MasterID."""
    from backend.app.services import customer_changes, payment_changes
    module = payment_changes if kind == "payment" else customer_changes
    txs = module.fresh_transactions(company, party)
    raw = next((t for t in txs if tag and tag in str(t.get("narration") or "") and float(t.get("paid_amount") or 0) > 0), None)
    if raw is None:
        raise HTTPException(409, f"This {kind} was not found in Tally (already deleted or changed there).")
    delete = payment_changes.delete_payment if kind == "payment" else customer_changes.delete_receipt
    delete(db, user, company, party, str(raw.get("master_id") or ""), reason)
