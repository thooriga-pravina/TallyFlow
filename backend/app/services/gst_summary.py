"""GST summary: GST collected on sales (output) and GST paid on purchases (input), month by month, read from Tally.

A voucher counts when it has a GST ledger line: a ledger whose name contains CGST, SGST, UTGST or IGST.
* a credit on a GST ledger is output GST (a sale), a debit is input GST (a purchase);
* a Credit Note (sales return) reduces output GST, a Debit Note (purchase return) reduces input GST;
* the taxable value is the voucher's other lines on the same side as its GST (not the party, not TDS, not round-off);
* the rate is GST / taxable value, snapped to the usual GST rates.
Only what is in Tally is counted. A bill posted with the GST inside the item amount has no GST line, so its
GST cannot be claimed here: the report lists those bills (from TallyFlow's own records) so they can be corrected.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional

RATES = (0.1, 0.25, 1, 1.5, 3, 5, 6, 7.5, 12, 14, 18, 28, 40)
_GST = re.compile(r"(cgst|sgst|utgst|igst)", re.I)


def gst_head(ledger: str) -> Optional[str]:
    """'CGST' / 'SGST' / 'IGST' for a GST ledger name (UTGST counts as SGST), else None."""
    m = _GST.search(ledger or "")
    if not m:
        return None
    k = m.group(1).lower()
    return "IGST" if k == "igst" else "CGST" if k == "cgst" else "SGST"


def snap_rate(rate: float) -> float:
    for r in RATES:
        if abs(rate - r) <= 0.15:
            return float(r)
    return round(rate, 1)


def _r(x: float) -> float:
    return round(float(x) + 0.0, 2)


def _empty() -> Dict[str, float]:
    return {"CGST": 0.0, "SGST": 0.0, "IGST": 0.0}


TRADE_TYPES = ("sales", "purchase", "credit note", "debit note")


FIX_RE = re.compile(r"\[TF-GSTFIX taxable=([0-9.]+)\]")


def correction_taxable(v: Dict[str, Any]) -> Optional[float]:
    """TallyFlow's GST correction journal (GST moved out of a bill's item ledger): the bill's taxable value, else None."""
    m = FIX_RE.search(v.get("narration") or "")
    return float(m.group(1)) if m else None


def _fix_party(v: Dict[str, Any]) -> str:
    m = re.search(r"GST correction for bill .*? of (.*?): GST", v.get("narration") or "")
    return m.group(1).strip() if m else ""


def is_settlement(v: Dict[str, Any], taxable: float) -> bool:
    """A Payment / Journal / Contra / Receipt with GST lines but nothing taxed: it pays GST to the government or sets
    input credit off against output GST (TallyFlow's own GST payment is one). It is not GST on a sale or purchase."""
    vt = (v.get("type") or "").lower()
    return taxable <= 0.004 and not any(t in vt for t in TRADE_TYPES)


def classify(v: Dict[str, Any], party_set: set) -> Optional[Dict[str, Any]]:
    """How a voucher's GST counts: output or input, the GST by head, the taxable value, and whether it is only a GST
    payment / set-off (`settlement`). None when it has no GST line."""
    gst_lines = [(n, a, gst_head(n)) for n, a in v["lines"] if gst_head(n)]
    if not gst_lines:
        return None
    vt = (v.get("type") or "").lower()
    is_cn, is_dn = "credit note" in vt, "debit note" in vt
    heads = _empty()
    for _n, a, h in gst_lines:
        heads[h] += abs(a)
    if is_cn:
        side, sign = "output", -1        # sales return: less output GST
    elif is_dn:
        side, sign = "input", -1         # purchase return: less input GST
    else:
        debit = sum(-a for _n, a, _h in gst_lines if a < 0)
        credit = sum(a for _n, a, _h in gst_lines if a > 0)
        side, sign = ("input", 1) if debit >= credit else ("output", 1)
    gst_sign_negative = side == "input" if not (is_cn or is_dn) else side == "output"   # the GST lines' own direction
    party = v.get("party") or next((n for n, _a in v["lines"] if n.strip().lower() in party_set), "")
    fix = correction_taxable(v)
    if fix is not None:                      # input GST of a bill that had it inside its item amount: a purchase, not a payment
        return {"side": "input", "sign": 1, "heads": heads, "taxable": fix, "party": party or _fix_party(v),
                "is_cn": False, "is_dn": False, "settlement": False}
    taxable = 0.0
    for n, a in v["lines"]:
        low = n.strip().lower()
        if gst_head(n) or low in party_set or low == party.strip().lower() or "tds" in low or "round" in low:
            continue
        if (a < 0) == gst_sign_negative:
            taxable += abs(a)
    return {"side": side, "sign": sign, "heads": heads, "taxable": taxable, "party": party, "is_cn": is_cn, "is_dn": is_dn,
            "settlement": is_settlement(v, taxable)}


def compute(company: str, vouchers: Iterable[Dict[str, Any]], parties: Iterable[str], date_from: str, date_to: str,
            missing_split: Optional[List[Dict[str, Any]]] = None,
            gstins: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """`vouchers` as tally_service.get_gst_vouchers returns them; `parties` are the supplier and customer ledgers."""
    party_set = {p.strip().lower() for p in parties if p}
    numbers = {n.strip().lower(): g for n, g in (gstins or {}).items()}   # GST number of each party ledger
    months: Dict[str, Dict[str, Dict[str, float]]] = defaultdict(lambda: {"output": _empty(), "input": _empty()})
    by_rate: Dict[tuple, Dict[str, float]] = defaultdict(lambda: {"taxable": 0.0, "CGST": 0.0, "SGST": 0.0, "IGST": 0.0, "count": 0})
    rows: List[Dict[str, Any]] = []
    checks: List[Dict[str, Any]] = []
    settlements: List[Dict[str, Any]] = []

    for v in vouchers:
        c = classify(v, party_set)
        if c is None:
            continue
        side, sign, heads, taxable, party, is_cn, is_dn = c["side"], c["sign"], c["heads"], c["taxable"], c["party"], c["is_cn"], c["is_dn"]
        total = heads["CGST"] + heads["SGST"] + heads["IGST"]
        if c["settlement"]:                          # a GST payment or set-off: expected, not a problem, so not under "to check"
            settlements.append({"date": v["date"], "type": v.get("type"), "number": v.get("number"), "ref": v.get("ref") or "", "gst": _r(total)})
            continue
        rate = snap_rate(total / taxable * 100) if taxable > 0.004 else None
        m = v["date"][:7]
        for h in heads:
            months[m][side][h] += sign * heads[h]
        key = (side, rate)
        by_rate[key]["taxable"] += sign * taxable
        for h in heads:
            by_rate[key][h] += sign * heads[h]
        by_rate[key]["count"] += 1
        row = {"date": v["date"], "type": v.get("type"), "number": v.get("number"), "ref": v.get("ref") or "", "party": party,
               "gstin": numbers.get((party or "").strip().lower(), ""),
               "side": side, "return": is_cn or is_dn, "taxable": _r(sign * taxable), "CGST": _r(sign * heads["CGST"]),
               "SGST": _r(sign * heads["SGST"]), "IGST": _r(sign * heads["IGST"]), "gst": _r(sign * total), "rate": rate}
        rows.append(row)
        if heads["IGST"] > 0.004 and (heads["CGST"] > 0.004 or heads["SGST"] > 0.004):
            checks.append({"kind": "mixed", "text": f"{v.get('type')} {v.get('number')} ({party}) has both IGST and CGST/SGST.", **_ref(row)})
        elif abs(heads["CGST"] - heads["SGST"]) > 0.05:
            checks.append({"kind": "halves", "text": f"{v.get('type')} {v.get('number')} ({party}): CGST {heads['CGST']:,.2f} and SGST {heads['SGST']:,.2f} are not equal.", **_ref(row)})

    for b in missing_split or []:
        checks.append({"kind": "inside", "text": f"Bill {b['ref']} of {b['supplier']} ({b['date']}): GST Rs. {b['gst']:,.2f} is inside the item amount in Tally, "
                               "so it is not claimed as input. Use \"Post GST correction\" to move it to Input GST (the bill and its payment stay as they are).",
                       "date": b["date"], "number": "", "party": b["supplier"], "ref": b["ref"], "gst": b["gst"]})

    month_rows = []
    for m in sorted(months):
        o, i = months[m]["output"], months[m]["input"]
        ot, it = sum(o.values()), sum(i.values())
        month_rows.append({"month": m, "output": {k: _r(x) for k, x in o.items()}, "input": {k: _r(x) for k, x in i.items()},
                           "output_total": _r(ot), "input_total": _r(it), "net": _r(ot - it)})
    out_t = _r(sum(r["output_total"] for r in month_rows))
    in_t = _r(sum(r["input_total"] for r in month_rows))
    rate_rows = [{"side": s, "rate": r, "taxable": _r(x["taxable"]), "CGST": _r(x["CGST"]), "SGST": _r(x["SGST"]), "IGST": _r(x["IGST"]),
                  "gst": _r(x["CGST"] + x["SGST"] + x["IGST"]), "count": x["count"]}
                 for (s, r), x in sorted(by_rate.items(), key=lambda kv: (kv[0][0], kv[0][1] if kv[0][1] is not None else 999))]
    rows.sort(key=lambda r: (r["date"], r["number"] or ""))
    return {
        "company": company, "date_from": date_from, "date_to": date_to,
        "totals": {"output": out_t, "input": in_t, "net": _r(out_t - in_t),
                   "output_heads": {h: _r(sum(r["output"][h] for r in month_rows)) for h in ("CGST", "SGST", "IGST")},
                   "input_heads": {h: _r(sum(r["input"][h] for r in month_rows)) for h in ("CGST", "SGST", "IGST")},
                   "vouchers": len(rows)},
        "months": month_rows, "by_rate": rate_rows, "vouchers": rows, "checks": checks, "settlements": settlements,
    }


def _ref(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"date": row["date"], "number": row["number"], "party": row["party"]}


def to_xlsx(rep: Dict[str, Any]) -> bytes:
    from backend.app.services import excel_export as xl
    t = rep["totals"]
    months = [[r["month"], r["output"]["CGST"], r["output"]["SGST"], r["output"]["IGST"], r["output_total"],
               r["input"]["CGST"], r["input"]["SGST"], r["input"]["IGST"], r["input_total"], r["net"]] for r in rep["months"]]
    months.append(["Total", t["output_heads"]["CGST"], t["output_heads"]["SGST"], t["output_heads"]["IGST"], t["output"],
                   t["input_heads"]["CGST"], t["input_heads"]["SGST"], t["input_heads"]["IGST"], t["input"], t["net"]])
    rates = [["Sales (output)" if r["side"] == "output" else "Purchases (input)", f"{r['rate']}%" if r["rate"] is not None else "unknown",
              r["count"], r["taxable"], r["CGST"], r["SGST"], r["IGST"], r["gst"]] for r in rep["by_rate"]]
    vch = [[xl.dmy(r["date"]), r["type"], r["number"], r["ref"], r["party"], r["gstin"], "Output" if r["side"] == "output" else "Input",
            r["taxable"], r["CGST"], r["SGST"], r["IGST"], r["gst"], f"{r['rate']}%" if r["rate"] is not None else ""] for r in rep["vouchers"]]
    sheets = [
        ("By month", ["Month", "Output CGST", "Output SGST", "Output IGST", "Output total", "Input CGST", "Input SGST", "Input IGST", "Input total",
                      "Net (output - input)"], months, [2, 3, 4, 5, 6, 7, 8, 9, 10], [10, 14, 14, 14, 14, 14, 14, 14, 14, 18]),
        ("By rate", ["Side", "Rate", "Vouchers", "Taxable value", "CGST", "SGST", "IGST", "GST"], rates, [4, 5, 6, 7, 8], [18, 10, 10, 16, 14, 14, 14, 14]),
        ("Vouchers", ["Date", "Type", "Vch no", "Reference", "Party", "GSTIN", "Side", "Taxable value", "CGST", "SGST", "IGST", "GST", "Rate"], vch,
         [8, 9, 10, 11, 12], [12, 14, 10, 16, 28, 20, 8, 16, 12, 12, 12, 12, 8]),
    ]
    if rep["checks"]:
        sheets.append(("To check", ["Date", "Party", "What to check"], [[xl.dmy(c.get("date") or ""), c.get("party") or "", c["text"]] for c in rep["checks"]],
                       [], [12, 28, 100]))
    title = [f"GST summary - {rep['company']}", f"{xl.dmy(rep['date_from'])} to {xl.dmy(rep['date_to'])}, read from Tally Prime",
             "Net = output GST - input GST, before any GST credit brought forward. Check with your GST return before filing."]
    return xl.workbook(title, sheets)
