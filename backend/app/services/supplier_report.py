"""Bills & Payments report: for a date range, one supplier or all, what was billed, what was
paid and what is still remaining. Read from Tally (one request for the whole company) and
matched bill-to-payment exactly like Supplier Statements.

Two views of the same period:
* bills  - bills dated in the period, with how much of each is paid as of today;
* ledger - opening due, bills and payments dated in the period, closing due (like Tally).
"""

from __future__ import annotations

from functools import lru_cache
import io
import json
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from backend.app.services import credit_terms
from backend.app.services.statement_matching import match_bills_and_payments

STATUS_LABEL = {"SETTLED": "Paid", "PARTIALLY_PAID": "Partly paid", "UNPAID": "Not paid"}
SHOW_LABEL = {"all": "All bills", "paid": "Fully paid", "part": "Partly paid", "unpaid": "Not paid",
              "open": "Still to pay (not paid + partly paid)"}
STATUS_FILTER = {"all": None, "paid": "SETTLED", "part": "PARTIALLY_PAID", "unpaid": "UNPAID",
                 "open": ("PARTIALLY_PAID", "UNPAID")}


def iso(d: Any) -> str:
    """YYYY-MM-DD from Tally's YYYYMMDD, YYYY-MM-DD or DD-MM-YYYY; '' if unknown."""
    return _iso_text(str(d or "").strip())


@lru_cache(maxsize=8192)            # lists of thousands of bills share a few hundred dates
def _iso_text(s: str) -> str:
    for fmt in ("%Y%m%d", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(s[:10] if "-" in s or "/" in s else s[:8], fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def ddmmyyyy(d: str) -> str:
    return f"{d[8:10]}-{d[5:7]}-{d[:4]}" if len(d) == 10 else d


def _days(a: str, b: str) -> Optional[int]:
    try:
        return (date.fromisoformat(b) - date.fromisoformat(a)).days
    except ValueError:
        return None


def _r(x: float) -> float:
    return round(float(x) + 0.0, 2)


def _split(transactions: List[Dict[str, Any]]):
    bills, pays = [], []
    for t in transactions:
        if float(t.get("bill_amount") or 0) > 0:
            bills.append(t)
        elif float(t.get("paid_amount") or 0) > 0:
            pays.append(t)
    return bills, pays


def compute(
    company: str,
    per_vendor: Dict[str, List[Dict[str, Any]]],
    date_from: str,
    date_to: str,
    status: str = "all",
    today: Optional[str] = None,
    pending: Optional[List[Dict[str, Any]]] = None,
    terms: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """The whole report from each supplier's Tally transactions (see tally_service._party_transactions)."""
    today = today or date.today().isoformat()
    terms = terms or {"default": credit_terms.DEFAULT_DAYS, "suppliers": {}}
    wanted = STATUS_FILTER.get(status, None)
    in_period = lambda d: bool(d) and date_from <= d <= date_to  # noqa: E731

    suppliers, bills_out, advances_out = [], [], []
    for vendor in sorted(per_vendor, key=str.lower):
        txs = per_vendor[vendor] or []
        bills_raw, pays_raw = _split(txs)
        invoices, unlinked = match_bills_and_payments(bills_raw, pays_raw)

        # Ledger view straight from Tally's vouchers (bills minus payments, by voucher date).
        opening = sum(float(t.get("bill_amount") or 0) - float(t.get("paid_amount") or 0)
                      for t in txs if iso(t.get("date")) and iso(t.get("date")) < date_from)
        billed_p = sum(float(t.get("bill_amount") or 0) for t in txs if in_period(iso(t.get("date"))))
        paid_p = sum(float(t.get("paid_amount") or 0) for t in txs if in_period(iso(t.get("date"))) and not t.get("is_note"))
        notes_p = sum(float(t.get("paid_amount") or 0) for t in txs if in_period(iso(t.get("date"))) and t.get("is_note"))
        ledger = []
        running = opening
        for t in sorted(txs, key=lambda t: iso(t.get("date"))):
            d = iso(t.get("date"))
            if not in_period(d):
                continue
            b, p = float(t.get("bill_amount") or 0), float(t.get("paid_amount") or 0)
            running += b - p
            ledger.append({"date": d, "vch_type": t.get("type"), "vch_no": t.get("voucher_no"),
                           "ref": t.get("ref") or ", ".join(a["name"] for a in t.get("allocations") or []),
                           "bill": _r(b), "paid": _r(p), "balance": _r(running)})

        rows = []
        for inv in invoices:
            d = iso(inv.bill_date)
            if not in_period(d):
                continue
            if wanted and inv.status not in (wanted if isinstance(wanted, tuple) else (wanted,)):
                continue
            due, due_source = credit_terms.due_date(d, _tally_due(bills_raw, inv), terms, vendor)
            overdue = _days(due, today) if due and inv.balance_amount > 0.01 else None
            pays = [{"vch_no": p.voucher_no, "date": iso(p.date), "amount": _r(p.amount),
                     "ref": p.reference or "", "mode": "" if p.is_note else _mode(p.narration),
                     "type": p.voucher_type, "is_note": p.is_note} for p in inv.payments]
            note_amt = _r(sum(p["amount"] for p in pays if p["is_note"]))
            rows.append({
                "vendor": vendor, "date": d, "bill_ref": inv.bill_ref, "vch_type": inv.voucher_type,
                "vch_no": inv.voucher_no, "item": inv.item_description,
                "amount": _r(inv.bill_amount), "paid": _r(inv.paid_amount - note_amt), "notes": note_amt,
                "balance": _r(inv.balance_amount), "is_opening": bool(inv.is_opening),
                "status": inv.status, "status_label": STATUS_LABEL.get(inv.status, inv.status),
                "age_days": _days(d, today) if inv.balance_amount > 0.01 else None,
                "due_date": due, "due_source": due_source,
                "overdue_days": overdue if overdue is not None and overdue > 0 else None,
                "last_paid": max((p["date"] for p in pays), default=""),
                "payments": pays,
            })
        rows.sort(key=lambda r: (r["date"], int(r["vch_no"]) if str(r["vch_no"]).isdigit() else 0, r["bill_ref"]))
        advances = [{"vendor": vendor, "date": iso(p.date), "vch_no": p.voucher_no, "amount": _r(p.amount),
                     "ref": p.reference or "", "mode": _mode(p.narration)}
                    for p in unlinked if in_period(iso(p.date))]

        if not rows and not advances and abs(billed_p) < 0.005 and abs(paid_p) < 0.005 and (
                status != "all" or abs(opening) < 0.005):
            continue
        open_ages = [r["age_days"] for r in rows if r["age_days"] is not None]
        suppliers.append({
            "vendor": vendor,
            "bills_count": len(rows),
            "bills_amount": _r(sum(r["amount"] for r in rows)),
            "paid_on_bills": _r(sum(r["paid"] for r in rows)),
            "balance_on_bills": _r(sum(r["balance"] for r in rows)),
            "unpaid_count": sum(1 for r in rows if r["balance"] > 0.01),
            "oldest_unpaid_days": max(open_ages) if open_ages else None,
            "late_amount": _r(sum(r["balance"] for r in rows if r.get("overdue_days"))),
            "late_count": sum(1 for r in rows if r.get("overdue_days")),
            "advances": _r(sum(a["amount"] for a in advances)),
            "opening_due": _r(opening),
            "billed_in_period": _r(billed_p),
            "paid_in_period": _r(paid_p),
            "closing_due": _r(opening + billed_p - paid_p - notes_p),
            "notes_on_bills": _r(sum(r["notes"] for r in rows)),
            "ledger": ledger,
        })
        bills_out += rows
        advances_out += advances

    keys = ("bills_count", "bills_amount", "paid_on_bills", "balance_on_bills", "unpaid_count", "advances",
            "opening_due", "billed_in_period", "paid_in_period", "closing_due", "late_amount", "late_count", "notes_on_bills")
    counts = ("bills_count", "unpaid_count", "late_count")
    totals = {k: sum(s[k] for s in suppliers) if k in counts else _r(sum(s[k] for s in suppliers)) for k in keys}
    return {
        "company": company, "date_from": date_from, "date_to": date_to, "status": status, "as_of": today,
        "suppliers": suppliers, "bills": bills_out, "advances": advances_out, "totals": totals,
        "pending": pending or [],
    }


def _tally_due(bills_raw: List[Dict[str, Any]], inv) -> str:
    """The bill's due date as set in Tally (its New Ref credit period), '' if none."""
    try:
        bill = bills_raw[int(str(inv.bill_id).rsplit("-", 1)[1])]
    except (IndexError, ValueError):
        return ""
    allocs = bill.get("allocations") or []
    ref = str(inv.bill_ref or "").strip().lower()
    for a in allocs:
        if a.get("due_date") and str(a.get("name", "")).strip().lower() == ref:
            return a["due_date"]
    return next((a["due_date"] for a in allocs if a.get("due_date")), "")


def _mode(narration: Optional[str]) -> str:
    n = (narration or "").lower()
    for key, label in (("(upi)", "UPI"), ("neft", "NEFT/RTGS"), ("rtgs", "NEFT/RTGS"), ("cheque", "Cheque"),
                       ("(cash)", "Cash"), ("cash", "Cash")):
        if key in n:
            return label
    return ""


def pending_rows(entries, date_from: str, date_to: str, vendor: Optional[str]) -> List[Dict[str, Any]]:
    """Bills / payments saved in TallyFlow while Tally was offline (not in Tally yet)."""
    out = []
    for e in entries:
        try:
            p = json.loads(e.payload or "{}")
        except ValueError:
            continue
        d = iso(p.get("date") if e.kind == "bill" else p.get("payment_date"))
        v = str(p.get("vendor") or "")
        if not (d and date_from <= d <= date_to) or (vendor and v.strip().lower() != vendor.strip().lower()):
            continue
        out.append({"kind": "Bill" if e.kind == "bill" else "Payment", "vendor": v, "date": d,
                    "ref": str(p.get("ref") or ""), "amount": _r(p.get("amount") or 0),
                    "mode": str(p.get("payment_mode") or ""), "status": e.status})
    out.sort(key=lambda r: (r["date"], r["vendor"]))
    return out


# --------------------------------------------------------------------------- exports

def _title(rep: Dict[str, Any], vendor: Optional[str]) -> List[str]:
    return [
        "Bills & Payments Report",
        f"Company: {rep['company']}  ·  Supplier: {vendor or 'All suppliers'}  ·  "
        f"Period: {ddmmyyyy(rep['date_from'])} to {ddmmyyyy(rep['date_to'])}  ·  "
        f"Show: {SHOW_LABEL[rep['status']]}",
        f"Bills dated in this period, read from Tally Prime. 'Paid' counts payments made up to {ddmmyyyy(rep['as_of'])}.",
    ]


def to_xlsx(rep: Dict[str, Any], vendor: Optional[str] = None) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    money = "#,##0.00"
    wb = Workbook()

    def sheet(ws, header, rows, money_cols, widths):
        for i, line in enumerate(_title(rep, vendor)):
            ws.append([line])
            ws.cell(row=i + 1, column=1).font = Font(bold=(i == 0), size=12 if i == 0 else 10)
        ws.append([])
        ws.append(header)
        hr = ws.max_row
        for c in ws[hr]:
            c.font = Font(bold=True)
        for r in rows:
            ws.append(r)
            if r and r[0] == "Total":
                for c in ws[ws.max_row]:
                    c.font = Font(bold=True)
        for row in ws.iter_rows(min_row=hr + 1):
            for c in row:
                if c.column in money_cols and isinstance(c.value, (int, float)):
                    c.number_format = money
        for i, w in enumerate(widths):
            ws.column_dimensions[chr(65 + i)].width = w
        ws.freeze_panes = ws.cell(row=hr + 1, column=1)

    t = rep["totals"]
    ws = wb.active
    ws.title = "Summary"
    sheet(ws, ["Supplier", "Bills", "Bill amount", "Paid", "Still to pay", "Late (past due date)"],
          [[s["vendor"], s["bills_count"], s["bills_amount"], s["paid_on_bills"], s["balance_on_bills"], s["late_amount"]]
           for s in rep["suppliers"]]
          + [["Total", t["bills_count"], t["bills_amount"], t["paid_on_bills"], t["balance_on_bills"], t["late_amount"]]],
          {3, 4, 5, 6}, (34, 8, 16, 16, 16, 20))

    bill_rows = []
    for b in rep["bills"]:
        paid_on = "; ".join(f"{ddmmyyyy(p['date'])} {p.get('type') or 'Payment'} {p['vch_no']} Rs.{p['amount']:,.2f}"
                            + (f" {p['mode']}" if p['mode'] else "") + (f" Ref {p['ref']}" if p['ref'] else "")
                            for p in b["payments"])
        bill_rows.append([ddmmyyyy(b["date"]), b["vendor"], b["bill_ref"], f"{b['vch_type']} {b['vch_no']}",
                          b["item"], b["amount"], b["paid"], b["balance"], b["status_label"],
                          ddmmyyyy(b.get("due_date") or ""), b.get("overdue_days") or "", paid_on])
    bill_rows.append(["Total", "", "", "", "", t["bills_amount"], t["paid_on_bills"], t["balance_on_bills"]])
    sheet(wb.create_sheet("Bills"), ["Bill date", "Supplier", "Bill no", "Tally Vch", "Item", "Amount", "Paid",
                                     "Still to pay", "Status", "Due date", "Days late", "How it was paid (date, Tally Vch, amount, mode, UTR / Ref)"],
          bill_rows, {6, 7, 8}, (12, 28, 16, 14, 24, 14, 14, 14, 11, 12, 13, 70))

    if rep["advances"]:
        sheet(wb.create_sheet("Not against a bill"), ["Date", "Supplier", "Tally Vch", "Amount", "Mode", "Ref"],
              [[ddmmyyyy(a["date"]), a["vendor"], f"Payment {a['vch_no']}", a["amount"], a["mode"], a["ref"]]
               for a in rep["advances"]], {4}, (12, 28, 14, 14, 12, 24))
    if rep["pending"]:
        sheet(wb.create_sheet("Not in Tally yet"), ["Date", "Type", "Supplier", "Bill no", "Amount", "Mode", "Status"],
              [[ddmmyyyy(p["date"]), p["kind"], p["vendor"], p["ref"], p["amount"], p["mode"], p["status"]]
               for p in rep["pending"]], {5}, (12, 10, 28, 16, 14, 12, 12))
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def statement_xlsx(rep: Dict[str, Any], tds_map: Dict[tuple, Any], vendor: Optional[str] = None) -> bytes:
    """Supplier Statements download: everything about one supplier (or all): the summary, every bill with its
    status, due date, GST and TDS, every payment and return, payments not against a bill, the Tally ledger
    (bill, paid, running balance) and what is still waiting in Pending. `rep` is `compute()` over all dates."""
    from backend.app.services import excel_export as xl

    t = rep["totals"]
    company = rep["company"]
    sheets = []
    if not vendor:
        sheets.append(("Suppliers", ["Supplier", "Bills", "Bill amount", "Paid", "Debit notes (returns)", "Still to pay", "Late (past due date)",
                                     "Late bills", "Oldest unpaid (days)", "Paid, not against a bill"],
                       [[x["vendor"], x["bills_count"], x["bills_amount"], x["paid_on_bills"], x["notes_on_bills"], x["balance_on_bills"],
                         x["late_amount"], x["late_count"], x["oldest_unpaid_days"] if x["oldest_unpaid_days"] is not None else "",
                         x["advances"]] for x in rep["suppliers"]]
                       + [["Total", t["bills_count"], t["bills_amount"], t["paid_on_bills"], t["notes_on_bills"], t["balance_on_bills"],
                           t["late_amount"], t["late_count"], "", t["advances"]]],
                       [3, 4, 5, 6, 7, 10], [34, 8, 16, 16, 20, 16, 20, 11, 20, 22]))

    bill_rows, pay_rows = [], []
    for b in rep["bills"]:
        te = tds_map.get((company.strip().lower(), str(b["bill_ref"] or "").strip().lower(), str(b["vendor"]).strip().lower()))
        bill_rows.append([ddmmyyyy(b["date"]) if not b["is_opening"] else "Opening", b["vendor"], b["bill_ref"], f"{b['vch_type']} {b['vch_no']}", b["item"],
                          b["amount"], b["paid"], b["notes"], b["balance"], b["status_label"], ddmmyyyy(b.get("due_date") or ""),
                          b.get("overdue_days") or "", b["age_days"] if b["age_days"] is not None else "", ddmmyyyy(b.get("last_paid") or ""),
                          te.gst_amount if te else "", te.tds_amount if te else "", te.section_label if te else "", te.outcome if te else "",
                          "Yes" if b["is_opening"] else ""])
        for p in b["payments"]:
            pay_rows.append([ddmmyyyy(p["date"]), b["vendor"], b["bill_ref"], f"{p.get('type') or 'Payment'} {p['vch_no']}",
                             "Debit note (a return, not money)" if p["is_note"] else "Payment", p["amount"], p["mode"], p["ref"]])
    bill_rows.append(["Total", "", "", "", "", t["bills_amount"], t["paid_on_bills"], t["notes_on_bills"], t["balance_on_bills"]])
    sheets.append(("Bills", ["Bill date", "Supplier", "Bill no", "Tally Vch", "Item", "Bill amount", "Paid", "Debit notes (returns)", "Still to pay",
                             "Status", "Due date", "Days late", "Days unpaid", "Last paid on", "GST in the bill", "TDS deducted", "TDS section",
                             "TDS outcome", "Opening balance"],
                   bill_rows, [6, 7, 8, 9, 15, 16], [12, 28, 16, 16, 24, 14, 14, 18, 14, 11, 12, 10, 12, 13, 14, 14, 40, 16, 16]))
    sheets.append(("Payments", ["Date", "Supplier", "Against bill", "Tally Vch", "Kind", "Amount", "Mode", "UTR / Ref"],
                   pay_rows, [6], [12, 28, 16, 18, 30, 14, 14, 24]))
    if rep["advances"]:
        sheets.append(("Not against a bill", ["Date", "Supplier", "Tally Vch", "Amount", "Mode", "UTR / Ref"],
                       [[ddmmyyyy(a["date"]), a["vendor"], f"Payment {a['vch_no']}", a["amount"], a["mode"], a["ref"]] for a in rep["advances"]],
                       [4], [12, 28, 16, 14, 14, 24]))
    ledger_rows = []
    for x in rep["suppliers"]:
        for e in x["ledger"]:
            ledger_rows.append([ddmmyyyy(e["date"]), x["vendor"], f"{e['vch_type']} {e['vch_no']}", e["ref"], e["bill"], e["paid"], e["balance"]])
    sheets.append(("Ledger", ["Date", "Supplier", "Tally Vch", "Reference", "Bill (owed)", "Paid", "Balance owed"],
                   ledger_rows, [5, 6, 7], [12, 28, 18, 26, 14, 14, 16]))
    if rep["pending"]:
        sheets.append(("Not in Tally yet", ["Date", "Type", "Supplier", "Bill no", "Amount", "Mode", "Status"],
                       [[ddmmyyyy(p["date"]), p["kind"], p["vendor"], p["ref"], p["amount"], p["mode"], p["status"]] for p in rep["pending"]],
                       [5], [12, 10, 28, 16, 14, 12, 12]))
    title = [f"Supplier statement - {vendor or 'All suppliers'}",
             f"{company} - as of {ddmmyyyy(rep['as_of'])}, read from Tally Prime. Every bill and payment, with GST and TDS where TallyFlow recorded them."]
    return xl.workbook(title, sheets)


def to_pdf(rep: Dict[str, Any], vendor: Optional[str] = None) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    styles = getSampleStyleSheet()
    small = styles["BodyText"].clone("small", fontSize=7.5, leading=9)
    m = lambda x: f"{x:,.2f}"  # noqa: E731
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm, title="Bills & Payments Report")
    title = _title(rep, vendor)
    story = [Paragraph(f"<b>{title[0]}</b>", styles["Title"]), Paragraph(title[1], styles["BodyText"]),
             Paragraph(f"<font color='#666666'>{title[2]}</font>", small), Spacer(1, 4 * mm)]

    def table(data, widths, money_cols):
        tb = Table(data, colWidths=[w * mm for w in widths], repeatRows=1)
        style = [
            ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 8),
            ("FONT", (0, 1), (-1, -1), "Helvetica", 8),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8EEF7")),
            ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#B8C2D0")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("FONT", (0, -1), (-1, -1), "Helvetica-Bold", 8),
        ]
        style += [("ALIGN", (c, 0), (c, -1), "RIGHT") for c in money_cols]
        tb.setStyle(TableStyle(style))
        return tb

    t = rep["totals"]
    story.append(Paragraph("<b>By supplier</b>", styles["Heading4"]))
    data = [["Supplier", "Bills", "Bill amount", "Paid", "Still to pay", "Late (past due date)"]]
    for s in rep["suppliers"]:
        data.append([Paragraph(s["vendor"], small), s["bills_count"], m(s["bills_amount"]), m(s["paid_on_bills"]),
                     m(s["balance_on_bills"]), m(s["late_amount"]) if s["late_amount"] else "-"])
    data.append(["Total", t["bills_count"], m(t["bills_amount"]), m(t["paid_on_bills"]), m(t["balance_on_bills"]),
                 m(t["late_amount"]) if t["late_amount"] else "-"])
    story += [table(data, (95, 18, 38, 38, 38, 38), (1, 2, 3, 4, 5)), Spacer(1, 5 * mm)]

    story.append(Paragraph("<b>Bills</b>", styles["Heading4"]))
    data = [["Bill date", "Supplier", "Bill no", "Tally Vch", "Amount", "Paid", "Still to pay", "Status",
             "How it was paid"]]
    for b in rep["bills"]:
        paid_on = "<br/>".join(f"{ddmmyyyy(p['date'])} {p.get('type') or 'Payment'} {p['vch_no']} {m(p['amount'])}"
                               + (f" {p['mode']}" if p["mode"] else "") + (f" {p['ref']}" if p["ref"] else "")
                               for p in b["payments"]) or "-"
        status = b["status_label"] + (f"<br/>due {ddmmyyyy(b['due_date'])}" if b.get("due_date") and b["balance"] > 0.01 else "")             + (f" ({b['overdue_days']} days late)" if b.get("overdue_days") else "")
        data.append([ddmmyyyy(b["date"]), Paragraph(b["vendor"], small), Paragraph(b["bill_ref"], small),
                     f"{b['vch_type']} {b['vch_no']}", m(b["amount"]), m(b["paid"]), m(b["balance"]),
                     Paragraph(status, small), Paragraph(paid_on, small)])
    data.append(["Total", "", "", "", m(t["bills_amount"]), m(t["paid_on_bills"]), m(t["balance_on_bills"]), "", ""])
    story.append(table(data, (19, 46, 26, 22, 23, 23, 23, 25, 66), (4, 5, 6)))

    if rep["advances"]:
        story += [Spacer(1, 5 * mm), Paragraph("<b>Payments not against a bill (advance / on account)</b>", styles["Heading4"])]
        data = [["Date", "Supplier", "Tally Vch", "Amount", "Mode", "Ref"]]
        data += [[ddmmyyyy(a["date"]), Paragraph(a["vendor"], small), f"Payment {a['vch_no']}", m(a["amount"]),
                  a["mode"], a["ref"]] for a in rep["advances"]]
        data.append(["Total", "", "", m(t["advances"]), "", ""])
        story.append(table(data, (22, 80, 30, 30, 30, 60), (3,)))
    if rep["pending"]:
        story += [Spacer(1, 5 * mm), Paragraph("<b>Saved in TallyFlow, not in Tally yet</b>", styles["Heading4"])]
        data = [["Date", "Type", "Supplier", "Bill no", "Amount", "Mode", "Status"]]
        data += [[ddmmyyyy(p["date"]), p["kind"], Paragraph(p["vendor"], small), p["ref"], m(p["amount"]),
                  p["mode"], p["status"]] for p in rep["pending"]]
        data.append(["", "", "", "", "", "", ""])
        story.append(table(data, (22, 20, 80, 35, 30, 30, 30), (4,)))

    def footer(canvas, d):
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#666666"))
        canvas.drawString(12 * mm, 7 * mm, f"TallyFlow - {rep['company']} - generated {datetime.now():%d-%m-%Y %H:%M}")
        canvas.drawRightString(landscape(A4)[0] - 12 * mm, 7 * mm, f"Page {d.page}")

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()
