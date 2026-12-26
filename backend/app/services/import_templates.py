"""The Excel templates for importing bills and invoices (one row per line of a bill / invoice), payments and receipts (one row each).

The same column lists are used to read an uploaded file (services/excel_import.py), so the template and the
reader can never disagree. A template made for a company has that company's suppliers / customers, ledgers and
TDS sections as drop-downs (other names can still be typed).
"""

from __future__ import annotations

import io
from datetime import date
from typing import Any, Dict, List, Optional, Sequence, Tuple

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation

GROUPS = ["Fixed Assets", "Indirect Expenses", "Direct Expenses", "Purchase Accounts", "Duties & Taxes", "Current Assets"]
GST_TYPES = ["CGST + SGST", "IGST"]
TDS_MODES = ["Deduct", "Exempt", "Not applicable"]

# (key, heading, width, kind: req / opt / calc, note)
BILL_COLS: List[Tuple[str, str, int, str, str]] = [
    ("date", "Bill date", 13, "req", "Date on the supplier's bill, e.g. 02-12-2026. Same for every line of one bill."),
    ("party", "Supplier name", 30, "req", "As the supplier ledger in Tally. TallyFlow suggests the closest name when it is not found."),
    ("ref", "Bill / invoice no", 18, "req", "The supplier's bill number. Several lines of ONE bill: give them the same supplier and bill number."),
    ("item", "Item / service", 26, "opt", "What was bought on this line, e.g. Steel rods, Freight. Empty = Goods/Services."),
    ("group", "Goes to (Tally group)", 20, "opt", "Where this line is posted in Tally. Empty = Fixed Assets."),
    ("amount", "Amount before GST (Rs.)", 16, "req", "This line WITHOUT GST. More than 0."),
    ("cgst", "CGST (Rs.)", 12, "opt", "CGST amount as printed, same state. Fill SGST too (the same amount). Leave IGST empty."),
    ("sgst", "SGST (Rs.)", 12, "opt", "SGST amount, the same as CGST."),
    ("igst", "IGST (Rs.)", 12, "opt", "IGST amount, other state. Leave CGST and SGST empty."),
    ("credit_days", "Credit days", 10, "opt", "Days to pay (due date = bill date + days). Empty = the usual days."),
    ("tds", "TDS", 15, "opt", "Deduct, Exempt or Not applicable. Needed when TDS is on for the company. Fill it on the bill's first line."),
    ("tds_section", "TDS section code", 22, "opt", "From the 'TDS sections' sheet, e.g. 393(1) Sl. 2(ii)(a). Needed for Deduct and Exempt."),
    ("tds_rate", "TDS rate % (rates in force only)", 14, "opt", "Only for sections marked 'rate in force' on the TDS sections sheet."),
    ("tds_reason", "Why TDS does not apply", 30, "opt", "Needed when TDS is Not applicable, e.g. 'Goods purchase, below Rs. 50 lakh'."),
    ("line_total", "Line total (worked out)", 15, "calc", "Amount + GST, filled by the formula. Not imported; for checking against the bill."),
    # added later, so it sits last: files filled in the earlier template are still read
    ("gstin", "Supplier GST number", 22, "opt", "The supplier's 15-character GST number (GSTIN). Saved on the supplier in Tally if it has none. Fill it on the bill's first line."),
]
INVOICE_COLS: List[Tuple[str, str, int, str, str]] = [
    ("date", "Invoice date", 13, "req", "Date of the invoice, e.g. 02-12-2026. Same for every line of one invoice."),
    ("party", "Customer name", 30, "req", "As the customer ledger in Tally. A new name becomes a new customer (you tick to allow it)."),
    ("ref", "Invoice no", 20, "opt", "Empty = TallyFlow gives the next number and the row is one invoice. Several lines on ONE invoice: same invoice number."),
    ("ledger", "Sales ledger", 22, "req", "The income ledger in Tally, e.g. Sales. A new name is created under the Tally group in the last column (you tick to allow it)."),
    ("description", "Description", 28, "opt", "What was sold on this line. Printed on the invoice."),
    ("amount", "Amount before GST (Rs.)", 16, "req", "This line WITHOUT GST. More than 0."),
    ("cgst", "CGST (Rs.)", 12, "opt", "CGST amount as printed, same state. Fill SGST too (the same amount). Leave IGST empty."),
    ("sgst", "SGST (Rs.)", 12, "opt", "SGST amount, the same as CGST."),
    ("igst", "IGST (Rs.)", 12, "opt", "IGST amount, other state. Leave CGST and SGST empty."),
    ("credit_days", "Credit days", 10, "opt", "Days the customer has to pay. Empty = the usual days."),
    ("customer_group", "New customer group", 20, "opt", "Only for a customer not yet in Tally. Empty = Sundry Debtors."),
    ("gst_calc", "GST (worked out)", 13, "calc", "CGST + SGST or IGST, filled by the formula. Not imported."),
    ("line_total", "Line total (worked out)", 15, "calc", "Amount + GST, filled by the formula. Not imported."),
    # added later, so it sits last: files filled in the earlier template are still read
    ("ledger_group", "Tally group (new sales ledger)", 22, "opt", "Only for a sales ledger not yet in Tally: Sales Accounts, Direct Incomes or Indirect Incomes. Empty = Sales Accounts."),
    ("gstin", "Customer GST number", 22, "opt", "The customer's 15-character GST number (GSTIN). Saved on the customer in Tally if it has none."),
]
# The earlier template (GST rate % and GST type): files filled in it are still read
OLD_BILL_COLS = [
    ("date", "Bill date", 13, "req", "Date on the supplier's bill, e.g. 02-12-2026. Same for every line of one bill."),
    ("party", "Supplier name", 30, "req", "As the supplier ledger in Tally. TallyFlow suggests the closest name when it is not found."),
    ("ref", "Bill / invoice no", 18, "req", "The supplier's bill number. Several lines of ONE bill: give them the same supplier and bill number."),
    ("item", "Item / service", 26, "opt", "What was bought on this line, e.g. Steel rods, Freight. Empty = Goods/Services."),
    ("group", "Goes to (Tally group)", 20, "opt", "Where this line is posted in Tally. Empty = Fixed Assets."),
    ("amount", "Amount before GST (Rs.)", 16, "req", "This line WITHOUT GST. More than 0."),
    ("gst_rate", "GST rate %", 10, "opt", "0, 5, 12, 18 or 28 (any rate works). Empty or 0 = no GST on this line."),
    ("gst_amount", "GST amount as on bill (Rs.)", 14, "opt", "Only if the bill's GST differs from amount x rate by a few paise: type the GST printed on the bill."),
    ("gst_kind", "GST type", 14, "opt", "CGST + SGST (same state) or IGST (other state). Empty = CGST + SGST. Same for every line of one bill."),
    ("credit_days", "Credit days", 10, "opt", "Days to pay (due date = bill date + days). Empty = the usual days."),
    ("tds", "TDS", 15, "opt", "Deduct, Exempt or Not applicable. Needed when TDS is on for the company. Fill it on the bill's first line."),
    ("tds_section", "TDS section code", 22, "opt", "From the 'TDS sections' sheet, e.g. 393(1) Sl. 2(ii)(a). Needed for Deduct and Exempt."),
    ("tds_rate", "TDS rate % (rates in force only)", 14, "opt", "Only for sections marked 'rate in force' on the TDS sections sheet."),
    ("tds_reason", "Why TDS does not apply", 30, "opt", "Needed when TDS is Not applicable, e.g. 'Goods purchase, below Rs. 50 lakh'."),
    ("line_total", "Line total (worked out)", 15, "calc", "Amount + GST, filled by the formula. Not imported; for checking against the bill."),
    # added later, so it sits last: files filled in the earlier template are still read
    ("gstin", "Supplier GST number", 22, "opt", "The supplier's 15-character GST number (GSTIN). Saved on the supplier in Tally if it has none. Fill it on the bill's first line."),
]
OLD_INVOICE_COLS = [
    ("date", "Invoice date", 13, "req", "Date of the invoice, e.g. 02-12-2026. Same for every line of one invoice."),
    ("party", "Customer name", 30, "req", "As the customer ledger in Tally. A new name becomes a new customer (you tick to allow it)."),
    ("ref", "Invoice no", 20, "opt", "Empty = TallyFlow gives the next number and the row is one invoice. Several lines on ONE invoice: same invoice number."),
    ("ledger", "Sales ledger", 22, "req", "The income ledger in Tally, e.g. Sales. A new name is created under the Tally group in the last column (you tick to allow it)."),
    ("description", "Description", 28, "opt", "What was sold on this line. Printed on the invoice."),
    ("amount", "Amount before GST (Rs.)", 16, "req", "This line WITHOUT GST. More than 0."),
    ("gst_rate", "GST rate %", 10, "opt", "0, 5, 12, 18 or 28 (any rate works). Empty or 0 = no GST on this line."),
    ("gst_kind", "GST type", 14, "opt", "CGST + SGST (same state) or IGST (other state). Empty = CGST + SGST."),
    ("credit_days", "Credit days", 10, "opt", "Days the customer has to pay. Empty = the usual days."),
    ("customer_group", "New customer group", 20, "opt", "Only for a customer not yet in Tally. Empty = Sundry Debtors."),
    ("gst_calc", "GST (worked out)", 13, "calc", "Amount x rate, filled by the formula. Not imported."),
    ("line_total", "Line total (worked out)", 15, "calc", "Amount + GST, filled by the formula. Not imported."),
    # added later, so it sits last: files filled in the earlier template are still read
    ("ledger_group", "Tally group (new sales ledger)", 22, "opt", "Only for a sales ledger not yet in Tally: Sales Accounts, Direct Incomes or Indirect Incomes. Empty = Sales Accounts."),
    ("gstin", "Customer GST number", 22, "opt", "The customer's 15-character GST number (GSTIN). Saved on the customer in Tally if it has none."),
]
OLD_COLS = {"bill": OLD_BILL_COLS, "invoice": OLD_INVOICE_COLS}
INCOME_GROUPS = ["Sales Accounts", "Direct Incomes", "Indirect Incomes"]
MODES = ["Cash", "UPI", "Cheque", "NEFT"]
_MONEY_TAIL = [
    ("mode", "Paid by", 12, "req", "Cash, UPI, Cheque or NEFT (also for RTGS)."),
    ("bank_account", "Bank account", 26, "opt", "The bank ledger in Tally. Needed unless paid by Cash."),
    ("instrument_ref", "UTR / cheque no", 20, "opt", "UPI: the 12-character UTR. NEFT: the bank reference. Cheque: the cheque number. Not for Cash."),
    ("instrument_date", "Cheque date", 13, "opt", "Only for a cheque, e.g. 02-12-2026."),
]
PAYMENT_COLS: List[Tuple[str, str, int, str, str]] = [
    ("date", "Payment date", 13, "req", "The day the money was paid, e.g. 02-12-2026."),
    ("party", "Supplier name", 30, "req", "The supplier ledger in Tally."),
    ("ref", "Bill / invoice no", 18, "req", "The unpaid bill this pays. Advance payments are not allowed."),
    ("amount", "Amount paid (Rs.)", 16, "req", "Not more than what is left to pay on the bill."),
    *_MONEY_TAIL,
]
RECEIPT_COLS: List[Tuple[str, str, int, str, str]] = [
    ("date", "Receipt date", 13, "req", "The day the money came in, e.g. 02-12-2026."),
    ("party", "Customer name", 30, "req", "The customer ledger in Tally."),
    ("ref", "Invoice no", 20, "opt", "The invoice this money is for. Empty = advance / on account."),
    ("amount", "Amount received (Rs.)", 16, "req", "The money actually received."),
    *_MONEY_TAIL,
    ("tds_amount", "TDS deducted by customer (Rs.)", 16, "opt", "Only if the customer kept TDS back."),
    ("writeoff_amount", "Small amount written off (Rs.)", 16, "opt", "A last small difference you are not collecting."),
    ("roundoff_amount", "Extra paise rounded off (Rs.)", 16, "opt", "A few paise the customer paid above the invoice."),
]
ADDED_LATER = {"ledger_group", "gstin"}      # a file without these columns is still accepted
COLS = {"bill": BILL_COLS, "invoice": INVOICE_COLS, "payment": PAYMENT_COLS, "receipt": RECEIPT_COLS}
SHEET = {"bill": "Bills", "invoice": "Invoices", "payment": "Payments", "receipt": "Receipts"}
ROWS = 500

HEAD = PatternFill("solid", fgColor="1F4E79")
REQ = PatternFill("solid", fgColor="C00000")
CALC = PatternFill("solid", fgColor="7F7F7F")
EX = PatternFill("solid", fgColor="F2F2F2")
GREY = PatternFill("solid", fgColor="EDEDED")
WHITE = Font(bold=True, color="FFFFFF")
_thin = Side(style="thin", color="BFBFBF")
BOX = Border(left=_thin, right=_thin, top=_thin, bottom=_thin)


def section_code(schedule: str, serial: str) -> str:
    return serial if schedule == "EXEMPT" else f"{schedule} {serial}"


def headings(kind: str) -> List[str]:
    return [h for _k, h, _w, _t, _n in COLS[kind]]


def _col(kind: str, key: str) -> str:
    from openpyxl.utils import get_column_letter
    return get_column_letter([k for k, *_ in COLS[kind]].index(key) + 1)


def _header(ws, kind: str) -> None:
    for i, (_k, h, w, t, note) in enumerate(COLS[kind], start=1):
        c = ws.cell(row=1, column=i, value=h + (" *" if t == "req" else ""))
        c.font, c.border = WHITE, BOX
        c.fill = REQ if t == "req" else CALC if t == "calc" else HEAD
        c.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
        c.comment = Comment(note, "TallyFlow")
        ws.column_dimensions[c.column_letter].width = w
    ws.row_dimensions[1].height = 45
    ws.freeze_panes = "A2"


def _formulas(ws, kind: str, r: int) -> None:
    a = _col(kind, "amount")
    gst = "+".join(f"N({_col(kind, k)}{r})" for k in ("cgst", "sgst", "igst"))
    if kind == "invoice":
        c = ws[f"{_col(kind, 'gst_calc')}{r}"]
        c.value, c.fill, c.number_format = f'=IF({a}{r}="","",{gst})', GREY, "#,##0.00"
    c = ws[f"{_col(kind, 'line_total')}{r}"]
    c.value, c.fill, c.number_format = f'=IF({a}{r}="","",N({a}{r})+{gst})', GREY, "#,##0.00"


def _how(ws, kind: str) -> None:
    doc = "bill" if kind == "bill" else "invoice"
    lines = [
        (f"TallyFlow - {doc.title()} import template", Font(bold=True, size=14)),
        ("One file for one company. Choose the company in TallyFlow when you upload.", None), ("", None),
        ("How it works", Font(bold=True, size=12)),
        (f"1. Fill one row per LINE of a {doc} on the '{SHEET[kind]}' sheet. Columns with a red heading must be filled.", None),
        (f"   A {doc} with several lines (items / GST rates) = several rows with the same "
         + ("supplier and bill number." if kind == "bill" else "invoice number."), None),
        (f"2. Upload the file in TallyFlow ({'Add Bill' if kind == 'bill' else 'Add Invoice'} > Import from Excel). Nothing goes to Tally yet: "
         f"every {doc} is checked and shown as Ready, Check, New or Problem. Small mistakes can be fixed on the screen.", None),
        (f"3. Post. Each {doc} goes into Tally exactly like one typed on the screen (TDS / GST worked out, audit log, Excel and SQLite copy).", None),
        ("4. Download the result file. If something went wrong, 'Undo this import' deletes everything this file posted.", None),
        (f"   A {doc} already in Tally is never posted twice.", None), ("", None),
        ("Rules for each column", Font(bold=True, size=12)),
    ]
    for t, f in lines:
        ws.append([t])
        if f:
            ws.cell(row=ws.max_row, column=1).font = f
    for _k, h, _w, t, note in COLS[kind]:
        ws.append([h + (" (must fill)" if t == "req" else " (filled for you)" if t == "calc" else ""), note])
        ws.cell(row=ws.max_row, column=1).font = Font(bold=True, color="C00000" if t == "req" else "7F7F7F" if t == "calc" else "000000")
    ws.append([""])
    ws.append(["Good to know"])
    ws.cell(row=ws.max_row, column=1).font = Font(bold=True, size=12)
    tips = ["- Amounts: numbers only; Rs. signs and commas are accepted too (12,500.50).",
            "- Dates: type them as dates (02-12-2026). A date that could be read two ways is shown as Check.",
            "- Do not change the column headings or their order. Empty rows are ignored. At most 500 rows per file.",
            "- GST: type the amounts printed on the " + doc + ". Same state: CGST and SGST (equal). Other state: IGST only. No GST: leave all three empty.",
            "- See the 'Example' sheet."]
    if kind == "bill":
        tips.insert(1, "- TDS is worked out by TallyFlow from the section, the PAN and the year's total, as on Add Bill. You do not type the TDS amount.")
        tips.insert(2, "- Payments are not in this file: use the Payment template.")
    else:
        tips.insert(1, "- Invoice numbers you type must not already be in Tally. Empty = TallyFlow numbers them in order when posting.")
        tips.insert(2, "- Money received is not in this file: use the Receipt template.")
    for t in tips:
        ws.append([t])
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 110
    for row in ws.iter_rows():
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")


EXAMPLE_BILLS = [
    [date(2026, 12, 2), "Sharma Stationers", "SS/1045", "Printing & Stationery", "Indirect Expenses", 1000, 90, 90, None, 15,
     "Not applicable", None, None, "Goods purchase, below Rs. 50 lakh in the year"],
    [date(2026, 12, 3), "Ravi Steel Traders", "RST/889", "Steel rods", "Purchase Accounts", 60000, None, None, 10800, 30,
     "Not applicable", None, None, "Goods purchase"],
    [date(2026, 12, 3), "Ravi Steel Traders", "RST/889", "Cement", "Purchase Accounts", 20000, None, None, 5600, None, None, None, None, None],
    [date(2026, 12, 3), "Ravi Steel Traders", "RST/889", "Freight", "Direct Expenses", 2000, None, None, 100, None, None, None, None, None],
    [date(2026, 12, 5), "Ravi Builders", "RB-311", "Office repair work", "Indirect Expenses", 200000, 18000, 18000, None, None,
     "Deduct", "393(1) Sl. 6(i)(b)", None, None],
]
EXAMPLE_INVOICES = [
    [date(2026, 12, 2), "Asha Stores", None, "Sales", "Printer paper - 20 boxes", 10000, 900, 900, None, 15, None],
    [date(2026, 12, 3), "Meena Traders", "INV/2026-27/101", "Course Fees", "Tally course - December batch", 20000, 1800, 1800, None, 30, None],
    [date(2026, 12, 3), "Meena Traders", "INV/2026-27/101", "Sales", "Course books", 1500, None, None, None, 30, None],
    [date(2026, 12, 5), "Delhi Tech Pvt Ltd", None, "Sales", "Software licence", 50000, None, None, 9000, 45, "Sundry Debtors"],
]


def _build_money(kind: str, parties: Sequence[str], banks: Sequence[str], company: str) -> bytes:
    """The payment / receipt template: one row is one voucher."""
    wb = Workbook()
    how = wb.active
    how.title = "How to fill"
    other = "Pay Bill" if kind == "payment" else "Receive Payment"
    lines = [f"TallyFlow - {kind.title()} import template"] + ([f"Made for: {company}"] if company else []) + [
        f"Fill one row for each {kind} on the '{SHEET[kind]}' sheet. Columns with a red heading must be filled.",
        "Upload it in TallyFlow (Import from Excel). Every row is checked first; nothing goes to Tally until you press Post.",
        f"A {kind} already in Tally is not posted twice. The same rules as the {other} screen apply.",
        "Do not change the column headings or their order. At most 500 rows per file.", ""]
    for t in lines:
        how.append([t])
    how["A1"].font = Font(bold=True, size=14)
    for _k, h, _w, t, note in COLS[kind]:
        how.append([h + (" (must fill)" if t == "req" else ""), note])
        how.cell(row=how.max_row, column=1).font = Font(bold=True, color="C00000" if t == "req" else "000000")
    how.column_dimensions["A"].width = 36
    how.column_dimensions["B"].width = 100
    ws = wb.create_sheet(SHEET[kind])
    _header(ws, kind)
    last = ROWS + 1
    for r in range(2, last + 1):
        ws[f"A{r}"].number_format = "DD-MM-YYYY"
        ws[f"{_col(kind, 'instrument_date')}{r}"].number_format = "DD-MM-YYYY"
        ws[f"{_col(kind, 'amount')}{r}"].number_format = "#,##0.00"
        ws[f"{_col(kind, 'instrument_ref')}{r}"].number_format = "@"   # a 12-digit UTR stays as typed
    lists = wb.create_sheet("Lists")
    columns = {"A": MODES, "B": sorted(set(banks), key=str.lower), "C": sorted(set(parties), key=str.lower)}
    for col, values in columns.items():
        for i, v in enumerate(values, start=1):
            lists[f"{col}{i}"] = v
    lists.sheet_state = "hidden"
    for key, col, strict in (("mode", "A", True), ("bank_account", "B", False), ("party", "C", False)):
        if columns[col]:
            v = DataValidation(type="list", formula1=f"=Lists!${col}$1:${col}${len(columns[col])}", allow_blank=True, showErrorMessage=True,
                               errorTitle="Check", error="Choose from the list.", errorStyle="stop" if strict else "warning")
            ws.add_data_validation(v)
            v.add(f"{_col(kind, key)}2:{_col(kind, key)}{last}")
    wb.active = 1
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build(kind: str, sections: Sequence[Dict[str, Any]] = (), parties: Sequence[str] = (), ledgers: Sequence[str] = (),
          groups: Sequence[str] = (), company: str = "") -> bytes:
    """The template as .xlsx bytes. `sections`: TDS rows (schedule, serial, category, rate_type, rate, no_pan_rate, threshold_text,
    tally_ledger); `parties` / `ledgers` / `groups`: the company's names for the drop-downs (other names can still be typed)."""
    if kind in ("payment", "receipt"):
        return _build_money(kind, parties, ledgers, company)
    wb = Workbook()
    how = wb.active
    how.title = "How to fill"
    _how(how, kind)
    if company:
        how.insert_rows(2)
        how["A2"] = f"Made for: {company}"
        how["A2"].font = Font(bold=True, color="1F4E79")

    ws = wb.create_sheet(SHEET[kind])
    _header(ws, kind)
    last = ROWS + 1
    for r in range(2, last + 1):
        ws[f"A{r}"].number_format = "DD-MM-YYYY"
        ws[f"{_col(kind, 'amount')}{r}"].number_format = "#,##0.00"
        _formulas(ws, kind, r)

    codes: List[str] = []
    if kind == "bill":
        secs = wb.create_sheet("TDS sections")
        secs.append(["TDS section code", "For", "TDS", "Rate %", "Rate % if no PAN", "When TDS starts", "TDS Payable ledger in Tally"])
        for s in sections:
            exempt = s["schedule"] == "EXEMPT"
            code = section_code(s["schedule"], s["serial"])
            rate = "rate in force (type it)" if s.get("rate_type") == "IN_FORCE" else s.get("rate")
            secs.append([code, s.get("category"), "Exempt" if exempt else "Deduct", rate, "" if exempt else s.get("no_pan_rate"),
                         s.get("threshold_text"), s.get("tally_ledger")])
            codes.append(code)
        for i, w in enumerate([22, 52, 9, 18, 14, 80, 36], start=1):
            c = secs.cell(row=1, column=i)
            c.font, c.fill = WHITE, HEAD
            secs.column_dimensions[c.column_letter].width = w
        secs.freeze_panes = "A2"

    lists = wb.create_sheet("Lists")
    columns = {"A": list(GST_TYPES), "B": list(TDS_MODES),
               "C": list(dict.fromkeys(list(groups) + GROUPS)) if kind == "bill" else list(dict.fromkeys(INCOME_GROUPS + list(groups))),
               "D": sorted(set(parties), key=str.lower), "E": sorted(set(ledgers), key=str.lower)}
    for col, values in columns.items():
        for i, v in enumerate(values, start=1):
            lists[f"{col}{i}"] = v
    lists.sheet_state = "hidden"

    def dv(rng_col: str, formula: str, title: str, msg: str, strict: bool = True) -> None:
        v = DataValidation(type="list", formula1=formula, allow_blank=True, showErrorMessage=True, errorTitle=title, error=msg,
                           errorStyle="stop" if strict else "warning")
        ws.add_data_validation(v)
        v.add(f"{rng_col}2:{rng_col}{last}")

    if columns["D"]:
        dv(_col(kind, "party"), f"=Lists!$D$1:$D${len(columns['D'])}", "Name", "Not in Tally yet. Keep it only if it is right.", strict=False)
    if kind == "bill":
        dv(_col(kind, "group"), f"=Lists!$C$1:$C${len(columns['C'])}", "Tally group", "Not a usual group. Keep it only if it is right.", strict=False)
        dv(_col(kind, "tds"), "=Lists!$B$1:$B$3", "TDS", "Choose Deduct, Exempt or Not applicable.")
        if codes:
            dv(_col(kind, "tds_section"), f"='TDS sections'!$A$2:$A${len(codes) + 1}", "TDS section", "Choose a code from the TDS sections sheet.")
        if columns["E"]:
            dv(_col(kind, "item"), f"=Lists!$E$1:$E${len(columns['E'])}", "Item", "Not a ledger in Tally yet. Keep it only if it is right.", strict=False)
    else:
        dv(_col(kind, "ledger_group"), f"=Lists!$C$1:$C${len(columns['C'])}", "Tally group", "Not an income group. Keep it only if it is right.", strict=False)
    if kind != "bill" and columns["E"]:
        dv(_col(kind, "ledger"), f"=Lists!$E$1:$E${len(columns['E'])}", "Sales ledger", "Not in Tally yet. Keep it only if it is right.", strict=False)
    for key, kw in (("amount", dict(type="decimal", operator="greaterThan", formula1="0")),
                    *((k, dict(type="decimal", operator="greaterThanOrEqual", formula1="0")) for k in ("cgst", "sgst", "igst")),
                    ("credit_days", dict(type="whole", operator="between", formula1="0", formula2="365"))):
        v = DataValidation(allow_blank=True, showErrorMessage=True, errorTitle="Number", error="Type a number in the allowed range.", **kw)
        ws.add_data_validation(v)
        v.add(f"{_col(kind, key)}2:{_col(kind, key)}{last}")
    v = DataValidation(type="date", operator="between", formula1="DATE(2000,1,1)", formula2="DATE(2100,12,31)", allow_blank=True,
                       showErrorMessage=True, errorTitle="Date", error="Type a date, e.g. 02-12-2026.")
    ws.add_data_validation(v)
    v.add(f"A2:A{last}")

    ex = wb.create_sheet("Example")
    _header(ex, kind)
    rows = EXAMPLE_BILLS if kind == "bill" else EXAMPLE_INVOICES
    for i, r in enumerate(rows, start=2):
        for c, val in enumerate(r, start=1):
            ex.cell(row=i, column=c, value=val).fill = EX
        ex[f"A{i}"].number_format = "DD-MM-YYYY"
        _formulas(ex, kind, i)
    note = ("Example only, never imported. Rows 3-5 have the same supplier and bill number, so they are ONE bill with three lines "
            "(steel, cement, freight)." if kind == "bill" else
            "Example only, never imported. Rows 3 and 4 have the same invoice number, so they are ONE invoice with two lines.")
    ex.cell(row=len(rows) + 3, column=1, value=note).font = Font(italic=True, color="808080")
    wb.active = 1
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
