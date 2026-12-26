"""Excel import of supplier bills and sales invoices.

The flow (docs/excel-import/excel_import_plan.md):
  1. read the file: the headings must be the template's; one row per line, rows of one bill / invoice are grouped;
  2. check every bill / invoice against Tally and TallyFlow's rules (nothing is posted): Ready, Check, New or Problem;
  3. the user fixes small things on the screen (each edit is checked again) or unticks a bill / invoice;
  4. post, a few at a time, in date order, through the SAME code as Add Bill / Add Invoice; each one's result is saved
     as soon as it is posted, so a stop (Tally closed, page left) is finished with Continue and nothing is posted twice;
  5. Undo deletes everything the import posted (each voucher by its MasterID, only while nothing is paid against it).
"""

from __future__ import annotations

import difflib
import io
import json
import re
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from backend.app.models import AppSetting, GstPayment, ImportBatch, ImportDoc, PendingEntry, TdsDeposit, TdsSection, User
from backend.app.services import import_money as money_import
from backend.app.services import gstin as gstin_check
from backend.app.services import bill_gst
from backend.app.services import import_templates as tpl
from backend.app.services import tally_gateway

MAX_ROWS = 500
STD_RATES = (0, 0.25, 3, 5, 12, 18, 28, 40)
PERMISSION = {"bill": "add_bill", "invoice": "add_invoice", "payment": "pay_bill", "receipt": "receive_payment"}
WORD = {"bill": "bill", "invoice": "invoice", "payment": "payment", "receipt": "receipt"}
EDITABLE = {"bill": {"date", "party", "ref", "gst_kind", "credit_days", "tds", "lines", "gstin"},
            "invoice": {"date", "party", "ref", "gst_kind", "credit_days", "customer_group", "lines", "gstin"},
            "payment": money_import.EDITABLE, "receipt": money_import.EDITABLE | money_import.RECEIPT_EXTRA}
SUPPLIER_KINDS = ("bill", "payment")


def _err(code: int, msg: str) -> HTTPException:
    return HTTPException(code, msg)


# ----------------------------------------------------------------------------- reading cells

def _norm(s: Any) -> str:
    return " ".join(str(s or "").split())


def _key(s: Any) -> str:
    return _norm(s).lower()


def _ref_key(s: Any) -> str:
    return "".join(str(s or "").split()).lstrip("#").lower()


def parse_amount(v: Any) -> Tuple[Optional[float], str]:
    """(amount, '') or (None, why). Accepts numbers, and text like 'Rs. 1,180.00' or '₹ 500'."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None, ""
    if isinstance(v, bool):
        return None, f"'{v}' is not a number"
    if isinstance(v, (int, float)):
        return round(float(v), 2), ""
    t = re.sub(r"(?i)^(rs\.?|inr|₹)", "", str(v).strip()).replace(",", "").replace("₹", "").strip()
    try:
        return round(float(t), 2), ""
    except ValueError:
        return None, f"'{v}' is not a number"


def parse_date(v: Any) -> Tuple[Optional[str], str, str]:
    """(YYYY-MM-DD, doubt, error). A text date that could be read two ways (03/04/2026) is read day first, with a doubt."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None, "", ""
    if isinstance(v, datetime):
        return v.date().isoformat(), "", ""
    if isinstance(v, date):
        return v.isoformat(), "", ""
    if isinstance(v, (int, float)) and 20000 < float(v) < 80000:          # an Excel day number
        return (date(1899, 12, 30) + timedelta(days=int(v))).isoformat(), "", ""
    t = str(v).strip()
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d %b %Y", "%d-%B-%Y", "%d %B %Y", "%Y%m%d"):
        try:
            return datetime.strptime(t, fmt).date().isoformat(), "", ""
        except ValueError:
            pass
    m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})", t)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        y = y + 2000 if y < 100 else y
        try:
            iso = date(y, mo, d).isoformat()
        except ValueError:
            return None, "", f"'{t}' is not a real date"
        doubt = f"'{t}' was read as {d:02d}-{mo:02d}-{y} (day first). Check it." if d <= 12 and mo <= 12 and d != mo else ""
        return iso, doubt, ""
    return None, "", f"'{t}' is not a date TallyFlow can read (type it like 02-12-2026)"


def _int(v: Any) -> Tuple[Optional[int], str]:
    a, why = parse_amount(v)
    if why:
        return None, why
    if a is None:
        return None, ""
    if a != int(a) or a < 0 or a > 365:
        return None, f"credit days must be whole days from 0 to 365, not '{v}'"
    return int(a), ""


def _gst_kind(v: Any) -> Tuple[Optional[str], str]:
    t = _key(v).replace(" ", "")
    if not t:
        return None, ""
    if t in ("igst", "inter", "otherstate"):
        return "inter", ""
    if t in ("cgst+sgst", "cgst&sgst", "cgst/sgst", "cgstsgst", "intra", "samestate", "cgst+utgst"):
        return "intra", ""
    return None, f"GST type '{v}' is not CGST + SGST or IGST"


def usual_rate(base: float, gst: float) -> float:
    """The GST rate behind an amount: the usual rate it fits (within a rupee of rounding), else the exact one."""
    if not (base and base > 0 and gst > 0):
        return 0.0
    diff, rate = min((abs(base * r / 100 - gst), r) for r in (0.25, 3, 5, 12, 18, 28, 40))
    return float(rate) if diff <= 1 and diff <= gst * 0.05 + 0.01 else round(gst * 100 / base, 4)


def _gst_amounts(r: Dict[str, Any]) -> Tuple[Optional[str], float, List[str]]:
    """CGST / SGST / IGST of one row -> (intra / inter / None, the GST, what is wrong)."""
    got: Dict[str, float] = {}
    wrong: List[str] = []
    for k in ("cgst", "sgst", "igst"):
        v, why = parse_amount(r.get(k))
        if why:
            wrong.append(f"{k.upper()}: {why}")
        elif v is not None and v < 0:
            wrong.append(f"{k.upper()} cannot be less than 0")
        got[k] = v or 0.0
    c, s, i = got["cgst"], got["sgst"], got["igst"]
    if i and (c or s):
        wrong.append("fill CGST and SGST, or IGST only, not all three")
    elif c and not s:
        wrong.append("SGST is missing (CGST needs SGST)")
    elif s and not c:
        wrong.append("CGST is missing (SGST needs CGST)")
    elif c and abs(c - s) > 0.011:
        wrong.append(f"CGST ({c:g}) and SGST ({s:g}) must be the same")
    if wrong:
        return None, 0.0, wrong
    return ("inter", i, []) if i else (("intra", round(c + s, 2), []) if c else (None, 0.0, []))


def _tds_mode(v: Any) -> Tuple[Optional[str], str]:
    t = _key(v)
    if not t:
        return None, ""
    for word, mode in (("deduct", "DEDUCT"), ("exempt", "EXEMPT"), ("not applicable", "NOT_APPLICABLE"), ("n/a", "NOT_APPLICABLE"), ("na", "NOT_APPLICABLE")):
        if t == word or (len(word) > 3 and t.startswith(word)):
            return mode, ""
    return None, f"TDS '{v}' is not Deduct, Exempt or Not applicable"


# ----------------------------------------------------------------------------- the file

def read_rows(content: bytes, kind: str) -> List[Dict[str, Any]]:
    """The filled rows of the template's sheet as {key: cell value, "_row": n}. 422 when it is not the template."""
    from openpyxl import load_workbook
    try:
        wb = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    except Exception:
        raise _err(422, "This is not an Excel file TallyFlow can read. Save it as .xlsx (Excel Workbook) and upload again.")
    sheet = tpl.SHEET[kind]
    if sheet not in wb.sheetnames:
        other = next((s for s in tpl.SHEET.values() if s in wb.sheetnames), "")
        hint = f" This looks like the {other.lower()[:-1]} template." if other else ""
        raise _err(422, f"The file has no '{sheet}' sheet. Use the {WORD[kind]} template from TallyFlow.{hint}")
    ws = wb[sheet]
    cols = tpl.COLS[kind]
    rows_iter = ws.iter_rows(values_only=True)
    head = list(next(rows_iter, ()) or ())
    old = tpl.OLD_COLS.get(kind)
    if old and any(_norm(h).rstrip("*").strip().lower() == "gst rate %" for h in head):
        cols = old                                   # filled in the earlier template
    for i, (_k, h, _w, t, _n) in enumerate(cols):
        got = _norm(head[i] if i < len(head) else "").rstrip("*").strip()
        if t != "calc" and got.lower() != h.lower() and not (_k in tpl.ADDED_LATER and not got):
            from openpyxl.utils import get_column_letter
            raise _err(422, f"Column {get_column_letter(i + 1)} should be '{h}' but is '{got or 'empty'}'. "
                            "Do not move, rename or delete the template's columns; download the template again if needed.")
    out: List[Dict[str, Any]] = []
    for n, values in enumerate(rows_iter, start=2):
        values = list(values or ())
        row = {k: (values[i] if i < len(values) else None) for i, (k, _h, _w, t, _n) in enumerate(cols) if t != "calc"}
        if all(v is None or (isinstance(v, str) and not v.strip()) for v in row.values()):
            continue
        row["_row"] = n
        out.append(row)
        if len(out) > MAX_ROWS:
            raise _err(422, f"The file has more than {MAX_ROWS} filled rows. Split it into smaller files.")
    if not out:
        raise _err(422, f"The '{sheet}' sheet has no filled rows. (The 'Example' sheet is never imported.)")
    return out


def group_docs(kind: str, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One dict per bill / invoice: the document's own fields (from its first row) and its lines."""
    if kind in money_import.KINDS:
        return [_money_data(kind, r) for r in rows]
    docs: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    head_fields = ["date", "party", "ref", "gst_kind", "credit_days"] + (["tds", "tds_section", "tds_rate", "tds_reason"] if kind == "bill" else ["customer_group"]) + ["gstin"]
    for r in rows:
        if kind == "bill":
            key = f"{_key(r.get('party'))}|{_ref_key(r.get('ref'))}" if (_norm(r.get("party")) and _norm(r.get("ref"))) else f"row{r['_row']}"
        else:
            key = f"no|{_ref_key(r.get('ref'))}" if _norm(r.get("ref")) else f"row{r['_row']}"
        if key not in docs:
            docs[key] = {"rows": [], "raw": {f: r.get(f) for f in head_fields}, "lines_raw": [], "conflicts": []}
            order.append(key)
        d = docs[key]
        d["rows"].append(r["_row"])
        for f in head_fields:
            v = r.get(f)
            if _norm(v) and _norm(d["raw"].get(f)) and f != "party" and _norm(v).lower() != _norm(d["raw"][f]).lower():
                d["conflicts"].append(f"Row {r['_row']} has a different {f.replace('_', ' ')} ('{_norm(v)}') from row {d['rows'][0]} "
                                      f"('{_norm(d['raw'][f])}'). All lines of one {WORD[kind]} must agree.")
            elif _norm(v) and not _norm(d["raw"].get(f)):
                d["raw"][f] = v
            if f == "party" and _norm(v) and _key(v) != _key(d["raw"].get("party")):
                d["conflicts"].append(f"Row {r['_row']} is for '{_norm(v)}' but invoice {_norm(r.get('ref'))} is for "
                                      f"'{_norm(d['raw'].get('party'))}' (row {d['rows'][0]}). One invoice number, one customer.")
        d["lines_raw"].append(r)
    return [_doc_data(kind, docs[k]) for k in order]


def _doc_data(kind: str, d: Dict[str, Any]) -> Dict[str, Any]:
    """Normalised, editable data of one bill / invoice. Values that could not be read are kept as text with the reason."""
    raw, notes = d["raw"], list(d["conflicts"])
    iso, doubt, why = parse_date(raw.get("date"))
    if why:
        notes.append(f"Row {d['rows'][0]}: {why}.")
    kindv, why = _gst_kind(raw.get("gst_kind"))
    if why:
        notes.append(f"Row {d['rows'][0]}: {why}.")
    days, why = _int(raw.get("credit_days"))
    if why:
        notes.append(f"Row {d['rows'][0]}: {why}.")
    out: Dict[str, Any] = {"date": iso, "party": _norm(raw.get("party")), "ref": _norm(raw.get("ref")), "gst_kind": kindv,
                           "gst_kind_given": bool(_norm(raw.get("gst_kind"))), "credit_days": days, "lines": [],
                           "read_notes": notes, "date_doubt": doubt, "gstin": "".join(_norm(raw.get("gstin")).split()).upper()}
    kinds: set = set()
    for r in d["lines_raw"]:
        amt, why_a = parse_amount(r.get("amount"))
        rate, why_r = parse_amount(r.get("gst_rate"))
        line: Dict[str, Any] = {"row": r["_row"], "amount": amt, "gst_rate": rate or 0.0}
        for w in (why_a, why_r):
            if w:
                notes.append(f"Row {r['_row']}: {w}.")
        if kind == "bill":
            gamt, why_g = parse_amount(r.get("gst_amount"))
            if why_g:
                notes.append(f"Row {r['_row']}: {why_g}.")
            line.update(item=_norm(r.get("item")) or "Goods/Services", group=_norm(r.get("group")) or "Fixed Assets", gst_amount=gamt)
        else:
            line.update(ledger=_norm(r.get("ledger")), description=_norm(r.get("description"))[:200],
                        group=_norm(r.get("ledger_group")) or "Sales Accounts")
        if "cgst" in r:                              # the three GST amount columns
            line_kind, gst, wrong = _gst_amounts(r)
            line.update(gst_rate=usual_rate(amt or 0, gst), gst_amount=gst if gst else None)
            if wrong:
                line["gst_error"] = "; ".join(wrong)   # stays until the GST of this line is corrected
                line["gst_file"] = {k.upper(): parse_amount(r.get(k))[0] for k in ("cgst", "sgst", "igst")}   # so Edit shows them
            if line_kind:
                kinds.add(line_kind)
        out["lines"].append(line)
    if kinds:
        out["gst_kind"], out["gst_kind_given"] = (next(iter(kinds)), True) if len(kinds) == 1 else (None, True)
        if len(kinds) > 1:
            out["gst_mixed"] = True
    elif d["lines_raw"] and "cgst" in d["lines_raw"][0]:
        out["gst_kind"] = "intra"                    # no GST at all
    if kind == "bill":
        mode, why = _tds_mode(raw.get("tds"))
        if why:
            notes.append(f"Row {d['rows'][0]}: {why}.")
        trate, why = parse_amount(raw.get("tds_rate"))
        if why:
            notes.append(f"Row {d['rows'][0]}: TDS rate {why}.")
        out["tds"] = {"mode": mode, "section": _norm(raw.get("tds_section")), "rate": trate, "reason": _norm(raw.get("tds_reason"))[:500]}
    else:
        out["customer_group"] = _norm(raw.get("customer_group")) or "Sundry Debtors"
    return out


def _money_data(kind: str, r: Dict[str, Any]) -> Dict[str, Any]:
    """One row = one payment / receipt. `lines` keeps the row number and amount, as the rest of the import expects."""
    n, notes = r["_row"], []
    iso, doubt, why = parse_date(r.get("date"))
    if why:
        notes.append(f"Row {n}: {why}.")
    idate, idoubt, why = parse_date(r.get("instrument_date"))
    if why:
        notes.append(f"Row {n}: cheque date: {why}.")
    amounts = {}
    for k in ["amount"] + (sorted(money_import.RECEIPT_EXTRA) if kind == "receipt" else []):
        amounts[k], why = parse_amount(r.get(k))
        if why:
            notes.append(f"Row {n}: {why}.")
        elif k != "amount" and (amounts[k] or 0) < 0:
            notes.append(f"Row {n}: {k.split('_')[0]} cannot be less than 0.")
    ref = r.get("instrument_ref")
    if isinstance(ref, float) and ref.is_integer():
        ref = int(ref)
    if r.get("mode") and not money_import.mode_of(r.get("mode")):
        notes.append(f"Row {n}: '{_norm(r.get('mode'))}' is not Cash, UPI, Cheque or NEFT.")
    return {"date": iso, "party": _norm(r.get("party")), "ref": _norm(r.get("ref")), "mode": money_import.mode_of(r.get("mode")),
            "bank_account": _norm(r.get("bank_account")), "instrument_ref": _norm(ref), "instrument_date": idate,
            **amounts, "lines": [{"row": n, "amount": amounts["amount"]}], "read_notes": notes, "date_doubt": doubt or idoubt}


# ----------------------------------------------------------------------------- checking

def _line_gst(kind: str, ln: Dict[str, Any]) -> float:
    if ln.get("gst_amount") is not None:
        return round(float(ln["gst_amount"]), 2)
    return round(float(ln.get("amount") or 0) * float(ln.get("gst_rate") or 0) / 100, 2)


def _gst_columns(kind: Optional[str], gst: float) -> Tuple[float, float, float]:
    """CGST, SGST, IGST of one line, for the result file."""
    if kind == "inter":
        return 0.0, 0.0, gst
    c, s = bill_gst.split_paise(gst)
    return c, s, 0.0


def totals(kind: str, data: Dict[str, Any]) -> Dict[str, float]:
    base = round(sum(float(x.get("amount") or 0) for x in data.get("lines") or []), 2)
    gst = round(sum(_line_gst(kind, x) for x in data.get("lines") or []), 2)
    return {"base": base, "gst": gst, "total": round(base + gst, 2)}


class Context:
    """What every check needs, read once: Tally's names and numbers, the TDS sections, the paid months."""

    def __init__(self, db: Session, company: str, kind: str, docs: List[Dict[str, Any]], batch_id: str = ""):
        self.db, self.company, self.kind = db, company, kind
        self.decisions = get_decisions(db, batch_id) if batch_id else {}
        try:
            tally_gateway.ensure_tally_online()
            m = tally_gateway.fetch_masters(company)
        except HTTPException as exc:
            if exc.status_code == 503:
                raise _err(503, "Tally Prime is offline. Open Tally and the company, then upload again: the file is checked against Tally.")
            raise
        if company not in (tally_gateway.fetch_open_companies() or [company]):
            raise _err(409, f"Company '{company}' is not open in Tally Prime. Open it in Tally and try again.")
        self.parties = list(m.get("vendors" if kind in SUPPLIER_KINDS else "customers") or [])
        self.gstins = {_key(n): g for n, g in (m.get("gstin") or {}).items()}
        self.by_lower = {p.strip().lower(): p for p in self.parties}
        self.ledgers = {x.strip().lower(): x for x in (m.get("income_ledgers") or [])}
        self.income_groups = {x.strip().lower(): x for x in (m.get("income_groups") or tpl.INCOME_GROUPS)}
        self.party_groups = list(m.get("creditor_groups" if kind == "bill" else "debtor_groups") or
                                 ["Sundry Creditors" if kind == "bill" else "Sundry Debtors"])
        self.all_ledgers = {x.strip().lower() for x in (m.get("all_ledgers") or [])}
        self.memory = _memory(db, company, kind)
        self.tally_refs: Dict[str, set] = {}
        self.invoice_refs: set = set()
        if kind == "bill":
            names = sorted({self.resolve(d.get("party"))[0] for d in docs if self.resolve(d.get("party"))[0]})
            if names:
                for v, txs in (tally_gateway.fetch_supplier_transactions(company, names) or {}).items():
                    self.tally_refs[v.strip().lower()] = {_ref_key(r) for t in txs if float(t.get("bill_amount") or 0) > 0
                                                          for r in [t.get("ref")] + [a.get("name") for a in t.get("allocations") or []] if r}
        elif kind == "invoice":
            from backend.app.services import invoices
            if self.parties:
                self.invoice_refs = {_ref_key(r) for r in invoices.invoice_refs(tally_gateway.fetch_customer_transactions(company, self.parties))}
        from backend.app.services import tds_master
        self.tds_on = kind == "bill" and tds_master.is_enabled(db, company)
        self.sections = {tpl.section_code(s.schedule, s.serial).lower(): s for s in db.query(TdsSection).all()} if kind == "bill" else {}
        low = company.strip().lower()
        self.tds_paid = {d.month for d in db.query(TdsDeposit).all() if d.company.strip().lower() == low}
        self.edu = tally_is_edu(db, company)
        self.books_from = tally_gateway.fetch_books_from(company)      # Tally refuses a date before this ('Out of Range')
        self.gst_paid = {g.month for g in db.query(GstPayment).all() if g.company.strip().lower() == low}
        if kind in money_import.KINDS:
            money_import.load(self, docs)

    def resolve(self, name: Any) -> Tuple[str, str]:
        """(the Tally name, how it was found: 'exact' / 'memory' / ''); '' when not in Tally."""
        k = _key(name)
        if k in self.by_lower:
            return self.by_lower[k], "exact"
        hit = self.memory.get(k)
        if hit and hit.strip().lower() in self.by_lower:
            return self.by_lower[hit.strip().lower()], "memory"
        return "", ""

    def closest(self, name: Any) -> List[str]:
        return difflib.get_close_matches(_norm(name), self.parties, n=3, cutoff=0.6)

    def lookalike(self, name: Any) -> str:
        """An existing name that is almost the same (a likely typo: 'Sharma Stationer' / 'Sharma Stationers'), else ''."""
        k = _key(name)
        best = max(((difflib.SequenceMatcher(None, k, p.lower()).ratio(), p) for p in self.parties), default=(0.0, ""))
        return best[1] if best[0] >= 0.88 else ""

    def decision(self, kind: str, name: Any) -> Dict[str, Any]:
        return self.decisions.get(f"{kind}|{_key(name)}") or {}


def _memory(db: Session, company: str, kind: str) -> Dict[str, str]:
    row = db.get(AppSetting, f"import_names|{company.strip().lower()}|{kind}")
    try:
        return json.loads(row.value) if row and row.value else {}
    except ValueError:
        return {}


def remember(db: Session, company: str, kind: str, typed: str, tally_name: str) -> None:
    """The user picked `tally_name` for `typed`: next files read it the same way."""
    key = f"import_names|{company.strip().lower()}|{kind}"
    mem = _memory(db, company, kind)
    mem[_key(typed)] = tally_name
    row = db.get(AppSetting, key)
    if row is None:
        db.add(AppSetting(key=key, value=json.dumps(mem)))
    else:
        row.value = json.dumps(mem)
    db.commit()


EDU_DAYS = (1, 2, 31)
EDU_TEXT = ("Tally is in Educational mode: it accepts only the 1st, 2nd and 31st of a month as a date. "
            "Use a licensed Tally Prime, or change the date to the 1st, 2nd or 31st.")


def _edu_key(company: str) -> str:
    return f"tally_edu|{company.strip().lower()}"


def tally_is_edu(db: Session, company: str) -> bool:
    row = db.get(AppSetting, _edu_key(company))
    return bool(row and row.value == "1")


def _set_edu(db: Session, company: str, value: str) -> None:
    """'1' Educational mode, '0' licensed (a date like the 14th was accepted), '?' one date refused: not sure yet."""
    row = db.get(AppSetting, _edu_key(company))
    if row is None:
        db.add(AppSetting(key=_edu_key(company), value=value))
    else:
        row.value = value
    db.commit()


def _date_refused(db: Session, company: str) -> bool:
    """Tally refused a date that is not the 1st, 2nd or 31st. One refusal is not proof of Educational mode: a licensed
    Tally refuses a date before the company's books begin or outside its financial year ('Out of Range') too. A second
    one (with no such date accepted in between) is. True when Educational mode is now taken as found."""
    row = db.get(AppSetting, _edu_key(company))
    edu = bool(row and row.value in ("?", "1"))
    _set_edu(db, company, "1" if edu else "?")
    return edu


def _edu_refusal(message: str) -> bool:
    """Tally's answer when Educational mode refuses a date ("Voucher date is missing ...")."""
    m = (message or "").lower()
    return "voucher date is missing" in m or "edu accepts only" in m or "educational mode" in m


def _edu_day_ok(iso: Optional[str]) -> bool:
    try:
        return int((iso or "")[8:10]) in EDU_DAYS
    except ValueError:
        return True


def get_decisions(db: Session, batch_id: str) -> Dict[str, Dict[str, Any]]:
    """What the user decided for each new name of this import: {"party|ravi steels": {"create": True, "group": ..., ...}}."""
    row = db.get(AppSetting, f"import_new|{batch_id}")
    try:
        return json.loads(row.value) if row and row.value else {}
    except ValueError:
        return {}


def _save_decisions(db: Session, batch_id: str, dec: Dict[str, Dict[str, Any]]) -> None:
    key = f"import_new|{batch_id}"
    row = db.get(AppSetting, key)
    if row is None:
        db.add(AppSetting(key=key, value=json.dumps(dec)))
    else:
        row.value = json.dumps(dec)
    db.commit()


def check_doc(ctx: Context, data: Dict[str, Any], others: List[Dict[str, Any]], accept_new: bool) -> Tuple[str, List[Dict[str, str]], Dict[str, Any]]:
    """(label, messages, preview) of one bill / invoice. Nothing is posted."""
    kind, msgs = ctx.kind, []
    P = lambda t: msgs.append({"level": "problem", "text": t})  # noqa: E731
    C = lambda t: msgs.append({"level": "check", "text": t})  # noqa: E731
    N = lambda t: msgs.append({"level": "new", "text": t})  # noqa: E731
    I = lambda t: msgs.append({"level": "info", "text": t})  # noqa: E731
    for t in data.get("read_notes") or []:
        P(t)
    word = WORD[kind]
    if not data.get("date"):
        P(f"The {word} date is missing.")
    if data.get("date_doubt"):
        C(data["date_doubt"])
    if data.get("date") and ctx.books_from and data["date"] < ctx.books_from:
        P(f"{word.capitalize()} date {data['date'][8:10]}-{data['date'][5:7]}-{data['date'][:4]} is before this company's books begin "
          f"({ctx.books_from[8:10]}-{ctx.books_from[5:7]}-{ctx.books_from[:4]}), so Tally would refuse it ('Out of Range'). "
          "Change the date here (Edit), or ask your accountant to move 'Books beginning from' in Tally (Company > Alter).")
    if ctx.edu and data.get("date") and not _edu_day_ok(data["date"]):
        C(f"Date {data['date'][8:10]}-{data['date'][5:7]}-{data['date'][:4]}: Tally was in Educational mode last time, which accepts only "
          "the 1st, 2nd and 31st. If it still is, this will be refused (one is tried; the others wait).")
    if kind in money_import.KINDS:
        preview: Dict[str, Any] = totals(kind, data)
        money_import.check(ctx, data, others, P, C, I, preview)
        return _label(msgs), msgs, preview
    lines = data.get("lines") or []
    if not lines:
        P(f"The {word} has no lines.")
    if len(lines) > 50:
        P(f"A {word} can have at most 50 lines.")
    for i, ln in enumerate(lines, start=1):
        where = f"Line {i}" + (f" (row {ln['row']})" if ln.get("row") else "")
        if not (ln.get("amount") or 0) > 0:
            P(f"{where}: the amount before GST is missing or not more than 0.")
        rate = float(ln.get("gst_rate") or 0)
        if ln.get("gst_error"):
            P(f"{where}: {ln['gst_error']}.")
        if rate < 0 or rate > 100:
            P(f"{where}: GST rate {rate:g}% is not possible.")
        elif rate not in STD_RATES:
            C(f"{where}: GST {rate:g}% is not a usual rate (5, 12, 18 or 28). Check it.")
        if kind == "bill":
            if len(ln.get("item") or "") < 2:
                P(f"{where}: the item must be at least 2 letters.")
            if ln.get("gst_amount") is not None and (ln.get("amount") or 0) > 0:
                expect = round(float(ln["amount"]) * rate / 100, 2)
                if abs(float(ln["gst_amount"]) - expect) > 1:
                    C(f"{where}: GST typed Rs. {float(ln['gst_amount']):,.2f}, but {rate:g}% of Rs. {float(ln['amount']):,.2f} is Rs. {expect:,.2f}.")
        elif not ln.get("ledger"):
            P(f"{where}: the sales ledger is missing.")
    t = totals(kind, data)
    if t["gst"] > 0 and not data.get("gst_kind"):
        if data.get("gst_mixed"):
            P(f"Use the same GST on every line of one {word}: CGST and SGST, or IGST.")
        elif data.get("gst_kind_given"):
            P("The GST type is not CGST + SGST or IGST.")
        else:
            C("GST type is empty: CGST + SGST (same state) is used.")
    month = (data.get("date") or "")[:7]
    if month and month in ctx.gst_paid and t["gst"] > 0:
        C(f"The GST of {month} is already paid from TallyFlow. This {word} changes that month's GST: check with your CA.")
    preview: Dict[str, Any] = {**t}

    preview["new"] = []
    if kind == "bill":
        _check_bill(ctx, data, others, P, C, N, I, preview)
    else:
        _check_invoice(ctx, data, others, accept_new, P, C, N, I, preview)

    _check_gstin(ctx, data, others, P, C, I, preview)
    return _label(msgs), msgs, preview


def _label(msgs: List[Dict[str, str]]) -> str:
    levels = {m["level"] for m in msgs}
    return "problem" if "problem" in levels else "new" if "new" in levels else "check" if "check" in levels else "ready"


def _check_gstin(ctx: Context, data, others, P, C, I, preview) -> None:
    typed = data.get("gstin") or ""
    name = ctx.resolve(data.get("party"))[0]
    have = ctx.gstins.get(_key(name), "") if name else ""
    if have:
        preview["gstin"] = have
    if not typed:
        return
    who = "supplier" if ctx.kind == "bill" else "customer"
    try:
        number = gstin_check.clean(typed)
    except ValueError as exc:
        P(f"GST number '{typed}': {exc}")
        return
    party = _key(name or data.get("party"))
    other = next((o.get("gstin") for o in others if o.get("gstin") and o["gstin"] != number
                  and _key(ctx.resolve(o.get("party"))[0] or o.get("party")) == party), "")
    if other:
        P(f"This file gives {data.get('party')} two GST numbers ({other} and {number}). Correct one with Edit.")
    elif have and have != number:
        C(f"Tally already has GST number {have} for this {who}; it stays. Change it on the Add {ctx.kind.title()} screen if {number} is right.")
    elif not have:
        preview["gstin"] = number
        I(f"GST number {number} will be saved on the {who} in Tally.")


def _new_name(ctx: Context, kind: str, name: str, what: str, N, C, I, preview) -> bool:
    """A name that is not in Tally: asks once per name (create it, or use an existing one). True when it may be created."""
    dec = ctx.decision(kind, name)
    near = ctx.closest(name) if kind == "party" else []
    look = ctx.lookalike(name) if kind == "party" else ""
    preview["new"].append({"kind": kind, "name": name, "similar": near, "lookalike": look})
    if not dec.get("create"):
        N(f"{what} '{name}' is not in Tally." + (f" Did you mean: {', '.join(near)}?" if near else "")
          + " Choose: use an existing name, or create it in Tally (New names, above the list).")
        return False
    if look and not dec.get("confirm_similar"):
        N(f"'{name}' looks like '{look}', which is already in Tally. Confirm that it is a different {what.lower()} to create it.")
        return False
    I(f"{what} '{name}' will be created in Tally (group {dec.get('group') or ctx.party_groups[0]}).")
    return True


def _check_bill(ctx: Context, data, others, P, C, N, I, preview) -> None:
    name, how = ctx.resolve(data.get("party"))
    new_ok = False
    if not data.get("party"):
        P("The supplier name is missing.")
    elif not name:
        new_ok = _new_name(ctx, "party", data["party"], "Supplier", N, C, I, preview)
        if new_ok and ctx.tds_on and not (ctx.decision("party", data["party"]).get("pan")):
            C(f"No PAN for the new supplier '{data['party']}': TDS is worked out at the higher no-PAN rate. Add the PAN under New names.")
    elif how == "memory":
        I(f"'{data['party']}' is read as '{name}' (chosen in an earlier import).")
    elif name != data["party"]:
        I(f"Supplier written as '{data['party']}'; Tally's name '{name}' is used.")
    preview["party"] = name or (data.get("party") if new_ok else "")
    if not name and new_ok:
        name = data["party"]                     # a new supplier: the checks below (bill number, TDS) use its name
    seen_lines: Dict[Tuple[str, str, float, float], List[Any]] = {}
    for idx, ln in enumerate(data.get("lines") or [], start=1):
        amt = float(ln.get("amount") or 0)
        item = _key(ln.get("item"))
        if item and amt > 0:
            sig = (item, _key(ln.get("group") or "Fixed Assets"), round(amt, 2), round(float(ln.get("gst_rate") or 0), 2))
            seen_lines.setdefault(sig, []).append((ln.get("row") or idx, ln.get("item") or item, amt))
    for entries in seen_lines.values():
        if len(entries) > 1:
            row_list = ", ".join(str(r) for r, _, _ in entries)
            _, item_label, amt_val = entries[0]
            C(f"Rows {row_list} repeat the same item and amount ({item_label}, Rs. {amt_val:,.2f}): check it was not copied twice in Excel.")
    ref = data.get("ref") or ""
    if not ref:
        P("The bill number is missing.")
    elif name and _ref_key(ref) in ctx.tally_refs.get(name.lower(), set()):
        P(f"Bill {ref} from {name} is already in Tally. It is not posted again.")
    elif name:
        from backend.app.services import pending_queue
        if pending_queue.waiting_bill(ctx.db, ctx.company, ref, name):
            P(f"Bill {ref} from {name} is already saved in Pending, waiting for Tally.")
    t = data.get("tds") or {}
    month = (data.get("date") or "")[:7]
    if not ctx.tds_on:
        if t.get("mode"):
            C("TDS is switched off for this company, so the TDS columns are not used.")
        return
    mode = t.get("mode")
    if not mode:
        P("TDS is on for this company: fill the TDS column (Deduct, Exempt or Not applicable).")
        return
    choice: Dict[str, Any] = {"mode": mode}
    if mode in ("DEDUCT", "EXEMPT"):
        sec = ctx.sections.get((t.get("section") or "").lower())
        if not t.get("section"):
            P("Choose the TDS section code (see the 'TDS sections' sheet of the template).")
            return
        if sec is None:
            P(f"TDS section code '{t['section']}' is not in TallyFlow's TDS sections.")
            return
        if (sec.schedule == "EXEMPT") != (mode == "EXEMPT"):
            P(f"'{t['section']}' is {'an exemption' if sec.schedule == 'EXEMPT' else 'a section to deduct'}, but TDS says {mode.title()}.")
            return
        choice["section_id"] = sec.id
        if sec.rate_type == "IN_FORCE":
            if t.get("rate") is None:
                P(f"Section {t['section']} needs the TDS rate in force: fill 'TDS rate %'.")
                return
            choice["typed_rate"] = float(t["rate"])
    elif not t.get("reason"):
        P("TDS is Not applicable: write why in 'Why TDS does not apply'.")
        return
    else:
        choice["reference"] = t["reason"]
    if not (name and data.get("date") and preview["total"] > 0):
        return
    from backend.app.services import tds_register
    try:
        dec = tds_register.decision_for_bill(ctx.db, ctx.company, name, data["date"], preview["total"], preview["gst"], choice)
    except HTTPException as exc:
        P(f"TDS: {exc.detail if isinstance(exc.detail, str) else (exc.detail or {}).get('message', 'refused')}")
        return
    if dec:
        s = tds_register.summary(dec)
        preview["tds"] = s["tds_amount"]
        preview["tds_text"] = (f"TDS Rs. {s['tds_amount']:,.2f} ({s['rate']:g}% u/s {s['section']})" if s["tds_amount"] > 0
                               else f"No TDS: {s['outcome'].replace('_', ' ').lower()}")
        if s["tds_amount"] >= preview["total"] - 0.004:
            P(f"TDS Rs. {s['tds_amount']:,.2f} is not less than the bill. Check the section and amount.")
        if s["tds_amount"] > 0 and month in ctx.tds_paid:
            C(f"The TDS of {month} is already marked paid. This bill adds Rs. {s['tds_amount']:,.2f} of TDS to that month.")
    same = [o for o in others if ctx.resolve(o.get("party"))[0] == name and (o.get("date") or "") <= (data.get("date") or "")]
    if same and mode == "DEDUCT" and name:
        C(f"{len(same)} earlier bill(s) of {name} are in this file. TDS is worked out again when posting, in date order, "
          "so the year's total includes them; it may differ from what is shown here.")


def _check_invoice(ctx: Context, data, others, accept_new, P, C, N, I, preview) -> None:
    name, how = ctx.resolve(data.get("party"))
    if not data.get("party"):
        P("The customer name is missing.")
    elif not name:
        if accept_new:
            I(f"New customer '{data['party']}' will be created in Tally (group {data.get('customer_group') or 'Sundry Debtors'}).")
        else:
            _new_name(ctx, "party", data["party"], "Customer", N, C, I, preview)
    elif how == "memory":
        I(f"'{data['party']}' is read as '{name}' (chosen in an earlier import).")
    preview["party"] = name or data.get("party")
    new_ledgers = sorted({ln["ledger"] for ln in data.get("lines") or [] if ln.get("ledger") and ln["ledger"].strip().lower() not in ctx.ledgers})
    for led in new_ledgers:
        if led.strip().lower() in ctx.all_ledgers:
            P(f"'{led}' is a ledger in Tally, but not a sales / income ledger. Use a ledger under Sales Accounts or Income.")
            continue
        under = next((ln.get("group") for ln in data.get("lines") or [] if ln.get("ledger") == led), None) or "Sales Accounts"
        if under.strip().lower() not in ctx.income_groups:
            P(f"'{under}' is not an income group in Tally. For the new ledger '{led}' use: {', '.join(sorted(ctx.income_groups.values()))}.")
        elif accept_new:
            I(f"New sales ledger '{led}' will be created in Tally under {under}.")
        else:
            _new_name(ctx, "ledger", led, "Sales ledger", N, C, I, preview)
    ref = data.get("ref") or ""
    if ref:
        if _ref_key(ref) in ctx.invoice_refs:
            P(f"Invoice number {ref} is already used in Tally. Change it, or leave it empty for the next number.")
        else:
            from backend.app.services import pending_queue
            if pending_queue.waiting_invoice(ctx.db, ctx.company, ref):
                P(f"Invoice {ref} is already saved in Pending, waiting for Tally.")
    else:
        I("No invoice number: the next number is given when it is posted.")


def _party_match_key(ctx: Context, doc_data: Dict[str, Any]) -> str:
    resolved = ctx.resolve(doc_data.get("party"))[0]
    return (resolved or _norm(doc_data.get("party"))).strip().lower()


def _duplicate_in_batch_msg(ctx: Context, kind: str, target_data: Dict[str, Any], others: List[Tuple[ImportDoc, Dict[str, Any]]]) -> str:
    ref = target_data.get("ref") or ""
    ref_k = _ref_key(ref)
    if not ref_k and kind not in money_import.KINDS:
        return ""
    if kind == "invoice":
        dups = [(o, od) for o, od in others if _ref_key(od.get("ref")) == ref_k]
        if not dups:
            return ""
        if any(o.status in ("posted", "pending") for o, _ in dups):
            return f"Invoice number {ref} was already posted in this import."
        return f"Invoice number {ref} is used twice in this file."
    p_key = _party_match_key(ctx, target_data)
    if not p_key:
        return ""
    if kind in money_import.KINDS:
        rows = [str(r) for o, od in others if money_import.same_entry(target_data, od, p_key, _party_match_key(ctx, od))
                for r in json.loads(o.rows or "[]")]
        return f"The same {kind} is also on row {', '.join(rows)} of this file." if rows else ""
    dups = [(o, od) for o, od in others if _ref_key(od.get("ref")) == ref_k and _party_match_key(ctx, od) == p_key]
    if not dups:
        return ""
    who = ctx.resolve(target_data.get("party"))[0] or target_data.get("party") or ""
    if any(o.status in ("posted", "pending") for o, _ in dups):
        return f"Bill {ref} from {who} was already posted in this import."
    rows_txt = ", ".join(str(r) for o, _ in dups for r in json.loads(o.rows or "[]"))
    return f"Bill {ref} from {who} is used on another line of this file (row {rows_txt})."


def check_batch(db: Session, batch: ImportBatch, only: Optional[int] = None) -> None:
    """Check every waiting bill / invoice of the import again (or just one) and save the labels."""
    docs = db.query(ImportDoc).filter(ImportDoc.batch_id == batch.id).order_by(ImportDoc.seq).all()
    datas = {d.id: json.loads(d.data) for d in docs}
    ctx = Context(db, batch.company, batch.kind, list(datas.values()), batch.id)
    active = [(o, datas[o.id]) for o in docs if o.status not in ("skipped", "undone")]
    going: List[Dict[str, Any]] = []      # payments / receipts above this row that will be posted: they use up the bill
    for d in docs:
        if d.status not in ("waiting", "failed") or (only is not None and d.id != only):
            continue
        earlier = going if batch.kind in money_import.KINDS else \
            [datas[o.id] for o in docs if o.seq < d.seq and o.include and o.status != "skipped"]
        label, msgs, preview = check_doc(ctx, datas[d.id], earlier, bool(d.accept_new))
        dup_msg = _duplicate_in_batch_msg(ctx, batch.kind, datas[d.id], [(o, od) for o, od in active if o.id != d.id])
        if dup_msg:
            label = "problem"
            msgs.append({"level": "problem", "text": dup_msg})
        if batch.kind in money_import.KINDS and label != "problem" and d.include:
            going.append(datas[d.id])
        d.label, d.messages = label, json.dumps(msgs)
        res = json.loads(d.result or "{}")
        res["preview"] = preview
        d.result = json.dumps(res)
    db.commit()


# ----------------------------------------------------------------------------- the import (create, list, edit)

def create(db: Session, user: User, company: str, kind: str, file_name: str, content: bytes) -> ImportBatch:
    rows = read_rows(content, kind)
    datas = group_docs(kind, rows)
    batch = ImportBatch(id=uuid.uuid4().hex[:12], company=company, kind=kind, file_name=(file_name or "")[:200], status="checked",
                        created_by=user.username, created_at=datetime.now())
    db.add(batch)
    order = sorted(range(len(datas)), key=lambda i: (datas[i].get("date") or "9999", datas[i]["lines"][0]["row"] if datas[i]["lines"] else 0))
    for seq, i in enumerate(order, start=1):
        rows_of = [ln["row"] for ln in datas[i]["lines"]]
        db.add(ImportDoc(batch_id=batch.id, seq=seq, rows=json.dumps(rows_of), data=json.dumps(datas[i])))
    db.commit()
    check_batch(db, batch)
    _audit(user, "IMPORT_CHECKED", company, batch.id, f"Checked {kind} import '{file_name}': {len(datas)} {WORD[kind]}s from {len(rows)} rows")
    return batch


def get_batch(db: Session, user: User, batch_id: str) -> ImportBatch:
    from backend.app.deps import verify_company_scope
    b = db.get(ImportBatch, batch_id)
    if b is None:
        raise _err(404, "This import was not found.")
    verify_company_scope(b.company, user)
    if not _allowed(user, PERMISSION[b.kind]):
        raise _err(403, "You do not have permission for this import.")
    return b


def _allowed(user: User, perm: str) -> bool:
    from backend.app.deps import require_permission
    try:
        require_permission(perm)(user)
        return True
    except HTTPException:
        return False


def to_dict(db: Session, b: ImportBatch) -> Dict[str, Any]:
    docs = db.query(ImportDoc).filter(ImportDoc.batch_id == b.id).order_by(ImportDoc.seq).all()
    items = []
    for d in docs:
        data, res = json.loads(d.data), json.loads(d.result or "{}")
        items.append({"id": d.id, "seq": d.seq, "rows": json.loads(d.rows), "data": data, "label": d.label, "messages": json.loads(d.messages),
                      "include": bool(d.include), "accept_new": bool(d.accept_new), "status": d.status, "result": res,
                      "postable": _postable(d)})
    count = lambda pred: sum(1 for x in items if pred(x))  # noqa: E731
    money = lambda pred, k: round(sum(float((x["result"].get("preview") or {}).get(k) or 0) for x in items if pred(x)), 2)  # noqa: E731
    return {
        "id": b.id, "company": b.company, "kind": b.kind, "file_name": b.file_name, "status": b.status, "created_by": b.created_by,
        "created_at": b.created_at.isoformat(timespec="seconds") if b.created_at else None, "docs": items,
        "counts": {"total": len(items), "lines": sum(len(x["data"].get("lines") or []) for x in items),
                   **{k: count(lambda x, k=k: x["label"] == k and x["status"] in ("waiting", "failed")) for k in ("ready", "check", "new", "problem")},
                   **{k: count(lambda x, k=k: x["status"] == k) for k in ("waiting", "posted", "pending", "failed", "skipped", "undone")},
                   "to_post": count(lambda x: x["postable"] and x["status"] == "waiting"),
                   "to_retry": count(lambda x: x["postable"] and x["status"] == "failed")},
        "tally_edu": tally_is_edu(db, b.company),
        "totals": {"to_post": {k: money(lambda x: x["postable"] and x["status"] == "waiting", k) for k in ("base", "gst", "total", "tds")},
                   "all": {k: money(lambda x: True, k) for k in ("base", "gst", "total", "tds")}},
        "new_names": new_names(db, b, items),
        "party_groups": _party_groups(b),
    }


def _party_groups(b: ImportBatch) -> List[str]:
    """The groups a new supplier / customer can be created in: those that exist in Tally (read cached; a default when offline)."""
    default = ["Sundry Creditors" if b.kind in SUPPLIER_KINDS else "Sundry Debtors"]
    try:
        return list(tally_gateway.fetch_masters(b.company).get("creditor_groups" if b.kind == "bill" else "debtor_groups") or default)
    except Exception:  # noqa: BLE001
        return default


def new_names(db: Session, b: ImportBatch, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Every name of the import that is not in Tally, once, with how many bills / invoices use it and what was decided."""
    dec = get_decisions(db, b.id)
    out: Dict[str, Dict[str, Any]] = {}
    for x in items:
        if x["status"] not in ("waiting", "failed"):
            continue
        for n in (x["result"].get("preview") or {}).get("new") or []:
            key = f"{n['kind']}|{_key(n['name'])}"
            row = out.setdefault(key, {"key": key, "kind": n["kind"], "name": n["name"], "similar": n.get("similar") or [],
                                       "lookalike": n.get("lookalike") or "", "docs": 0, **{k: v for k, v in (dec.get(key) or {}).items()}})
            row["docs"] += 1
    rows = sorted(out.values(), key=lambda r: (r["kind"] != "party", r["name"].lower()))
    for r in rows:   # two spellings of one name in the file ('AADHITH.M' / 'Aadhith M'): one of them is to be used for both
        r["twins"] = [o["name"] for o in rows if o is not r and o["kind"] == r["kind"] and _twins(r["name"], o["name"])]
    return rows


def _squash(s: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", _key(s))


def _twins(a: str, b: str) -> bool:
    x, y = _squash(a), _squash(b)
    return bool(x) and (x == y or difflib.SequenceMatcher(None, x, y).ratio() >= 0.88)


def _doc_items(db: Session, b: ImportBatch) -> List[Dict[str, Any]]:
    return [{"status": d.status, "result": json.loads(d.result or "{}")} for d in db.query(ImportDoc).filter(ImportDoc.batch_id == b.id).all()]


def _retry_failed_with(db: Session, b: ImportBatch, names: List[str]) -> None:
    """Bills / invoices that failed because of one of these names are checked again."""
    keys = {_key(n) for n in names}
    for d in db.query(ImportDoc).filter(ImportDoc.batch_id == b.id, ImportDoc.status == "failed").all():
        if any(_key(n.get("name")) in keys for n in (json.loads(d.result or "{}").get("preview") or {}).get("new") or []) \
                or _key(json.loads(d.data).get("party")) in keys:
            d.status, d.result = "waiting", json.dumps({k: v for k, v in json.loads(d.result or "{}").items() if k == "preview"})


def safe_to_create(n: Dict[str, Any]) -> bool:
    """A new customer / supplier that can be created with one click for all: nothing like it in Tally or elsewhere in the file."""
    return n["kind"] == "party" and not n.get("create") and not n.get("similar") and not n.get("lookalike") and not n.get("twins")


def create_all(db: Session, user: User, b: ImportBatch, group: Optional[str] = None) -> int:
    """'Create all new names': every new customer / supplier that is safe_to_create is allowed, under one group. Names that
    look like a name in Tally or another name of the file are left for the user to decide one by one."""
    todo = [n for n in new_names(db, b, _doc_items(db, b)) if safe_to_create(n)]
    if not todo:
        return 0
    ctx = Context(db, b.company, b.kind, [], b.id)
    groups = ctx.party_groups
    grp = (group or groups[0]).strip()
    if grp.lower() not in {g.lower() for g in groups}:
        raise _err(422, f"Choose a group that exists in Tally under {'Sundry Creditors' if b.kind == 'bill' else 'Sundry Debtors'}: {', '.join(groups)}.")
    grp = next(g for g in groups if g.lower() == grp.lower())
    dec = get_decisions(db, b.id)
    now = datetime.now().isoformat(timespec="seconds")
    for n in todo:
        dec[n["key"]] = {"create": True, "name": n["name"].strip(), "group": grp, "confirm_similar": False, "by": user.username, "at": now}
    _save_decisions(db, b.id, dec)
    _retry_failed_with(db, b, [n["name"] for n in todo])
    db.commit()
    check_batch(db, b)
    word = "supplier" if b.kind == "bill" else "customer"
    _audit(user, "IMPORT_NEW_NAME", b.company, b.id, f"Import {b.id}: {len(todo)} new {word}s allowed at once (group {grp}): "
           + ", ".join(n["name"] for n in todo)[:900])
    return len(todo)


def decide_name(db: Session, user: User, b: ImportBatch, kind: str, name: str, action: str, group: Optional[str] = None,
                pan: Optional[str] = None, confirm_similar: bool = False, use: Optional[str] = None) -> None:
    """The user's choice for one new name: create it in Tally (with group / PAN), use an existing Tally name instead, or undo the choice."""
    if kind not in ("party", "ledger"):
        raise _err(422, "Unknown kind of name.")
    key = f"{kind}|{_key(name)}"
    dec = get_decisions(db, b.id)
    word = ("Supplier" if b.kind == "bill" else "Customer") if kind == "party" else "Sales ledger"
    if action in ("use", "merge"):
        if action == "use":
            ctx = Context(db, b.company, b.kind, [], b.id)
            pool = ctx.by_lower if kind == "party" else ctx.ledgers
            target = pool.get(_key(use))
            if not target:
                raise _err(422, f"'{use}' is not a {word.lower()} in Tally.")
        else:   # the same name spelt another way in this file: that spelling is used for both
            target = next((n["name"] for n in new_names(db, b, _doc_items(db, b)) if n["kind"] == kind and _key(n["name"]) == _key(use)
                           and _key(use) != _key(name)), "")
            if not target:
                raise _err(422, f"'{use}' is not another new name in this file.")
        for d in db.query(ImportDoc).filter(ImportDoc.batch_id == b.id).all():
            if d.status not in ("waiting", "failed"):
                continue
            data = json.loads(d.data)
            changed = False
            if kind == "party" and _key(data.get("party")) == _key(name):
                data["party"], changed = target, True
            if kind == "ledger":
                for ln in data.get("lines") or []:
                    if _key(ln.get("ledger")) == _key(name):
                        ln["ledger"], changed = target, True
            if changed:
                d.data = json.dumps(data)
        if kind == "party" and action == "use":
            remember(db, b.company, b.kind, name, target)
        dec.pop(key, None)
        summary = f"Import {b.id}: '{name}' changed to the existing {word.lower()} '{target}'" if action == "use" else \
            f"Import {b.id}: '{name}' written as '{target}' (one {word.lower()} spelt two ways in the file)"
    elif action == "create":
        ctx = Context(db, b.company, b.kind, [], b.id)
        groups = ctx.party_groups if kind == "party" else ["Sales Accounts"]
        grp = (group or groups[0]).strip()
        if kind == "party" and grp.lower() not in {g.lower() for g in groups}:
            raise _err(422, f"Choose a group that exists in Tally under {'Sundry Creditors' if b.kind == 'bill' else 'Sundry Debtors'}: {', '.join(groups)}.")
        entry = {"create": True, "name": name.strip(), "group": next((g for g in groups if g.lower() == grp.lower()), grp), "confirm_similar": bool(confirm_similar),
                 "by": user.username, "at": datetime.now().isoformat(timespec="seconds")}
        if pan:
            if b.kind != "bill" or kind != "party":
                raise _err(422, "A PAN is only asked for a new supplier.")
            from backend.app.services import tds_master
            saved = tds_master.save_profile(db, b.company, name.strip(), {"pan": pan.strip().upper()}, user)   # 422 when the PAN is not valid
            entry["pan"] = saved.get("pan")
        elif (dec.get(key) or {}).get("pan"):
            entry["pan"] = dec[key]["pan"]
        dec[key] = entry
        summary = f"Import {b.id}: new {word.lower()} '{name}' allowed (group {entry['group']}" + (f", PAN {entry['pan']}" if entry.get("pan") else "") + ")"
    elif action == "undo":
        dec.pop(key, None)
        summary = f"Import {b.id}: choice for '{name}' removed"
    else:
        raise _err(422, "Action must be create, use, merge or undo.")
    _save_decisions(db, b.id, dec)
    _retry_failed_with(db, b, [name])
    db.commit()
    check_batch(db, b)
    _audit(user, "IMPORT_NEW_NAME", b.company, b.id, summary)


def _postable(d: ImportDoc) -> bool:
    return d.status in ("waiting", "failed") and bool(d.include) and d.label in ("ready", "check")


def edit_doc(db: Session, user: User, b: ImportBatch, doc_id: int, changes: Dict[str, Any]) -> None:
    d = db.get(ImportDoc, doc_id)
    if d is None or d.batch_id != b.id:
        raise _err(404, "This row of the import was not found.")
    if "skip" in changes:
        want_skip = bool(changes["skip"])
        if want_skip:
            if d.status not in ("waiting", "failed"):
                raise _err(409, f"This {WORD[b.kind]} is already {d.status}; it cannot be skipped.")
            d.status = "skipped"
            d.include = 0
        else:
            if d.status != "skipped":
                raise _err(409, f"This {WORD[b.kind]} is {d.status}, not skipped.")
            d.status = "waiting"
            d.include = 1
        db.commit()
        check_batch(db, b)
        _audit(user, "IMPORT_ROW_SKIPPED" if want_skip else "IMPORT_ROW_RESTORED", b.company, b.id,
               f"Import {b.id}: {WORD[b.kind]} on rows {', '.join(map(str, json.loads(d.rows)))} "
               + ("skipped (ignored)" if want_skip else "restored for checking"))
        return
    if d.status not in ("waiting", "failed"):
        raise _err(409, f"This {WORD[b.kind]} is already {d.status}; it cannot be changed here.")
    data = json.loads(d.data)
    old = json.dumps(data, sort_keys=True)
    if "include" in changes:
        d.include = 1 if changes["include"] else 0
    if "accept_new" in changes:
        d.accept_new = 1 if changes["accept_new"] else 0
    new = changes.get("data") or {}
    unknown = set(new) - EDITABLE[b.kind]
    if unknown:
        raise _err(422, f"These cannot be changed: {', '.join(sorted(unknown))}.")
    if d.status == "failed" and (new or changes.get("include") or changes.get("accept_new")):
        res = json.loads(d.result or "{}")
        d.status = "waiting"                                          # fixed: posted again with the next Post
        res = {k: v for k, v in res.items() if k == "preview"}       # the old Tally answer no longer applies
        d.result = json.dumps(res)
    if new:
        typed_party = data.get("party")
        data.update(new)
        if b.kind in money_import.KINDS:
            if "amount" in new:
                data["lines"][0]["amount"] = new["amount"]
        elif "gstin" in new:
            data["gstin"] = "".join(str(new["gstin"] or "").split()).upper()
        data["read_notes"], data["date_doubt"] = [], ""            # the user has looked at it: what was typed now stands
        if "gst_kind" in new:
            data["gst_kind_given"] = bool(new["gst_kind"])
        if "party" in new and new["party"] and typed_party and _key(new["party"]) != _key(typed_party):
            remember(db, b.company, b.kind, typed_party, new["party"])
        d.data = json.dumps(data)
    db.commit()
    check_batch(db, b, only=None if (b.kind in money_import.KINDS or "gstin" in new or "party" in new or "ref" in new or "date" in new or "include" in changes) else d.id)
    _audit(user, "IMPORT_ROW_EDITED", b.company, b.id, f"Import {b.id}: {WORD[b.kind]} on rows {', '.join(map(str, json.loads(d.rows)))} changed",
           old=json.loads(old), new={**data, **{k: changes[k] for k in ("include", "accept_new") if k in changes}})


# ----------------------------------------------------------------------------- posting

def _bill_request(b: ImportBatch, data: Dict[str, Any], ctx_tds_on: bool, db: Session) -> Any:
    from backend.app.schemas import BillCreateRequest
    from backend.app.services import tds_master
    name = data.get("_tally_party") or data["party"]
    body: Dict[str, Any] = {
        "company": b.company, "vendor": name, "ref": data["ref"], "date": data["date"], "amount": 1,
        "lines": [{"item": ln["item"], "group": ln.get("group") or "Fixed Assets", "amount": ln["amount"], "gst_rate": ln.get("gst_rate") or 0,
                   "gst_amount": ln.get("gst_amount")} for ln in data["lines"]],
        "gst_kind": data.get("gst_kind") or "intra",
        "party_gstin": data.get("gstin") or "",
    }
    if data.get("credit_days") is not None:
        body["credit_days"] = data["credit_days"]
    if data.get("_new_group"):
        body["vendor_group"] = data["_new_group"]
    t = data.get("tds") or {}
    if tds_master.is_enabled(db, b.company) and t.get("mode"):
        choice: Dict[str, Any] = {"mode": t["mode"]}
        if t["mode"] in ("DEDUCT", "EXEMPT"):
            sec = next((s for s in db.query(TdsSection).all() if tpl.section_code(s.schedule, s.serial).lower() == (t.get("section") or "").lower()), None)
            choice["section_id"] = sec.id if sec else None
            if sec is not None and sec.rate_type == "IN_FORCE" and t.get("rate") is not None:
                choice["typed_rate"] = float(t["rate"])
        else:
            choice["reference"] = t.get("reason") or ""
        body["tds"] = choice
    return BillCreateRequest.model_validate(body)


def _invoice_request(b: ImportBatch, data: Dict[str, Any]) -> Any:
    from backend.app.services.customer_posting import InvoiceRequest
    return InvoiceRequest.model_validate({
        "company": b.company, "customer": data.get("_tally_party") or data["party"],
        "customer_group": data.get("_new_group") or data.get("customer_group") or "Sundry Debtors",
        "invoice_no": data.get("ref") or "", "invoice_date": data["date"], "gst_kind": data.get("gst_kind") or "intra",
        "credit_days": data.get("credit_days"), "party_gstin": data.get("gstin") or "",
        "lines": [{"ledger": ln["ledger"], "group": ln.get("group") or "Sales Accounts", "description": ln.get("description") or "", "amount": ln["amount"], "gst_rate": ln.get("gst_rate") or 0,
                   "gst_amount": ln.get("gst_amount") if ln.get("gst_rate") else None}
                  for ln in data["lines"]],
    })


def _detail(exc: HTTPException) -> str:
    d = exc.detail
    return d if isinstance(d, str) else (d or {}).get("message") or json.dumps(d)


def post_some(db: Session, user: User, b: ImportBatch, limit: int = 5, retry_failed: bool = False) -> Dict[str, Any]:
    """Post up to `limit` more bills / invoices, in order. Called again and again by the screen (progress bar) and by Continue.
    Ones that failed are tried again only when asked (`retry_failed`), after everything still waiting."""
    if b.status == "undone":
        raise _err(409, "This import was undone. Upload the file again to import it.")

    def todo() -> List[ImportDoc]:
        ds = [d for d in db.query(ImportDoc).filter(ImportDoc.batch_id == b.id).order_by(ImportDoc.seq).all() if _postable(d)]
        waiting = [d for d in ds if d.status == "waiting"]
        return waiting or ([d for d in ds if d.status == "failed"] if retry_failed else [])
    docs = todo()
    if (b.status == "checked" or retry_failed) and docs:
        check_batch(db, b)                      # a fresh check against Tally before posting (and before trying again)
        docs = todo()
    b.status = "posting"
    db.commit()
    ctx: Optional[Context] = None
    probed = False                                   # Educational mode remembered: one such date is still tried per Post
    for d in docs[:max(1, min(limit, 25))]:
        data = json.loads(d.data)
        res = json.loads(d.result or "{}")
        if tally_is_edu(db, b.company) and not _edu_day_ok(data.get("date")):
            if probed:
                d.status, res["message"] = "failed", f"Not sent to Tally. {EDU_TEXT}"   # it would be refused: do not wait for Tally
                d.result = json.dumps(res)
                db.commit()
                continue
            probed = True
        try:
            if ctx is None:
                ctx = Context(db, b.company, b.kind, [data], b.id)
            name, _how = ctx.resolve(data.get("party"))
            if name:
                data["_tally_party"] = name
            else:                                  # a new name the user allowed: its group
                data["_new_group"] = ctx.decision("party", data.get("party")).get("group")
            if b.kind in money_import.KINDS:
                out = money_import.post(db, user, ctx, b.company, data, name or data["party"])
                res.update(ref=data.get("ref") or "On Account", party=name or data["party"])
            elif b.kind == "bill":
                from backend.app.routers.bills import post_bill
                out = post_bill(db, user, _bill_request(b, data, ctx.tds_on, db))
                res.update(ref=data["ref"], party=name or data["party"])
            else:
                from backend.app.routers.customers import post_invoice_entry
                out = post_invoice_entry(db, user, _invoice_request(b, data))
                res.update(ref=out.get("invoice_no") or data.get("ref"), party=out.get("customer") or name or data["party"])
            res.update(voucher_no=out.get("voucher_no"), tally_id=out.get("tally_id"), pending_id=out.get("pending_id"),
                       message=out.get("message") or "", tds=(out.get("tds") or {}).get("tds_amount"))
            d.status = "pending" if out.get("queued") else "posted"
            if d.status == "posted" and not _edu_day_ok(data.get("date")):
                row = db.get(AppSetting, _edu_key(b.company))
                if row is None or row.value != "0":
                    _set_edu(db, b.company, "0")              # a licensed Tally: any date in the books works
        except HTTPException as exc:
            db.rollback()
            d = db.get(ImportDoc, d.id)
            d.status, res["message"] = "failed", _detail(exc)
            if _edu_refusal(res["message"]) and not _edu_day_ok(data.get("date")):
                if _date_refused(db, b.company):              # the second refused date: Educational mode, remembered
                    probed = True
                    res["message"] = f"{EDU_TEXT} (Tally said: {_detail(exc)[:160]})"
        except Exception as exc:  # noqa: BLE001 - one bad document never stops the others
            db.rollback()
            d = db.get(ImportDoc, d.id)
            d.status, res["message"] = "failed", f"{type(exc).__name__}: {exc}"
        d.result = json.dumps(res)
        db.commit()
    left = [d for d in db.query(ImportDoc).filter(ImportDoc.batch_id == b.id).all() if _postable(d) and d.status == "waiting"]
    if not left and not docs:                       # nothing was waiting: no new posting, nothing to log
        b.status = "done"
        db.commit()
        return to_dict(db, b)
    if not left:
        b.status = "done"
        b.updated_at = datetime.now()
        db.commit()
        out = to_dict(db, b)
        _audit(user, "IMPORT_POSTED", b.company, b.id, f"Import {b.id} ({b.file_name}): {out['counts']['posted']} posted, "
                                                       f"{out['counts']['pending']} in Pending, {out['counts']['failed']} failed")
    return to_dict(db, b)


# ----------------------------------------------------------------------------- undo

def undo(db: Session, user: User, b: ImportBatch, reason: str) -> Dict[str, Any]:
    """Delete from Tally (by MasterID) every bill / invoice this import posted, newest first. A paid one is left and reported."""
    reason = (reason or "").strip() or "Undo of an Excel import"
    docs = db.query(ImportDoc).filter(ImportDoc.batch_id == b.id, ImportDoc.status.in_(("posted", "pending"))).order_by(ImportDoc.seq.desc()).all()
    done, kept = 0, []
    for d in docs:
        res = json.loads(d.result or "{}")
        data = json.loads(d.data)
        try:
            if d.status == "pending":
                entry = db.get(PendingEntry, res.get("pending_id"))
                if entry is not None and entry.status != "cancelled":
                    from backend.app.services import pending_queue
                    if entry.status not in pending_queue.OPEN_STATUSES:
                        raise _err(409, "It was posted from Pending in the meantime; delete it from the statement.")
                    pending_queue.cancel_entry(db, entry, user)
            elif b.kind in money_import.KINDS:
                money_import.undo(db, user, b.kind, b.company, res.get("party") or data["party"], res.get("tally_id") or "", reason)
            elif b.kind == "bill":
                _undo_bill(db, user, b.company, res.get("party") or data["party"], res.get("ref") or data["ref"], res.get("tally_id"), reason)
            else:
                from backend.app.services import customer_changes
                customer_changes.delete_invoice(db, user, b.company, res.get("party") or data["party"], res.get("ref"), reason)
            d.status = "undone"
            res["message"] = f"Undone: {reason}"
            done += 1
        except HTTPException as exc:
            db.rollback()
            d = db.get(ImportDoc, d.id)
            res["undo_error"] = _detail(exc)
            kept.append(f"{res.get('ref') or data.get('ref')} ({res.get('party') or data.get('party')}): {_detail(exc)}")
        d.result = json.dumps(res)
        db.commit()
    if not kept:
        b.status = "undone"
    b.updated_at = datetime.now()
    db.commit()
    _audit(user, "IMPORT_UNDONE", b.company, b.id, f"Undo of import {b.id} ({b.file_name}): {done} deleted from Tally / Pending"
                                                   + (f", {len(kept)} kept: {'; '.join(kept)}" if kept else "") + f". Reason: {reason}")
    out = to_dict(db, b)
    created = [v for k, v in get_decisions(db, b.id).items() if v.get("create")]
    out["undo"] = {"deleted": done, "kept": kept,
                   "names_left": [v.get("name") or k.split("|", 1)[1] for k, v in get_decisions(db, b.id).items() if v.get("create")]}
    if created:
        out["undo"]["note"] = ("New suppliers / customers / ledgers created by this import stay in Tally as empty ledgers "
                               "(Tally keeps ledgers); delete them in Tally if they are not needed.")
    return out


def _undo_bill(db: Session, user: User, company: str, vendor: str, ref: str, tag: Optional[str], reason: str) -> None:
    """Delete exactly this supplier's bill (supplier AND number must match one open bill) by its MasterID."""
    from backend.app.services import attachments, customer_changes, tds_register, unpaid_bills, voucher_folders
    tally_gateway._forget_company_reads(company)
    rows = [r for r in tally_gateway.fetch_unpaid_bills([company])
            if _ref_key(r.get("ref")) == _ref_key(ref) and _key(r.get("vendor")) == _key(vendor)]
    if len(rows) != 1:
        raise _err(409, unpaid_bills.change_problem(None, ref, "deleted") if not rows else
                   f"Tally has {len(rows)} open bills {ref} from {vendor}; delete it from the statement.")
    problem = unpaid_bills.change_problem(rows[0], ref, "deleted")
    if problem:
        raise _err(409, problem)
    if not rows[0].get("master_id"):
        raise _err(409, f"Could not identify bill {ref} exactly in Tally; delete it in Tally.")
    raw = {"date": rows[0].get("date"), "voucher_no": rows[0].get("voucher_no"), "master_id": rows[0]["master_id"]}
    tally_gateway.execute_tally_write(lambda: customer_changes.delete_voucher(company, raw, "Journal"))
    tally_gateway.clear_read_cache()
    entries = tds_register.live_for_bill(db, company, ref, tag=tag, vendor=vendor)
    if entries:
        tds_register.void(db, entries, user, f"bill deleted ({reason})")
    attachments.mark_bill_deleted(db, company, ref)
    voucher_folders.mark_deleted_by_tag(db, tag) if tag else voucher_folders.mark_bill_deleted(db, company, ref, user)
    _audit(user, "BILL_DELETE", company, ref, f"Deleted bill {ref} of {vendor} (Tally MasterID {raw['master_id']}): {reason}")


# ----------------------------------------------------------------------------- result file and audit

def result_xlsx(db: Session, b: ImportBatch) -> bytes:
    from backend.app.services import excel_export as xl
    out = to_dict(db, b)
    money_kind = b.kind in money_import.KINDS
    status_text = {"posted": "Posted", "pending": "Saved in Pending (Tally offline)", "failed": "Not posted", "waiting": "Not posted yet",
                   "skipped": "Skipped", "undone": "Undone (deleted again)"}
    rows = []
    for d in out["docs"]:
        data, res = d["data"], d["result"]
        st = status_text.get(d["status"], d["status"])
        if d["status"] == "waiting" and not d["postable"]:
            st = "Skipped (unticked)" if not d["include"] else "Not posted: " + d["label"]
        why = res.get("message") or "; ".join(m["text"] for m in d["messages"] if m["level"] in ("problem", "check", "new"))
        for i, ln in enumerate(data.get("lines") or []):
            first = i == 0
            rows.append([ln.get("row"), xl.dmy(data.get("date") or "") if first else "", (res.get("party") or data.get("party")) if first else "",
                         (res.get("ref") or data.get("ref") or "") if first else "", ln.get("item") or ln.get("ledger") or "",
                         float(ln.get("amount") or 0), *_gst_columns(data.get("gst_kind"), _line_gst(b.kind, ln)),
                         st if first else "", (res.get("voucher_no") or "") if first else "", why if first else ""])
    if money_kind:
        rows = []
        for d in out["docs"]:
            data, res = d["data"], d["result"]
            st = status_text.get(d["status"], d["status"])
            if d["status"] == "waiting" and not d["postable"]:
                st = "Skipped (unticked)" if not d["include"] else "Not posted: " + d["label"]
            why = res.get("message") or "; ".join(m["text"] for m in d["messages"] if m["level"] in ("problem", "check"))
            rows.append([d["rows"][0], xl.dmy(data.get("date") or ""), res.get("party") or data.get("party"), data.get("ref") or "On Account",
                         float(data.get("amount") or 0), data.get("mode") or "", data.get("bank_account") or "", data.get("instrument_ref") or "",
                         st, res.get("voucher_no") or "", why])
        head = ["Row", "Date", "Supplier" if b.kind == "payment" else "Customer", "Bill no" if b.kind == "payment" else "Invoice no",
                "Amount", "Paid by", "Bank account", "UTR / cheque no", "Status", "Tally voucher", "Reason / notes"]
        return xl.workbook([f"Import result - {b.company}", f"{b.file_name} · {out['counts']['posted']} posted, {out['counts']['failed']} not posted"],
                           [("Result", head, rows, [5], [6, 12, 28, 16, 14, 18, 22, 18, 22, 12, 80])])
    head = ["Row", "Date", "Supplier" if b.kind == "bill" else "Customer", "Bill no" if b.kind == "bill" else "Invoice no",
            "Item" if b.kind == "bill" else "Sales ledger", "Amount before GST", "CGST", "SGST", "IGST", "Status", "Tally voucher", "Reason / notes"]
    return xl.workbook([f"Import result - {b.company}", f"{b.file_name} · {out['counts']['posted']} posted, {out['counts']['failed']} not posted"],
                       [("Result", head, rows, [6, 7, 8, 9], [6, 12, 28, 16, 24, 14, 10, 10, 10, 22, 12, 80])])


def _audit(user: User, action: str, company: str, ref: str, summary: str, old: Any = None, new: Any = None) -> None:
    from src.audit_service import log_activity
    try:
        log_activity(username=user.username, role=user.role, action=action, company=company, target_ref=ref,
                     old_values=old, new_values=new, diff_summary=summary, status="SUCCESS")
    except Exception:
        pass


def list_batches(db: Session, company: str, kind: str, limit: int = 10) -> List[Dict[str, Any]]:
    rows = db.query(ImportBatch).filter(ImportBatch.kind == kind).order_by(ImportBatch.created_at.desc()).all()
    rows = [r for r in rows if r.company.strip().lower() == company.strip().lower()][:limit]
    out = []
    for r in rows:
        docs = db.query(ImportDoc).filter(ImportDoc.batch_id == r.id).all()
        out.append({"id": r.id, "file_name": r.file_name, "status": r.status, "created_by": r.created_by,
                    "created_at": r.created_at.isoformat(timespec="seconds") if r.created_at else None,
                    "docs": len(docs), "posted": sum(1 for d in docs if d.status in ("posted", "pending")),
                    "waiting": sum(1 for d in docs if _postable(d) and d.status == "waiting")})
    return out
