"""Post sales invoices and receipts to Tally: one place for the Add Invoice / Receive Payment
screens and for entries saved while Tally was offline (Pending)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, status
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from backend.app.models import User
from backend.app.services import attachments, credit_terms, gstin, invoices, receipts, tally_gateway, voucher_folders
from backend.app.services.supplier_report import iso
from src.audit_service import log_activity


INCOME_GROUPS = ["Sales Accounts", "Direct Incomes", "Indirect Incomes"]


# ----------------------------------------------------------------------------- requests

class InvoiceLine(BaseModel):
    ledger: str = Field(..., min_length=1, description="Sales / income ledger (created under `group` if new)")
    group: str = Field("Sales Accounts", description="Tally group for a NEW ledger; an existing ledger is never moved")
    group_parent: str = Field("", description="Set only when `group` is a NEW group: the income group it is made inside")
    description: str = Field("", max_length=200)
    amount: float = Field(..., gt=0, description="Amount before GST")
    gst_rate: float = Field(0, ge=0, le=100, description="0 = no GST; any rate, e.g. 5, 12, 18, 28 or 0.25")
    gst_amount: Optional[float] = Field(None, ge=0, description="Exact GST of this line, sent when the price included GST so the total matches to the paisa")

    @model_validator(mode="after")
    def _gst_fits_the_rate(self):
        if self.gst_amount is not None and abs(self.gst_amount - self.amount * self.gst_rate / 100) > 1:
            raise ValueError(f"GST of Rs. {self.gst_amount:,.2f} does not fit {self.gst_rate:g}% of Rs. {self.amount:,.2f}.")
        return self


class InvoiceRequest(BaseModel):
    company: str
    customer: str = Field(..., min_length=1, description="Existing customer, or a new name (created in Tally)")
    customer_group: str = Field("Sundry Debtors", description="Group for a NEW customer (inside Sundry Debtors; created if new)")
    invoice_no: str = Field("", description="Empty = next automatic number (e.g. INV/2026-27/001)")
    invoice_date: str
    lines: List[InvoiceLine] = Field(default_factory=list, description="One or more lines")
    gst_kind: str = Field("intra", pattern="^(intra|inter)$", description="intra: CGST + SGST; inter: IGST")
    credit_days: Optional[int] = Field(None, ge=0, le=365)
    attachment_ids: List[str] = Field(default_factory=list, description="Uploaded copies of the invoice (POST /api/attachments first)")
    party_gstin: str = Field("", description="GST number of a NEW customer, saved on the ledger after posting")
    # one-line form (kept for older screens / API users)
    sales_ledger: str = ""
    description: str = Field("", max_length=200)
    amount: float = 0
    gst_rate: float = Field(0, ge=0, le=100)

    @field_validator("party_gstin")
    @classmethod
    def _gstin(cls, v):
        return gstin.clean(v)

    @model_validator(mode="after")
    def _one_line_form(self):
        if not self.lines:
            if self.amount <= 0 or not self.sales_ledger.strip():
                raise ValueError("Add at least one line with a ledger and an amount.")
            self.lines = [InvoiceLine(ledger=self.sales_ledger, description=self.description, amount=self.amount,
                                      gst_rate=self.gst_rate)]
        if len(self.lines) > 50:
            raise ValueError("An invoice can have at most 50 lines.")
        return self


class ReceiptRequest(BaseModel):
    company: str
    customer: str = Field(..., min_length=1)
    invoice_ref: str = Field("", description="Invoice the money is for; empty = advance / on account")
    receipt_mode: str = Field(..., pattern="^(Cash|UPI|Bank Cheque|Net Banking \\(NEFT\\))$")
    receipt_date: str
    amount: float = Field(..., gt=0, description="Money actually received")
    bank_account: Optional[str] = None
    instrument_ref: Optional[str] = None
    instrument_date: Optional[str] = None
    tds_amount: float = Field(0.0, ge=0, description="TDS the customer deducted")
    writeoff_amount: float = Field(0.0, ge=0, description="Small difference written off as discount")
    roundoff_amount: float = Field(0.0, ge=0, description="A few paise the customer paid MORE than the invoice, taken to Round Off")
    attachment_ids: List[str] = Field(default_factory=list)


# ----------------------------------------------------------------------------- helpers

def company_open(company: str) -> None:
    tally_gateway.ensure_tally_online()
    if company not in tally_gateway.fetch_open_companies():
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Company '{company}' is not open in Tally Prime. Open it in Tally and try again.")


def invoice_figures(req: InvoiceRequest) -> Dict[str, Any]:
    """Per-line amounts, GST by kind (CGST / SGST or IGST, any rate) and the invoice total."""
    taxes: Dict[str, float] = {}
    lines = []
    for ln in req.lines:
        base = round(ln.amount, 2)
        line_tax = invoices.gst_lines(base, ln.gst_rate, req.gst_kind) if ln.gst_rate else []
        if ln.gst_rate and ln.gst_amount is not None:
            gst = round(ln.gst_amount, 2)
            # the odd paisa goes to CGST, as the screen shows it (round() would give it to SGST at times)
            half = float((Decimal(str(gst)) / 2).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
            line_tax = [("IGST", gst)] if req.gst_kind == "inter" else [("CGST", half), ("SGST", round(gst - half, 2))]
        for kind, amt in line_tax:
            taxes[kind] = round(taxes.get(kind, 0.0) + amt, 2)
        lines.append({"ledger": " ".join(ln.ledger.split()), "group": " ".join(ln.group.split()) or "Sales Accounts",
                      "group_parent": ln.group_parent.strip(),
                      "description": ln.description.strip(), "amount": base,
                      "gst_rate": ln.gst_rate, "gst": round(sum(a for _k, a in line_tax), 2)})
    taxable = round(sum(x["amount"] for x in lines), 2)
    order = ["IGST"] if req.gst_kind == "inter" else ["CGST", "SGST"]
    tax_list = [(k, taxes[k]) for k in order if taxes.get(k)]
    return {"lines": lines, "taxable": taxable, "taxes": tax_list, "total": round(taxable + sum(a for _k, a in tax_list), 2)}


def _tally_err(res: Dict[str, Any], what: str) -> HTTPException:
    err = res.get("line_error") or res.get("message") or f"Tally rejected the {what}."
    if any(w in err.lower() for w in ["date", "period", "financial year"]):
        err += " (Check the date: Tally refuses a date before the company's 'Books beginning from' date or outside its financial year; see Alt+F2 in Tally."
        # 'Out of Range' is a licensed Tally's answer for a date outside the books: no Educational-mode tip then
        err += ")" if "out of range" in err.lower() else " TallyPrime EDU (Educational mode) also accepts only the 1st, 2nd and 31st of a month.)"
    return HTTPException(status.HTTP_400_BAD_REQUEST, f"Tally did not accept the {what}: {err}")


# ----------------------------------------------------------------------------- invoices

def check_invoice_offline(req: InvoiceRequest) -> str:
    """Checks that need no Tally; returns the clean invoice date."""
    d = iso(req.invoice_date)
    if not d:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Invoice date is not valid.")
    return d


def _register(company: str, kind: str, date_iso: str, lines: list) -> None:
    """Add the entry to Invoice_Entry.xlsx / Receipt_Entry.xlsx; a locked or missing file never stops the posting."""
    try:
        from src.tally_service import append_entry_to_excel
        append_entry_to_excel(company, kind, date_iso, lines)
    except Exception:  # noqa: BLE001
        pass


def post_invoice(db: Session, req: InvoiceRequest, user: User, tag: str, invoice_no: str = "",
                 replace: Optional[Dict[str, Any]] = None, pending_id: Optional[str] = None) -> Dict[str, Any]:
    """Post a sales invoice. With `replace` ({"delete": fn, "restore": fn, "old": {...}}) it is an edit: inside the same Tally
    write the old voucher is deleted first and, if Tally rejects the new one, put back. A new customer / group / ledger is created first (create only:
    existing ones are never changed). Raises HTTPException with the reason when it cannot."""
    from src.tally_service import create_master_if_new, post_sales_invoice

    d = check_invoice_offline(req)
    company_open(req.company)
    atts = attachments.validate_ids(db, req.attachment_ids, req.company, user, pending_id=pending_id)
    tally_gateway.clear_read_cache()  # fresh: a ledger or invoice may have been added in Tally
    m = tally_gateway.fetch_masters(req.company)
    details = m.get("ledger_details") or {}
    by_norm = {invoices.norm(n): n for n in details}

    customers = list(m.get("customers") or [])
    customer = next((c for c in customers if invoices.norm(c) == invoices.norm(req.customer)), None)
    new_customer = customer is None
    if new_customer:
        other = by_norm.get(invoices.norm(req.customer))
        if other:
            raise HTTPException(status.HTTP_409_CONFLICT,
                                f"'{other}' already exists in Tally under '{details[other].get('parent')}', not as a customer. "
                                "Use another name, or move that ledger under Sundry Debtors in Tally.")
        customer = " ".join(req.customer.split())
    groups = list(m.get("debtor_groups") or ["Sundry Debtors"])
    group = next((g for g in groups if invoices.norm(g) == invoices.norm(req.customer_group)), None)
    new_group = new_customer and group is None
    if new_group:
        group = " ".join(req.customer_group.split()) or "Sundry Debtors"

    fig = invoice_figures(req)
    income = list(m.get("income_ledgers") or [])
    ledger_of: Dict[str, str] = {}
    new_ledgers: List[str] = []
    new_ledger_group: Dict[str, str] = {}
    income_groups = list(m.get("income_groups") or INCOME_GROUPS)
    new_income_groups: Dict[str, str] = {}      # new group -> the income group it is made inside
    taken = {invoices.norm(g) for g in m.get("groups") or []}
    for ln in fig["lines"]:
        hit = next((x for x in income if invoices.norm(x) == invoices.norm(ln["ledger"])), None)
        if hit is None:
            other = by_norm.get(invoices.norm(ln["ledger"]))
            if other:
                raise HTTPException(status.HTTP_409_CONFLICT,
                                    f"'{other}' is under '{details[other].get('parent')}' in Tally, not a sales / income ledger.")
            hit = ln["ledger"]
            if invoices.norm(hit) not in {invoices.norm(x) for x in new_ledgers}:
                under = next((g for g in income_groups + list(new_income_groups) if invoices.norm(g) == invoices.norm(ln["group"])), None)
                if under is None and ln["group_parent"] in income_groups and invoices.norm(ln["group"]) not in taken:
                    under = ln["group"]
                    new_income_groups[under] = ln["group_parent"]
                if under is None:
                    raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                        f"'{ln['group']}' is not an income group in Tally. Choose one of: {', '.join(income_groups)}.")
                new_ledgers.append(hit)
                new_ledger_group[hit] = under
        ledger_of[ln["ledger"]] = hit
    sales_lines: Dict[str, float] = {}
    for ln in fig["lines"]:
        name = ledger_of[ln["ledger"]]
        sales_lines[name] = round(sales_lines.get(name, 0.0) + ln["amount"], 2)

    per_customer = tally_gateway.fetch_customer_transactions(req.company, customers) if customers else {}
    refs = invoices.invoice_refs(per_customer)
    invoice_no = invoice_no or " ".join(req.invoice_no.split()) or invoices.next_number(db, req.company, d, refs)
    if replace:  # the invoice being replaced keeps its number
        refs = [r for r in refs if invoices.norm(r) != invoices.norm(invoice_no)]
    if invoices.norm(invoice_no) in {invoices.norm(r) for r in refs}:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Invoice number {invoice_no} is already in Tally for {req.company}. Use another number.")

    tax_ledgers: List[Tuple[str, float, bool]] = []
    for kind, amt in fig["taxes"]:
        name, is_new = invoices.tax_ledger(kind, list(m.get("tax_ledgers") or []))
        tax_ledgers.append((name, amt, is_new))
    days = req.credit_days if req.credit_days is not None else credit_terms.days_for(
        credit_terms.get_terms(db, req.company, "customer"), customer)
    host, port = tally_gateway._tally_host(), tally_gateway._tally_port()
    narration = "; ".join(x["description"] for x in fig["lines"] if x["description"]) or f"Invoice {invoice_no} to {customer}"
    if atts:
        narration += " " + attachments.narration_note(atts)

    def _post():
        created = []
        steps = []
        if new_group:
            steps.append(("GROUP", group, "Sundry Debtors", False))
        if new_customer:
            steps.append(("LEDGER", customer, group, True))
        steps += [("GROUP", g, parent, False) for g, parent in new_income_groups.items()]
        steps += [("LEDGER", n, new_ledger_group[n], False) for n in new_ledgers]
        steps += [("LEDGER", n, "Duties & Taxes", False) for n, _a, is_new in tax_ledgers if is_new]
        for kind, name, parent, billwise in steps:
            r = create_master_if_new(req.company, kind, name, parent, billwise, host, port)
            if not r.get("success") and "already exists" not in str(r.get("line_error") or "").lower():
                return {"success": False, "line_error": f"Could not create {kind.lower()} '{name}': {r.get('line_error') or r.get('message')}"}
            created.append(f"{'group' if kind == 'GROUP' else 'ledger'} {name}")
        first = next(iter(sales_lines))
        if replace:
            replace["delete"]()
        res = post_sales_invoice(req.company, d, customer, invoice_no, first, sales_lines[first],
                                 [(n, a) for n, a, _new in tax_ledgers], days, narration=narration, narration_tag=tag,
                                 host=host, port=port, billwise=new_customer or customer not in set(m.get("billwise_off") or []),
                                 lines=list(sales_lines.items()))
        res["created"] = created
        if replace and not res.get("success"):
            back = replace["restore"]()
            res["line_error"] = (res.get("line_error") or res.get("message") or "Tally rejected the invoice.") + (
                " The original invoice was put back unchanged." if back.get("success") else
                " WARNING: the original invoice could NOT be put back; enter it again (see the audit log).")
        return res

    res = tally_gateway.execute_tally_write(_post)
    tally_gateway.clear_read_cache()
    if not res.get("success"):
        raise _tally_err(res, "invoice")
    invoices.remember_number(db, req.company, invoice_no)
    gst_note = "" if replace else gstin.save_after_posting(req.company, customer, req.party_gstin)
    attachments.link(db, atts, kind="invoice", ref=invoice_no, vendor=customer, user=user)
    total = fig["total"]
    details_rec = {"company": req.company, "date": d.replace("-", ""), "vendor": customer, "ref": invoice_no,
                   "item": narration, "group": ", ".join(sales_lines), "amount": fig["taxable"],
                   "gst": ", ".join(f"{k} {a:,.2f}" for k, a in fig["taxes"]), "total": total, "credit_days": days}
    rec = voucher_folders.record(db, tag=tag, company=req.company, kind="invoice", details=details_rec, user=user, atts=atts, pending_id=pending_id)
    if not replace:   # Invoice_Entry.xlsx: Dr customer, Cr each sales ledger and each GST ledger
        _register(req.company, "invoice", d, [(customer, total, None)] + [(n, None, a) for n, a in sales_lines.items()]
                  + [(n, None, a) for n, a, _x in tax_ledgers])
    try:
        log_activity(username=user.username, role=user.role, action="INVOICE_EDITED" if replace else "INVOICE_CREATED",
                     company=req.company, target_ref=invoice_no, old_values=(replace or {}).get("old"),
                     new_values={**details_rec, "lines": fig["lines"]}, status="SUCCESS",
                     diff_summary=f"{'Edited invoice' if replace else 'Invoice'} {invoice_no} to {customer} for Rs. {total:,.2f}"
                                  + (f" ({len(fig['lines'])} lines)" if len(fig["lines"]) > 1 else "")
                                  + (f" (incl. GST Rs. {total - fig['taxable']:,.2f})" if fig["taxes"] else "")
                                  + (f"; created {', '.join(res['created'])}" if res.get("created") else "")
                                  + (f" - Tally Sales {rec.vch_no}" if rec.vch_no else ""))
    except Exception:
        pass
    return {
        "success": True, "invoice_no": invoice_no, "customer": customer, "total": total,
        "taxable": fig["taxable"], "taxes": [{"name": n, "amount": a} for n, a, _x in tax_ledgers],
        "voucher_no": rec.vch_no, "vch_type": rec.vch_type or "Sales", "tally_id": tag,
        "credit_days": days, "created": res.get("created", []),
        "message": f"Invoice {invoice_no} for {receipts._money(total)} {'changed' if replace else 'saved'} for {customer}.{gst_note}",
    }


# ----------------------------------------------------------------------------- receipts

def check_receipt_offline(db: Session, req: ReceiptRequest) -> str:
    """Checks that need no Tally (instrument, amounts, write-off limit, one cash receipt of 2 lakh)."""
    from backend.app.routers.payments import validate_instrument
    validate_instrument(SimpleNamespace(payment_mode=req.receipt_mode, instrument_ref=req.instrument_ref,
                                        bank_account=req.bank_account))
    d = iso(req.receipt_date)
    if not d:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Receipt date is not valid.")
    receipts.check_amounts(req.amount, req.tds_amount, req.writeoff_amount, None, req.invoice_ref.strip(), receipts.get_rules(db),
                           roundoff=req.roundoff_amount)
    if req.receipt_mode == "Cash":
        receipts.check_cash(req.amount, 0.0, req.customer, d)
    return d


def post_receipt(db: Session, req: ReceiptRequest, user: User, tag: str,
                 replace: Optional[Dict[str, Any]] = None, pending_id: Optional[str] = None) -> Dict[str, Any]:
    """Record money received as a Tally Receipt (against the invoice, or on account).
    With `replace` ({"delete", "restore", "old", "old_total", "invoice_ref", "cash_date", "cash_amount"}) it is an edit of that receipt."""
    from backend.app.routers.payments import validate_instrument
    from src.tally_service import ensure_master_ledger, post_single_receipt

    inst_ref = validate_instrument(SimpleNamespace(payment_mode=req.receipt_mode, instrument_ref=req.instrument_ref,
                                                   bank_account=req.bank_account))
    date_iso = iso(req.receipt_date)
    if not date_iso:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Receipt date is not valid.")
    company_open(req.company)
    masters = tally_gateway.fetch_masters(req.company)
    customer = next((c for c in masters.get("customers") or [] if c.strip().lower() == req.customer.strip().lower()), None)
    if not customer:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            f"'{req.customer}' is not a customer (Sundry Debtors) in {req.company}.")
    atts = attachments.validate_ids(db, req.attachment_ids, req.company, user, pending_id=pending_id)

    tally_gateway.forget_company_reads(req.company)  # decide on a fresh read of Tally
    invoice = None
    if req.invoice_ref.strip():
        invoice = next((r for r in tally_gateway.fetch_unpaid_invoices([req.company])
                        if r["vendor"] == customer and str(r["ref"]).strip().lower() == req.invoice_ref.strip().lower()), None)
        if replace:  # the receipt being replaced counts as still to receive (it may have settled the invoice in full)
            invoice = {**(invoice or {"ref": replace.get("invoice_ref") or req.invoice_ref.strip(), "vendor": customer}),
                       "amount": round(float((invoice or {}).get("amount") or 0) + float(replace.get("old_total") or 0), 2)}
        if invoice is None:
            raise HTTPException(status.HTTP_409_CONFLICT,
                                f"Invoice '{req.invoice_ref}' of {customer} is not open in Tally "
                                "(already received in full, or not in Tally).")
    rules = receipts.get_rules(db)
    total = receipts.check_amounts(req.amount, req.tds_amount, req.writeoff_amount, invoice, req.invoice_ref.strip(), rules,
                                   roundoff=req.roundoff_amount)
    cash_names = {c.strip().lower() for c in masters.get("cash") or [] if c} | {"cash"}
    if req.receipt_mode == "Cash":
        txs = tally_gateway.fetch_customer_transactions(req.company, [customer]).get(customer, [])
        already = receipts.cash_received_on(txs, date_iso, cash_names)
        if replace and replace.get("cash_date") == date_iso:
            already = max(0.0, already - float(replace.get("cash_amount") or 0))  # the old receipt is going away
        receipts.check_cash(req.amount, already, customer,
                            f"{date_iso[8:10]}-{date_iso[5:7]}-{date_iso[:4]}")

    all_ledgers = list(masters.get("all_ledgers") or [])
    account = ((masters.get("cash") or ["Cash"])[0] if req.receipt_mode == "Cash" else req.bank_account)
    real_banks = masters.get("bank_ledgers")
    if req.receipt_mode != "Cash" and real_banks is not None and account not in real_banks:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            f"'{account}' is not a bank ledger in {req.company}. Choose one of: {', '.join(real_banks) or 'none (create it in Tally)'}.")
    tds_ledger = wo_ledger = ro_ledger = ""
    if req.tds_amount > 0:
        tds_ledger = receipts.pick_ledger(all_ledgers, ["tds", "receivable"], receipts.TDS_LEDGER) or receipts.TDS_LEDGER
    if req.writeoff_amount > 0:
        wo_ledger = receipts.pick_ledger(all_ledgers, ["discount", "allowed"], receipts.WRITEOFF_LEDGER) or receipts.WRITEOFF_LEDGER

    if req.roundoff_amount > 0:
        ro_ledger = receipts.pick_ledger(all_ledgers, ["round"], receipts.ROUNDOFF_LEDGER) or receipts.ROUNDOFF_LEDGER

    mode_text = {"Net Banking (NEFT)": "NEFT/RTGS", "Bank Cheque": "Cheque"}.get(req.receipt_mode, req.receipt_mode)
    narration = (f"Received from {customer} ({mode_text})" + (f" Ref/Inst No: {inst_ref}" if inst_ref else "")
                 + (f" [Against Invoice: {invoice['ref']}]" if invoice else " [On Account]")
                 + (f" TDS {req.tds_amount:,.2f}" if req.tds_amount else "")
                 + (f" Written off {req.writeoff_amount:,.2f}" if req.writeoff_amount else "")
                 + (f" Rounded off {req.roundoff_amount:,.2f}" if req.roundoff_amount else "")
                 + (" " + attachments.narration_note(atts) if atts else ""))

    def _post():
        for name, group in ((tds_ledger, "Current Assets"), (wo_ledger, "Indirect Expenses"), (ro_ledger, "Indirect Incomes")):
            if name and name not in all_ledgers:  # never re-file an existing ledger
                ensure_master_ledger(req.company, name, group, tally_gateway._tally_host(), tally_gateway._tally_port())
        if replace:
            replace["delete"]()
        out = post_single_receipt(
            req.company, date_iso, customer, req.amount, account, invoice_ref=invoice["ref"] if invoice else "",
            tds_amount=req.tds_amount, tds_ledger=tds_ledger, writeoff_amount=req.writeoff_amount,
            writeoff_ledger=wo_ledger, roundoff_amount=req.roundoff_amount, roundoff_ledger=ro_ledger,
            narration=narration, narration_tag=tag,
            billwise=customer not in set(masters.get("billwise_off") or []),
            host=tally_gateway._tally_host(), port=tally_gateway._tally_port(),
            **({"instrument_no": inst_ref, "instrument_date": req.instrument_date or "", "payment_mode": req.receipt_mode}
               if inst_ref and req.receipt_mode != "Cash" else {}))
        if replace and not out.get("success"):
            back = replace["restore"]()
            out["line_error"] = (out.get("line_error") or out.get("message") or "Tally rejected the receipt.") + (
                " The original receipt was put back unchanged." if back.get("success") else
                " WARNING: the original receipt could NOT be put back; enter it again (see the audit log).")
        return out

    res = tally_gateway.execute_tally_write(_post)
    if not res.get("success"):
        raise _tally_err(res, "receipt")
    tally_gateway.forget_company_reads(req.company)

    link_ref = invoice["ref"] if invoice else "On Account"
    attachments.link(db, atts, kind="receipt", ref=link_ref, vendor=customer, user=user)
    details = {"company": req.company, "date": date_iso.replace("-", ""), "vendor": customer, "ref": link_ref,
               "mode": mode_text, "account": account, "instrument_ref": inst_ref, "instrument_date": req.instrument_date or "",
               "amount": float(req.amount), "tds": float(req.tds_amount), "writeoff": float(req.writeoff_amount),
               "roundoff": float(req.roundoff_amount),
               "settled": float(total)}
    rec = voucher_folders.record(db, tag=tag, company=req.company, kind="receipt", details=details, user=user, atts=atts, pending_id=pending_id)
    if not replace:   # Receipt_Entry.xlsx: Dr bank / cash (and TDS, write-off), Cr customer
        _register(req.company, "receipt", date_iso, [(account, float(req.amount), None)]
                  + ([(tds_ledger, float(req.tds_amount), None)] if req.tds_amount else [])
                  + ([(wo_ledger, float(req.writeoff_amount), None)] if req.writeoff_amount else [])
                  + [(customer, None, float(total))]
                  + ([(ro_ledger, None, float(req.roundoff_amount))] if req.roundoff_amount else []))   # the Round Off credit that balances the voucher
    try:
        log_activity(username=user.username, role=user.role, action="RECEIPT_EDITED" if replace else "RECEIPT_POSTED",
                     company=req.company, target_ref=link_ref, old_values=(replace or {}).get("old"), new_values=details, status="SUCCESS",
                     diff_summary=f"{'Edited receipt: ' if replace else ''}Received Rs. {req.amount:,.2f} from {customer} ({mode_text}) against {link_ref}"
                                  + (f", TDS Rs. {req.tds_amount:,.2f}" if req.tds_amount else "")
                                  + (f", written off Rs. {req.writeoff_amount:,.2f}" if req.writeoff_amount else "")
                                  + (f" - Tally Receipt {rec.vch_no}" if rec.vch_no else ""))
    except Exception:
        pass
    balance_after = round(float(invoice["amount"]) - total, 2) if invoice else None
    return {
        "success": True,
        "message": f"Received {receipts._money(req.amount)} from {customer}"
                   + (f" against invoice {invoice['ref']}" if invoice else " (advance / on account)") + ".",
        "voucher_no": rec.vch_no, "vch_type": rec.vch_type or "Receipt", "tally_id": tag,
        "settled": total, "invoice_balance_after": balance_after,
    }
