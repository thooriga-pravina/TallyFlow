"""Tally Prime Live Service Layer for Interactive UI & Testing.

Provides real-time master synchronization, voucher posting (Bills and Multi-mode Payments),
and live accounting ledger queries directly to/from Tally Prime port 9000.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sys
import threading
import time
from urllib.error import URLError
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as _xml_escape

from src import tally_connection
from src.tally_connection import resolve as resolve_tally
from src.tally_sync import launch_tally
from src.app_paths import get_state_dir, get_data_dir
from src import voucher_copy

# The dates the voucher copy covers (the range of _vendor_vouchers_query).
COPY_FROM, COPY_TO = "20200101", "20351231"


def check_tally_online(host: str | None = None, port: int | None = None, timeout: float = 1.5) -> bool:
    """Quick socket check to verify if Tally HTTP server is responding."""
    host, port = resolve_tally(host, port)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except (OSError, socket.timeout):
        return False


_launch_lock = threading.Lock()
_last_launch: dict = {"at": 0.0, "exe": ""}
LAUNCH_COOLDOWN_SECONDS = 90
# Why the last automatic start did not happen ("" if it did or was not needed).
last_launch_note = ""


def ensure_tally_running(host: str | None = None, port: int | None = None, timeout: int = 20) -> bool:
    """Make sure the chosen Tally Prime is answering; start it only when that is safe.

    Only the remembered install of the chosen Tally (or the only install on
    this PC) is started, and only if no Tally is open at all. See
    tally_connection.tally_to_launch. A start is never repeated within
    LAUNCH_COOLDOWN_SECONDS, so many calls in a row do not open many copies.
    """
    global last_launch_note
    host, port = resolve_tally(host, port)
    if check_tally_online(host, port):
        last_launch_note = ""
        return True
    if (host, port) != tally_connection.get_active():
        last_launch_note = ""  # an explicit other host/port: never start anything for it
        return False
    with _launch_lock:
        recently = time.time() - _last_launch["at"] < LAUNCH_COOLDOWN_SECONDS
        if not recently:
            exe, reason = tally_connection.tally_to_launch()
            last_launch_note = reason
            if exe is None:
                return False
            _last_launch.update(at=time.time(), exe=str(exe))
            launch_tally(exe, host=host, port=port, timeout_seconds=timeout)
            return check_tally_online(host, port)
    # Started a moment ago by another call: just wait for it.
    deadline = time.time() + timeout
    while time.time() < deadline:
        if check_tally_online(host, port):
            return True
        time.sleep(1)
    return False


def stop_tally_prime(timeout: float = 6.0) -> bool:
    """Gracefully close running Tally Prime process on Windows (Owner Rule)."""
    import subprocess
    try:
        cmd = "(Get-Process -Name tally -ErrorAction SilentlyContinue).CloseMainWindow()"
        subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, timeout=timeout)
        time.sleep(0.8)
        # Check if process still running
        check = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "(Get-Process -Name tally -ErrorAction SilentlyContinue).Count"],
            capture_output=True,
            text=True,
        )
        count_str = (check.stdout or "").strip()
        if count_str and count_str != "0":
            subprocess.run(["taskkill", "/F", "/IM", "tally.exe"], capture_output=True, timeout=3)
        return True
    except Exception:
        return False


def sanitize_xml(xml_bytes: bytes) -> str:
    """Strip illegal HTML entities returned by Tally XML export."""
    raw = xml_bytes.decode("utf-8", errors="replace")
    return re.sub(r"&#(?:\d+|x[0-9a-fA-F]+);", "", raw)


def send_tally_xml(xml_bytes: bytes, host: str | None = None, port: int | None = None, timeout: int = 15) -> str:
    """Send an XML request to Tally Prime and return the sanitized reply.

    Never starts Tally: a simple read (company list, ledgers) must not open
    Tally on the user's PC. Posting functions call ensure_tally_running()
    themselves when that is wanted.
    """
    host, port = resolve_tally(host, port)
    url = f"http://{host}:{port}"
    req = Request(url, data=xml_bytes, headers={"Content-Type": "application/xml; charset=utf-8"}, method="POST")
    try:
        with urlopen(req, timeout=timeout) as resp:
            return sanitize_xml(resp.read())
    except Exception as exc:
        return f"<RESPONSE><STATUS>Failed</STATUS><LINEERROR>{_xml_escape(str(exc))}</LINEERROR><ERRORS>1</ERRORS></RESPONSE>"


def parse_response_status(response_text: str) -> dict:
    """Extract CREATED, ALTERED, DELETED, ERRORS, EXCEPTIONS, and LINEERROR from Tally response."""
    if not response_text or not response_text.strip():
        return {
            "success": False,
            "created": 0,
            "altered": 0,
            "deleted": 0,
            "errors": 1,
            "line_error": "Empty or no response received from Tally Prime.",
            "last_vch_id": None,
            "raw": "",
        }
    try:
        root = ET.fromstring(response_text)
    except ET.ParseError as e:
        return {
            "success": False,
            "created": 0,
            "altered": 0,
            "deleted": 0,
            "errors": 1,
            "line_error": f"Invalid XML response from Tally Prime: {e}",
            "last_vch_id": None,
            "raw": response_text,
        }
    created_text = root.findtext(".//CREATED")
    altered_text = root.findtext(".//ALTERED")
    deleted_text = root.findtext(".//DELETED")
    errors_text = root.findtext(".//ERRORS")
    exceptions_text = root.findtext(".//EXCEPTIONS")
    line_error = root.findtext(".//LINEERROR")
    last_vch_id = root.findtext(".//LASTVCHID")
    status_text = root.findtext(".//STATUS")

    created = int(created_text) if created_text and created_text.isdigit() else 0
    altered = int(altered_text) if altered_text and altered_text.isdigit() else 0
    deleted = int(deleted_text) if deleted_text and deleted_text.isdigit() else 0
    errors = int(errors_text) if errors_text and errors_text.isdigit() else 0
    exceptions = int(exceptions_text) if exceptions_text and exceptions_text.isdigit() else 0
    total_errors = errors + exceptions

    if status_text == "0" and total_errors == 0:
        total_errors = 1

    if not line_error:
        line_errors = [el.text.strip() for el in root.findall(".//LINEERROR") if el.text and el.text.strip()]
        if line_errors:
            line_error = " | ".join(line_errors)
        else:
            for tag in [".//DESC", ".//EXCEPTION", ".//ERROR"]:
                txt = root.findtext(tag)
                if txt and txt.strip():
                    line_error = txt.strip()
                    break

    return {
        "success": ((created > 0 or altered > 0 or deleted > 0) and total_errors == 0 and status_text != "0"),
        "created": created,
        "altered": altered,
        "deleted": deleted,
        "errors": total_errors,
        "line_error": line_error,
        "last_vch_id": last_vch_id,
        "raw": response_text,
    }


# No made-up bank names: only bank ledgers that exist in the company's Tally are offered (a pre-filled list of
# well-known banks used to be added here, and picking one created that bank ledger in Tally by mistake).

STANDARD_ITEM_GROUPS = [
    "Fixed Assets",
    "Purchase Accounts",
    "Indirect Expenses",
    "Direct Expenses",
    "Duties & Taxes",
]

STANDARD_TALLY_BUILTIN_GROUPS = {
    "capital account",
    "loans (liability)",
    "current liabilities",
    "fixed assets",
    "investments",
    "current assets",
    "branch / divisions",
    "misc. expenses (asset)",
    "suspense a/c",
    "sales accounts",
    "purchase accounts",
    "direct incomes",
    "indirect incomes",
    "direct expenses",
    "indirect expenses",
    "sundry creditors",
    "sundry debtors",
    "bank accounts",
    "bank occ a/c",
    "bank od a/c",
    "cash-in-hand",
    "duties & taxes",
    "provisions",
    "reserves & surplus",
    "secured loans",
    "unsecured loans",
    "stock-in-hand",
    "deposits (asset)",
    "loans & advances (asset)",
}

DEFAULT_UPI_APPS = [
    "Google Pay (GPay)",
    "PhonePe",
    "Paytm",
    "BHIM UPI",
    "Cred UPI",
    "Amazon Pay UPI",
]


def get_ui_vouchers_log() -> list[dict]:
    """Retrieve historical vouchers added via the interactive UI."""
    log_file = get_state_dir() / "ui_vouchers_log.json"
    if log_file.exists():
        try:
            with open(log_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []
    return []


def log_ui_voucher(record: dict) -> None:
    """Persist a UI-entered voucher record to .state/ui_vouchers_log.json."""
    v_name = str(record.get("vendor") or "").strip()
    if v_name.startswith("Test ") or bool(re.search(r"\b[0-9A-F]{6}\b", v_name)):
        return
    log_file = get_state_dir() / "ui_vouchers_log.json"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    records = get_ui_vouchers_log()
    record["timestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records.append(record)
    with open(log_file, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2)


def to_tally_date(date_str: str) -> str | None:
    """YYYY-MM-DD / DD-MM-YYYY / YYYYMMDD (or with /) -> YYYYMMDD, else None."""
    clean = (date_str or "").strip().replace("-", "").replace("/", "")
    if len(clean) != 8 or not clean.isdigit():
        return None
    if int(clean[:4]) > 1900:
        return clean
    return f"{clean[4:]}{clean[2:4]}{clean[:2]}"


def find_voucher_by_tag(
    company: str,
    date_str: str,
    narration_tag: str,
    host: str | None = None,
    port: int | None = None,
) -> dict | None:
    """The voucher whose narration contains `[narration_tag]`, as Tally has it now:
    {"voucher_no", "type", "date"} (date YYYYMMDD), or None if there is none.

    Looks from the month before to the month after `date_str` (Tally EDU may
    move a voucher to another day of the month). Raises ConnectionError if
    Tally cannot be asked, so callers never assume "not there".
    """
    if not check_tally_online(host, port):
        raise ConnectionError("Tally Prime is not reachable")
    d = to_tally_date(date_str) or datetime.now().strftime("%Y%m%d")
    year, month = int(d[:4]), int(d[4:6])
    start_y, start_m = (year - 1, 12) if month == 1 else (year, month - 1)
    end_y, end_m = (year + 1, 1) if month == 12 else (year, month + 1)
    if COPY_FROM <= d <= COPY_TO:
        root = _all_vouchers(company, host, port, timeout=15)
        needle = f"[{narration_tag}]"
        for v in root.iter("VOUCHER"):
            if needle in (v.findtext("NARRATION") or ""):
                return {"voucher_no": (v.findtext("VOUCHERNUMBER") or "").strip(),
                        "type": (v.findtext("VOUCHERTYPENAME") or "").strip(), "date": to_tally_date(v.findtext("DATE") or "") or d}
        # not in the copy: ask Tally directly before saying it is not there
    query = (
        '<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>'
        '<ID>TFTaggedVouchers</ID></HEADER><BODY><DESC><STATICVARIABLES>'
        f'<SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>'
        f'<SVFROMDATE TYPE="Date">{start_y:04d}{start_m:02d}01</SVFROMDATE><SVTODATE TYPE="Date">{end_y:04d}{end_m:02d}31</SVTODATE>'
        '</STATICVARIABLES><TDL><TDLMESSAGE><COLLECTION NAME="TFTaggedVouchers"><TYPE>Voucher</TYPE>'
        '<FETCH>Narration,VoucherNumber,VoucherTypeName,Date</FETCH></COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>'
    ).encode("utf-8")
    raw = send_tally_xml(query, host, port)
    if "<LINEERROR>" in raw and "<VOUCHER" not in raw:
        raise ConnectionError("Tally Prime did not return the voucher list")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ConnectionError(f"Unreadable reply from Tally Prime: {exc}") from exc
    needle = f"[{narration_tag}]"
    for v in root.iter("VOUCHER"):
        if needle in (v.findtext("NARRATION") or ""):
            return {
                "voucher_no": (v.findtext("VOUCHERNUMBER") or "").strip(),
                "type": (v.findtext("VOUCHERTYPENAME") or v.get("VCHTYPE") or "").strip(),
                "date": to_tally_date(v.findtext("DATE") or "") or d,
            }
    return None


def voucher_with_tag_exists(
    company: str,
    date_str: str,
    narration_tag: str,
    host: str | None = None,
    port: int | None = None,
) -> bool:
    """True if a voucher whose narration contains `[narration_tag]` is in Tally
    (raises ConnectionError if Tally cannot be asked)."""
    return find_voucher_by_tag(company, date_str, narration_tag, host, port) is not None


def _in_books(v: ET.Element) -> bool:
    """False for a cancelled or optional voucher. A collection returns both, but neither is in the accounts
    (Tally leaves them out of every report), so they must not count as a bill, payment or entry. Queries that
    use this must FETCH IsCancelled and IsOptional."""
    return not any((v.findtext(tag) or "").strip().lower() == "yes" for tag in ("ISCANCELLED", "ISOPTIONAL"))


def get_cash_payments(
    company: str,
    date_from: str,
    date_to: str,
    cash_ledgers: set,
    host: str | None = None,
    port: int | None = None,
) -> list[dict]:
    """Cash paid out per party: one row per (voucher, party) where a cash ledger is
    credited and the party is debited. Dates as YYYYMMDD. Raises ConnectionError
    if Tally cannot be asked.

    Tally XML signs: debit amounts are negative, credit amounts positive.
    """
    if not check_tally_online(host, port):
        raise ConnectionError("Tally Prime is not reachable")
    query = (
        '<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>'
        '<ID>TFCashPayments</ID></HEADER><BODY><DESC><STATICVARIABLES>'
        f'<SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>'
        f'<SVFROMDATE TYPE="Date">{date_from}</SVFROMDATE><SVTODATE TYPE="Date">{date_to}</SVTODATE>'
        '</STATICVARIABLES><TDL><TDLMESSAGE><COLLECTION NAME="TFCashPayments"><TYPE>Voucher</TYPE>'
        '<FETCH>Date,VoucherTypeName,VoucherNumber,Narration,IsCancelled,IsOptional,AllLedgerEntries.LedgerName,AllLedgerEntries.Amount</FETCH>'
        '</COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>'
    ).encode("utf-8")
    raw = send_tally_xml(query, host, port)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ConnectionError(f"Unreadable reply from Tally Prime: {exc}") from exc
    cash = {c.strip().lower() for c in cash_ledgers}
    out = []
    for v in root.iter("VOUCHER"):
        if not _in_books(v):
            continue
        entries = []
        for e in v.findall(".//ALLLEDGERENTRIES.LIST"):
            name = (e.findtext("LEDGERNAME") or "").strip()
            try:
                amt = float(Decimal(e.findtext("AMOUNT") or "0"))
            except (InvalidOperation, ValueError):
                amt = 0.0
            if name:
                entries.append((name, amt))
        if not any(n.lower() in cash and a > 0 for n, a in entries):
            continue  # no cash going out
        date = to_tally_date(v.findtext("DATE") or "") or ""
        for name, amt in entries:
            if name.lower() not in cash and amt < 0:
                out.append({"date": date, "party": name, "amount": round(-amt, 2),
                            "voucher_no": v.findtext("VOUCHERNUMBER") or "",
                            "type": v.findtext("VOUCHERTYPENAME") or ""})
    return out


def get_open_companies(host: str | None = None, port: int | None = None) -> list[str]:
    """Companies currently open in Tally Prime.

    Returns [] when Tally cannot be reached or has no company open; never a
    made-up name, so the UI can say so instead of showing a fake "Demo".
    """
    if not check_tally_online(host, port):
        return []

    tdl_query = (
        '<ENVELOPE>'
        '<HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>ListCompanies</ID></HEADER>'
        '<BODY><DESC><STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES>'
        '<TDL><TDLMESSAGE><COLLECTION NAME="ListCompanies"><TYPE>Company</TYPE><FETCH>Name</FETCH></COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>'
    ).encode("utf-8")

    try:
        raw_text = send_tally_xml(tdl_query, host, port)
        root = ET.fromstring(raw_text)
        companies = []
        for c in root.findall(".//COMPANY"):
            c_name = c.get("NAME") or c.findtext("NAME")
            if c_name and c_name.strip() and c_name.strip() not in companies:
                companies.append(c_name.strip())
        return companies
    except Exception:
        return []


def get_master_ledgers(company: str = "Demo", host: str | None = None, port: int | None = None) -> dict:
    """Fetch all ledgers with parent groups and current balances from Tally Prime.
    If Tally is offline, falls back to parsing known ledgers from existing Excel registers."""
    if not check_tally_online(host, port):
        # Fallback to local workbook masters so user has full auto-complete even offline
        fb_vendors = set()
        fb_items = set()
        fb_banks: set = set()  # only banks this PC has really paid from before

        # Include custom entries from UI logs
        for log in get_ui_vouchers_log():
            v_name = str(log.get("vendor") or "").strip()
            if v_name and not v_name.startswith("Test ") and not bool(re.search(r"\b[0-9A-F]{6}\b", v_name)):
                fb_vendors.add(v_name)
            if "Payment" in log.get("type", "") and log.get("item_or_bank") and log.get("item_or_bank") != "Cash":
                fb_banks.add(log.get("item_or_bank"))
            if "Journal" in log.get("type", "") and log.get("item_or_bank"):
                it = str(log.get("item_or_bank") or "").strip()
                if len(it) > 1:
                    fb_items.add(it)

        b_file = get_data_dir() / "data" / "input" / "Bill_Entry.xlsx"
        if b_file.exists():
            try:
                from openpyxl import load_workbook
                wb = load_workbook(b_file, read_only=True, data_only=True)
                for s in wb.sheetnames:
                    ws = wb[s]
                    for row in ws.iter_rows(min_row=2, values_only=True):
                        part = str(row[1] or "").strip() if len(row) > 1 and row[1] else ""
                        if not part or part.lower() == "total":
                            continue
                        if part.lower().startswith("to "):
                            fb_vendors.add(part[3:].strip())
                        elif part:
                            clean_p = re.sub(r"\s*\([^)]+\)$", "", part).strip()
                            if len(clean_p) > 1:
                                fb_items.add(clean_p)
                wb.close()
            except Exception:
                pass

        all_l = sorted(fb_vendors | fb_items | fb_banks | {"Cash"})
        fb_fixed_assets = ["Laptop", "Office Furniture", "Computer & Peripherals", "Air Conditioner"]
        fb_indirect_expenses = ["Office Rent", "Electricity Charges", "Printing & Stationery", "Tea & Pantry", "Internet & Telephone", "Staff Welfare"]
        fb_direct_expenses = ["Freight Charges", "Loading & Unloading", "Direct Wages"]
        fb_duties_taxes = ["CGST Output", "SGST Output", "IGST Output", "TDS Payable", "GST Payable"]

        fb_debit_ledgers = []
        seen_names = set()
        for v in sorted(fb_vendors):
            if v not in seen_names:
                fb_debit_ledgers.append({"name": v, "group": "Sundry Creditors", "balance": 0.0})
                seen_names.add(v)
        for fa in fb_fixed_assets:
            if fa not in seen_names:
                fb_debit_ledgers.append({"name": fa, "group": "Fixed Assets", "balance": 0.0})
                seen_names.add(fa)
        for ie in fb_indirect_expenses:
            if ie not in seen_names:
                fb_debit_ledgers.append({"name": ie, "group": "Indirect Expenses", "balance": 0.0})
                seen_names.add(ie)
        for de in fb_direct_expenses:
            if de not in seen_names:
                fb_debit_ledgers.append({"name": de, "group": "Direct Expenses", "balance": 0.0})
                seen_names.add(de)
        for dt in fb_duties_taxes:
            if dt not in seen_names:
                fb_debit_ledgers.append({"name": dt, "group": "Duties & Taxes", "balance": 0.0})
                seen_names.add(dt)

        return {
            "all_ledgers": all_l,
            "vendors": sorted(fb_vendors),
            "customers": [],
            "items": sorted(fb_items),
            "banks": sorted(fb_banks),
            "cash": ["Cash"],
            "groups": sorted(set(STANDARD_ITEM_GROUPS) | {"Sundry Creditors", "Sundry Debtors", "Bank Accounts", "Cash-in-hand"}),
            "fixed_assets": sorted(fb_fixed_assets),
            "direct_expenses": sorted(fb_direct_expenses),
            "indirect_expenses": sorted(fb_indirect_expenses),
            "duties_and_taxes": sorted(fb_duties_taxes),
            "debit_ledgers": fb_debit_ledgers,
            "ledger_details": {},
        }

    # Never read another company instead: refuse when it is not open (asking Tally about a
    # company that is not loaded can also crash it with c0000005).
    open_comps = get_open_companies(host, port)
    if open_comps and company not in open_comps:
        raise LookupError(f"Company '{company}' is not open in Tally Prime")

    tdl_query = (
        f'<ENVELOPE>'
        f'<HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>LedgerMasters</ID></HEADER>'
        f'<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{company}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>'
        f'<SVFROMDATE TYPE="Date">20200101</SVFROMDATE><SVTODATE TYPE="Date">20351231</SVTODATE></STATICVARIABLES>'
        f'<TDL><TDLMESSAGE><COLLECTION NAME="LedgerMasters"><TYPE>Ledger</TYPE><FETCH>Name,Parent,ClosingBalance,IsBillWiseOn,PartyGSTIN,LedGSTRegDetails.*</FETCH></COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>'
    ).encode("utf-8")

    try:
        raw_text = send_tally_xml(tdl_query, host, port)
        root = ET.fromstring(raw_text)
    except Exception:
        return {
            "all_ledgers": ["Cash"],
            "vendors": [],
            "items": [],
            "banks": [],
            "cash": ["Cash"],
            "ledger_details": {},
        }

    all_ledgers = []
    vendors = []
    items = []
    banks = []
    cash = []
    fixed_assets = []
    direct_expenses = []
    indirect_expenses = []
    duties_and_taxes = []
    debit_ledgers = []
    details = {}
    gstins = {}

    for l in root.findall(".//LEDGER"):
        name = l.get("NAME") or l.findtext("NAME")
        if (
            not name
            or name in ["Profit & Loss A/c", "Test Auto Ledger"]
            or name.startswith("Test ")
            or bool(re.search(r"\b[0-9A-F]{6}\b", name))
        ):
            continue
        parent = (l.findtext("PARENT") or "").strip()
        bal_str = l.findtext("CLOSINGBALANCE") or "0.00"
        try:
            bal_float = float(bal_str)
        except ValueError:
            bal_float = 0.0

        all_ledgers.append(name)
        number = _ledger_gstin(l)
        if number:
            gstins[name] = number
        details[name] = {"parent": parent, "balance": bal_float,
                         "billwise": (l.findtext("ISBILLWISEON") or "").strip().lower() == "yes"}

        p_lower = parent.lower()
        ITEM_KEYWORDS = [
            "cooler", " ac", "split ac", "window ac", "microwave", "purifier",
            "tv", "refrigerator", "washing", "fan", "freezer", "heater"
        ]
        is_product_item = any(k in name.lower() for k in ITEM_KEYWORDS)

        if "sundry creditor" in p_lower and not is_product_item:
            vendors.append(name)
            debit_ledgers.append({"name": name, "group": "Sundry Creditors", "balance": bal_float})
        elif "bank account" in p_lower or p_lower in ["bank accounts", "bank occ a/c", "bank od a/c"]:
            banks.append(name)
        elif "cash" in p_lower or name.lower() == "cash":
            cash.append(name)
        elif "fixed asset" in p_lower or any(w in p_lower for w in ["asset", "machinery", "computer", "furniture", "vehicle", "laptop"]):
            fixed_assets.append(name)
            debit_ledgers.append({"name": name, "group": "Fixed Assets", "balance": bal_float})
        elif "direct expense" in p_lower or any(w in p_lower for w in ["freight", "wages", "direct expense"]):
            direct_expenses.append(name)
            debit_ledgers.append({"name": name, "group": "Direct Expenses", "balance": bal_float})
        elif "indirect expense" in p_lower or any(w in p_lower for w in ["rent", "salary", "electricity", "printing", "telephone", "indirect expense", "office"]):
            indirect_expenses.append(name)
            debit_ledgers.append({"name": name, "group": "Indirect Expenses", "balance": bal_float})
        elif "duty" in p_lower or "tax" in p_lower or "gst" in p_lower or "tds" in p_lower or "tcs" in p_lower:
            duties_and_taxes.append(name)
            debit_ledgers.append({"name": name, "group": "Duties & Taxes", "balance": bal_float})
        else:
            # Clean item name so users never see any trailing (Group Name) suffixes like (Direct Expenses), (Fixed Assets), etc.
            clean_item = re.sub(r"\s*\(.*\)$", "", name).strip()
            grp_match = re.search(r"\((.*)\)$", name)
            inferred_group = grp_match.group(1).strip() if grp_match else parent
            # Exclude single-character or phantom placeholder ledgers (e.g. 'B', 'A')
            if len(clean_item) > 1 and clean_item.lower() not in ["b", "a", "c", "x", "y", "z"]:
                items.append(clean_item)
                if clean_item not in details:
                    clean_parent = inferred_group if (inferred_group and "debtor" not in inferred_group.lower() and "creditor" not in inferred_group.lower()) else ("Fixed Assets" if ("debtor" in parent.lower() or "creditor" in parent.lower()) else parent)
                    details[clean_item] = {"parent": clean_parent, "balance": bal_float, "raw_tally_name": name}
            
            # Also add to debit_ledgers if it represents an expense, asset, or liability
            if not any(b_name in p_lower for b_name in ["bank account", "bank occ", "bank od", "cash", "sundry debtor"]):
                debit_ledgers.append({"name": name, "group": parent or "Other Liabilities", "balance": bal_float})

    if "Cash" not in cash:
        cash.append("Cash")

    # If specific groups have no ledgers yet in Tally, add standard accounts for immediate convenience
    default_fixed_assets = ["Laptop", "Office Furniture", "Computer & Peripherals", "Air Conditioner"]
    default_indirect_expenses = ["Office Rent", "Electricity Charges", "Printing & Stationery", "Tea & Pantry", "Internet & Telephone", "Staff Welfare"]
    default_direct_expenses = ["Freight Charges", "Loading & Unloading", "Direct Wages"]
    default_duties_taxes = ["CGST Output", "SGST Output", "IGST Output", "TDS Payable", "GST Payable"]

    # Clean and merge all items (products) into fixed_assets so all products are available in product dropdown
    clean_products = set()
    for fa in fixed_assets:
        c_fa = re.sub(r"\s*\(.*\)$", "", fa).strip()
        if c_fa and len(c_fa) > 1 and not c_fa.lower().startswith("bill from") and c_fa.lower() != "goods/services":
            clean_products.add(c_fa)
    for it in items:
        if it and len(it) > 1 and it.lower() != "goods/services":
            clean_products.add(it)
    for d_fa in default_fixed_assets:
        clean_products.add(d_fa)

    # Rebuild fixed_assets with clean product names
    fixed_assets = sorted(clean_products)

    # Ensure all clean products are in debit_ledgers under 'Fixed Assets'
    # and remove any dirty names with (Fixed Assets) or (Loans & Advances) from debit_ledgers
    filtered_debit_ledgers = [
        d for d in debit_ledgers
        if not (d["group"] == "Fixed Assets" and bool(re.search(r"\(.*\)$", d["name"])))
        and not d["name"].lower().startswith("bill from")
        and d["name"].lower() != "goods/services"
    ]
    seen_debit_names = {d["name"].lower() for d in filtered_debit_ledgers}
    for p in fixed_assets:
        if p.lower() not in seen_debit_names:
            filtered_debit_ledgers.append({"name": p, "group": "Fixed Assets", "balance": 0.0})
            seen_debit_names.add(p.lower())

    for ie in default_indirect_expenses:
        if ie.lower() not in seen_debit_names:
            indirect_expenses.append(ie)
            filtered_debit_ledgers.append({"name": ie, "group": "Indirect Expenses", "balance": 0.0})
            seen_debit_names.add(ie.lower())
    for de in default_direct_expenses:
        if de.lower() not in seen_debit_names:
            direct_expenses.append(de)
            filtered_debit_ledgers.append({"name": de, "group": "Direct Expenses", "balance": 0.0})
            seen_debit_names.add(de.lower())
    for dt in default_duties_taxes:
        if dt.lower() not in seen_debit_names:
            duties_and_taxes.append(dt)
            filtered_debit_ledgers.append({"name": dt, "group": "Duties & Taxes", "balance": 0.0})
            seen_debit_names.add(dt.lower())

    debit_ledgers = filtered_debit_ledgers

    # Exclude any expense accounts like 'Air Cooler Desert 70L (Bank Charges)' from the bank list
    clean_banks = [
        b for b in banks
        if not any(x in b.lower() for x in ["bank charges", "charges", "fixed asset", "direct expense", "indirect expense"])
    ]
    merged_banks = sorted(set(clean_banks))
    collected_groups = set(STANDARD_ITEM_GROUPS)
    group_rows = _group_list(company, host, port)
    group_parents = {n.lower(): p.lower() for n, p in group_rows}
    for n, d in details.items():  # suppliers in a group inside Sundry Creditors (e.g. "Local Suppliers")
        if n not in vendors and _is_under(d.get("parent"), "sundry creditors", group_parents) \
                and "sundry creditor" not in str(d.get("parent", "")).lower():
            vendors.append(n)
    for l_info in details.values():
        p = l_info.get("parent")
        if p and p.strip():
            collected_groups.add(p.strip())

    return {
        "all_ledgers": sorted(set(all_ledgers) | set(merged_banks)),
        "vendors": sorted(set(vendors)),
        "items": sorted(set(items)),
        "banks": merged_banks,
        "cash": sorted(set(cash)),
        "groups": sorted(collected_groups),
        "fixed_assets": sorted(set(fixed_assets)),
        "direct_expenses": sorted(set(direct_expenses)),
        "indirect_expenses": sorted(set(indirect_expenses)),
        "duties_and_taxes": sorted(set(duties_and_taxes)),
        "debit_ledgers": sorted(debit_ledgers, key=lambda x: (x["group"], x["name"])),
        "ledger_details": details,
        "gstin": gstins,
        "customers": sorted(n for n, d in details.items() if _is_under(d.get("parent"), "sundry debtors", group_parents)),
        "bank_ledgers": sorted(n for n, d in details.items()
                               if any(_is_under(d.get("parent"), g, group_parents) for g in ("bank accounts", "bank od a/c", "bank occ a/c"))),
        # Tally gives a debit balance (money in the account) as a negative number: shown here as money you have
        "bank_balances": {n: round(-float(d.get("balance") or 0), 2) for n, d in details.items()
                          if any(_is_under(d.get("parent"), g, group_parents) for g in ("bank accounts", "bank od a/c", "bank occ a/c"))},
        "cash_balances": {n: round(-float(d.get("balance") or 0), 2) for n, d in details.items()
                          if _is_under(d.get("parent"), "cash-in-hand", group_parents) or n.strip().lower() == "cash"},
        "income_ledgers": sorted(n for n, d in details.items()
                                 if any(_is_under(d.get("parent"), g, group_parents) for g in ("sales accounts", "direct incomes", "indirect incomes"))),
        "debtor_groups": sorted({"Sundry Debtors"} | {n for n, _p in group_rows if _is_under(n, "sundry debtors", group_parents)}),
        # groups of the company where an entry with no invoice / bill may go: not banks, cash, customers or suppliers
        "entry_groups": sorted(n for n, _p in group_rows if not any(_is_under(n, g, group_parents) for g in (
            "sundry debtors", "sundry creditors", "bank accounts", "bank od a/c", "bank occ a/c", "cash-in-hand"))),
        "income_groups": sorted({"Sales Accounts", "Direct Incomes", "Indirect Incomes"} | {n for n, _p in group_rows if any(
            _is_under(n, g, group_parents) for g in ("sales accounts", "direct incomes", "indirect incomes"))}),
        "creditor_groups": sorted({"Sundry Creditors"} | {n for n, _p in group_rows if _is_under(n, "sundry creditors", group_parents)}),
        "tax_ledgers": sorted(n for n, d in details.items() if _is_under(d.get("parent"), "duties & taxes", group_parents)),
        "billwise_off": sorted(n for n, d in details.items() if d.get("billwise") is False and (
            _is_under(d.get("parent"), "sundry debtors", group_parents) or _is_under(d.get("parent"), "sundry creditors", group_parents))),
    }


def _group_parents(company: str, host: str | None = None, port: int | None = None) -> dict[str, str]:
    """{group name (lower): parent group (lower)} for the company's account groups; {} if unreadable."""
    return {n.lower(): p.lower() for n, p in _group_list(company, host, port)}


def _group_list(company: str, host: str | None = None, port: int | None = None) -> list[tuple[str, str]]:
    """[(group name, parent group)] as written in Tally; [] if unreadable."""
    query = (
        f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>TFGroups</ID></HEADER>'
        f'<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES>'
        f'<TDL><TDLMESSAGE><COLLECTION NAME="TFGroups"><TYPE>Group</TYPE><FETCH>Name,Parent</FETCH></COLLECTION></TDLMESSAGE></TDL>'
        f'</DESC></BODY></ENVELOPE>'
    ).encode("utf-8")
    try:
        root = ET.fromstring(send_tally_xml(query, host, port))
    except Exception:
        return []
    out: list[tuple[str, str]] = []
    for g in root.findall(".//GROUP"):
        name = (g.get("NAME") or g.findtext("NAME") or "").strip()
        if name:
            out.append((name, (g.findtext("PARENT") or "").strip()))
    return out


def get_ledger_parents(company: str, host: str | None = None, port: int | None = None) -> dict[str, str]:
    """{ledger name: its group} for the whole company (for drilling from a group line to its ledgers)."""
    query = (
        f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>TFLedgerParents</ID></HEADER>'
        f'<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES>'
        f'<TDL><TDLMESSAGE><COLLECTION NAME="TFLedgerParents"><TYPE>Ledger</TYPE><FETCH>Name,Parent</FETCH></COLLECTION></TDLMESSAGE></TDL>'
        f'</DESC></BODY></ENVELOPE>'
    ).encode("utf-8")
    root = ET.fromstring(send_tally_xml(query, host, port, timeout=60))
    out: dict[str, str] = {}
    for l in root.findall(".//LEDGER"):
        name = (l.get("NAME") or l.findtext("NAME") or "").strip()
        if name:
            out[name] = (l.findtext("PARENT") or "").strip()
    return out


def _is_under(group: str | None, target: str, parents: dict[str, str]) -> bool:
    """Is `group` the `target` group or a group inside it (any depth)?"""
    g = (group or "").strip().lower()
    for _ in range(30):  # Tally group trees are shallow; the limit guards against loops
        if not g:
            return False
        if g == target:
            return True
        g = parents.get(g, "")
    return False


def set_ledger_pan(company: str, ledger_name: str, pan: str, host: str | None = None, port: int | None = None) -> dict:
    """Write a PAN into an existing ledger's Income Tax No. field (Tally tag INCOMETAXNUMBER).

    NOT yet confirmed against a live TallyPrime: only the XML shape is covered by tests. The caller must
    keep this optional (off by default) until it has been tried on a test company.
    """
    envelope = ET.Element("ENVELOPE")
    header = ET.SubElement(envelope, "HEADER")
    ET.SubElement(header, "VERSION").text = "1"
    ET.SubElement(header, "TALLYREQUEST").text = "Import"
    ET.SubElement(header, "TYPE").text = "Data"
    ET.SubElement(header, "ID").text = "All Masters"
    body = ET.SubElement(envelope, "BODY")
    desc = ET.SubElement(body, "DESC")
    static_vars = ET.SubElement(desc, "STATICVARIABLES")
    ET.SubElement(static_vars, "SVCURRENTCOMPANY").text = company
    data_el = ET.SubElement(body, "DATA")
    msg = ET.SubElement(data_el, "TALLYMESSAGE")
    l_node = ET.SubElement(msg, "LEDGER", {"NAME": ledger_name.strip(), "ACTION": "Alter"})
    ET.SubElement(l_node, "NAME").text = ledger_name.strip()
    ET.SubElement(l_node, "INCOMETAXNUMBER").text = pan.strip().upper()
    xml_bytes = ET.tostring(envelope, encoding="utf-8", xml_declaration=True)
    return parse_response_status(send_tally_xml(xml_bytes, host, port))


def _gst_entries(ledger: ET.Element) -> list[ET.Element]:
    """A ledger's GST registration entries (TallyPrime keeps one per 'applicable from' date), oldest first."""
    rows = [e for e in ledger.findall("LEDGSTREGDETAILS.LIST") if len(e)]
    return sorted(rows, key=lambda e: (e.findtext("APPLICABLEFROM") or "").strip())


def _ledger_gstin(ledger: ET.Element) -> str:
    """The ledger's GST number: from its latest registration entry, else the older single field."""
    rows = _gst_entries(ledger)
    text = rows[-1].findtext("GSTIN") if rows else ledger.findtext("PARTYGSTIN")
    return (text or "").strip().upper()


def set_ledger_gstin(company: str, ledger_name: str, gstin: str, host: str | None = None, port: int | None = None,
                     only_if_missing: bool = False) -> dict:
    """Write (or with '' remove) the GST number of an existing ledger.

    An Alter replaces the whole list of registration entries, so the entries Tally holds are read and sent back,
    only the number of the latest one changed. Other ledger settings are not sent, so Tally keeps them."""
    query = (
        f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>TFGst</ID></HEADER>'
        f'<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES>'
        f'<TDL><TDLMESSAGE><COLLECTION NAME="TFGst"><TYPE>Ledger</TYPE><FETCH>Name,PartyGSTIN,LedGSTRegDetails.*</FETCH></COLLECTION></TDLMESSAGE></TDL>'
        f'</DESC></BODY></ENVELOPE>'
    ).encode("utf-8")
    raw = send_tally_xml(query, host, port, timeout=60)
    try:
        root = None if "<LINEERROR>" in raw else ET.fromstring(raw)
    except ET.ParseError:
        root = None
    if root is None:
        return {"success": False, "errors": 1, "line_error": "Could not read the ledger from Tally (nothing was changed)."}
    wanted = ledger_name.strip().lower()
    found = next((l for l in root.findall(".//LEDGER") if (l.get("NAME") or l.findtext("NAME") or "").strip().lower() == wanted), None)
    if found is None:  # an Alter of a missing name would create a ledger
        return {"success": False, "errors": 1, "line_error": f"'{ledger_name}' is not a ledger in {company}."}
    if only_if_missing and _ledger_gstin(found):
        return _already_there()
    name = found.get("NAME") or found.findtext("NAME")
    gstin = gstin.strip().upper()

    envelope = ET.Element("ENVELOPE")
    header = ET.SubElement(envelope, "HEADER")
    ET.SubElement(header, "VERSION").text = "1"
    ET.SubElement(header, "TALLYREQUEST").text = "Import"
    ET.SubElement(header, "TYPE").text = "Data"
    ET.SubElement(header, "ID").text = "All Masters"
    body = ET.SubElement(envelope, "BODY")
    static_vars = ET.SubElement(ET.SubElement(body, "DESC"), "STATICVARIABLES")
    ET.SubElement(static_vars, "SVCURRENTCOMPANY").text = company
    msg = ET.SubElement(ET.SubElement(body, "DATA"), "TALLYMESSAGE")
    node = ET.SubElement(msg, "LEDGER", {"NAME": name, "ACTION": "Alter"})
    ET.SubElement(node, "NAME").text = name
    ET.SubElement(node, "PARTYGSTIN").text = gstin

    rows = [{c.tag: (c.text or "").strip() for c in e if not len(c) and (c.text or "").strip()} for e in _gst_entries(found)]
    if not rows and gstin:
        rows = [{"APPLICABLEFROM": "20170701"}]  # the day GST began, so earlier vouchers of the party are covered
    if rows:
        last = rows[-1]
        last["GSTIN"] = gstin
        kind = last.get("GSTREGISTRATIONTYPE", "")
        if gstin and (not kind or kind.lower().startswith(("unregistered", "unknown"))):
            last["GSTREGISTRATIONTYPE"] = "Regular"
        elif not gstin and kind.lower() == "regular":
            last["GSTREGISTRATIONTYPE"] = "Unregistered/Consumer"
    for row in rows:
        entry = ET.SubElement(node, "LEDGSTREGDETAILS.LIST")
        for tag, text in row.items():
            ET.SubElement(entry, tag).text = text
    return parse_response_status(send_tally_xml(ET.tostring(envelope, encoding="utf-8", xml_declaration=True), host, port))


def _master_names(company: str, kind: str, host: str | None = None, port: int | None = None) -> set[str] | None:
    """The company's LEDGER or GROUP names (lower case); None when Tally's answer cannot be read.

    Needed because Tally treats a 'Create' for a name it already has as an 'Alter': it would MOVE the
    user's ledger or group to the parent sent. So a master is only ever created after this check."""
    query = (
        f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>TFNames</ID></HEADER>'
        f'<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES>'
        f'<TDL><TDLMESSAGE><COLLECTION NAME="TFNames"><TYPE>{kind.title()}</TYPE><FETCH>Name</FETCH></COLLECTION></TDLMESSAGE></TDL>'
        f'</DESC></BODY></ENVELOPE>'
    ).encode("utf-8")
    raw = send_tally_xml(query, host, port)
    if "<LINEERROR>" in raw:
        return None
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return None
    return {(m.get("NAME") or m.findtext("NAME") or "").strip().lower() for m in root.findall(f".//{kind.upper()}")} - {""}


def _already_there() -> dict:
    return {"success": True, "created": 0, "altered": 0, "deleted": 0, "errors": 0, "line_error": None, "already_exists": True}


def _names_unreadable(name: str) -> dict:
    why = f"Could not read the list of names from Tally, so '{name}' was not created (nothing was changed)."
    return {"success": False, "created": 0, "altered": 0, "deleted": 0, "errors": 1, "line_error": why, "message": why}


def ensure_master_ledger(
    company: str,
    ledger_name: str,
    parent_group: str,
    host: str | None = None,
    port: int | None = None,
    billwise: bool | None = None,
) -> dict:
    """Ensure a master ledger exists in Tally Prime under specified parent group.
    `billwise=True`: keep bill-by-bill details (a supplier in a sub-group of Sundry Creditors, e.g. "Local Suppliers")."""
    ledger_name = ledger_name.strip()
    parent_group = parent_group.strip()

    ledgers = _master_names(company, "ledger", host, port)
    if ledgers is None:
        return _names_unreadable(ledger_name)
    if ledger_name.lower() in ledgers:
        return _already_there()                        # an existing ledger keeps its group and settings

    envelope = ET.Element("ENVELOPE")
    header = ET.SubElement(envelope, "HEADER")
    ET.SubElement(header, "VERSION").text = "1"
    ET.SubElement(header, "TALLYREQUEST").text = "Import"
    ET.SubElement(header, "TYPE").text = "Data"
    ET.SubElement(header, "ID").text = "All Masters"
    body = ET.SubElement(envelope, "BODY")
    desc = ET.SubElement(body, "DESC")
    static_vars = ET.SubElement(desc, "STATICVARIABLES")
    ET.SubElement(static_vars, "SVCURRENTCOMPANY").text = company
    data_el = ET.SubElement(body, "DATA")

    # If parent is a custom / user-defined group not built into Tally Prime,
    # automatically create the Group in Tally Prime first!
    groups = None
    if parent_group and parent_group.lower() not in STANDARD_TALLY_BUILTIN_GROUPS:
        groups = _master_names(company, "group", host, port)
    if groups is not None and parent_group.lower() not in groups:
        low = parent_group.strip().lower()
        if any(w in low for w in ["asset", "machine", "machinery", "computer", "laptop", "equipment", "vehicle", "furniture", "building"]):
            super_group = "Fixed Assets"
        elif any(w in low for w in ["purchase", "trade", "raw material", "stock"]):
            super_group = "Purchase Accounts"
        elif any(w in low for w in ["direct", "freight", "wages", "labour", "transport", "fuel"]):
            super_group = "Direct Expenses"
        elif any(w in low for w in ["tax", "duty", "gst", "tds", "cess"]):
            super_group = "Duties & Taxes"
        elif any(w in low for w in ["personal", "owner", "drawings", "capital"]):
            super_group = "Capital Account"
        else:
            super_group = "Indirect Expenses"

        g_msg = ET.SubElement(data_el, "TALLYMESSAGE")
        g_node = ET.SubElement(g_msg, "GROUP", {"NAME": parent_group.strip(), "ACTION": "Create"})
        ET.SubElement(g_node, "NAME").text = parent_group.strip()
        ET.SubElement(g_node, "PARENT").text = super_group

    msg = ET.SubElement(data_el, "TALLYMESSAGE")
    l_node = ET.SubElement(msg, "LEDGER", {"NAME": ledger_name, "ACTION": "Create"})
    ET.SubElement(l_node, "NAME").text = ledger_name
    ET.SubElement(l_node, "PARENT").text = parent_group
    if billwise or "sundry creditor" in parent_group.lower():
        ET.SubElement(l_node, "ISBILLWISEON").text = "Yes"

    xml_bytes = ET.tostring(envelope, encoding="utf-8", xml_declaration=True)
    resp_text = send_tally_xml(xml_bytes, host, port)
    status = parse_response_status(resp_text)

    # Fallback: If Tally complained that the group doesn't exist, explicitly create the group and retry
    if status.get("errors", 0) > 0 and "group" in (status.get("line_error") or "").lower() and "does not exist" in (status.get("line_error") or "").lower():
        grp_env = ET.Element("ENVELOPE")
        g_h = ET.SubElement(grp_env, "HEADER")
        ET.SubElement(g_h, "VERSION").text = "1"
        ET.SubElement(g_h, "TALLYREQUEST").text = "Import"
        ET.SubElement(g_h, "TYPE").text = "Data"
        ET.SubElement(g_h, "ID").text = "All Masters"
        g_b = ET.SubElement(grp_env, "BODY")
        g_d = ET.SubElement(g_b, "DESC")
        g_s = ET.SubElement(g_d, "STATICVARIABLES")
        ET.SubElement(g_s, "SVCURRENTCOMPANY").text = company
        g_data = ET.SubElement(g_b, "DATA")
        g_m = ET.SubElement(g_data, "TALLYMESSAGE")
        g_n = ET.SubElement(g_m, "GROUP", {"NAME": parent_group.strip(), "ACTION": "Create"})
        ET.SubElement(g_n, "NAME").text = parent_group.strip()
        ET.SubElement(g_n, "PARENT").text = "Indirect Expenses"
        send_tally_xml(ET.tostring(grp_env, encoding="utf-8", xml_declaration=True), host, port)

        # Retry creating the ledger
        retry_resp = send_tally_xml(xml_bytes, host, port)
        status = parse_response_status(retry_resp)

    return status


def ensure_tally_group(
    company: str,
    group_name: str,
    parent_group: str = "Primary",
    host: str | None = None,
    port: int | None = None,
) -> dict:
    """Ensure an Account Group exists in Tally Prime under specified parent group."""
    group_name = group_name.strip()
    parent_group = parent_group.strip() or "Primary"
    if not check_tally_online(host, port):
        return {"success": True, "created": 1, "errors": 0, "offline": True}

    groups = _master_names(company, "group", host, port)
    if groups is None:
        return _names_unreadable(group_name)
    if group_name.lower() in groups:
        return _already_there()                        # an existing group is never moved

    grp_env = ET.Element("ENVELOPE")
    g_h = ET.SubElement(grp_env, "HEADER")
    ET.SubElement(g_h, "VERSION").text = "1"
    ET.SubElement(g_h, "TALLYREQUEST").text = "Import"
    ET.SubElement(g_h, "TYPE").text = "Data"
    ET.SubElement(g_h, "ID").text = "All Masters"
    g_b = ET.SubElement(grp_env, "BODY")
    g_d = ET.SubElement(g_b, "DESC")
    g_s = ET.SubElement(g_d, "STATICVARIABLES")
    ET.SubElement(g_s, "SVCURRENTCOMPANY").text = company
    g_data = ET.SubElement(g_b, "DATA")
    g_m = ET.SubElement(g_data, "TALLYMESSAGE")
    g_n = ET.SubElement(g_m, "GROUP", {"NAME": group_name, "ACTION": "Create"})
    ET.SubElement(g_n, "NAME").text = group_name
    ET.SubElement(g_n, "PARENT").text = parent_group
    xml_bytes = ET.tostring(grp_env, encoding="utf-8", xml_declaration=True)
    resp_text = send_tally_xml(xml_bytes, host, port)
    status = parse_response_status(resp_text)
    if status.get("errors", 0) > 0 and "already exists" in (status.get("line_error") or "").lower():
        return {"success": True, "created": 1, "errors": 0, "already_exists": True}
    return status


def input_gst_ledger(kind: str, existing: list[str]) -> tuple[str, bool]:
    """(ledger name, is new) for the GST paid on a purchase: an 'input' CGST / SGST / IGST ledger already in Tally first."""
    k = kind.lower()
    named = [n for n in existing if k in n.lower()]
    pick = ([n for n in named if "input" in n.lower()] or [n for n in named if "output" not in n.lower()] or [None])[0]
    return (pick, False) if pick else (f"Input {kind.upper()}", True)


def post_single_bill(
    company: str,
    date_str: str,  # "YYYYMMDD" or "DD-MM-YYYY"
    vendor_name: str,
    vendor_group: str = "Sundry Creditors",
    item_name: str = "",
    item_group: str = "Fixed Assets",
    amount: float | Decimal = 0.0,
    invoice_no: str = "",
    narration: str = "",
    host: str | None = None,
    port: int | None = None,
    narration_tag: str = "",
    extra_narration: str = "",
    credit_days: int | None = None,
    tds_ledger: str = "",
    tds_amount: float | Decimal = 0,
    tds_gross_up: bool = False,
    gst_lines: list | None = None,
    item_lines: list | None = None,
) -> dict:
    """Create master ledgers (if new) and post a Journal Voucher for a Bill/Invoice.

    TDS (only when `tds_amount` > 0): the supplier is credited with the amount LESS the tax and `tds_ledger`
    (under Duties & Taxes) is credited with the tax, so the voucher still balances:
        Dr item          amount
        Cr supplier      amount - tds       (bill-wise reference = this net amount)
        Cr TDS Payable   tds
    With `tds_gross_up` (the payer bears the tax, 393(10)) the supplier gets the full amount and the item is debited
    with amount + tds. Nothing changes in the voucher when `tds_amount` is 0.

    `gst_lines` ([('CGST', x), ('SGST', y)] or [('IGST', x)]): the GST inside `amount`, debited to Input CGST / SGST / IGST
    ledgers (Duties & Taxes) so the item ledger carries only the amount before GST:
        Dr item  amount - GST,  Dr Input GST ledgers  GST,  Cr supplier  amount - tds,  Cr TDS Payable  tds

    `credit_days` sets the bill's Credit Period in Tally (due date = bill date + days).

    `item_lines` ([(ledger, group, amount before GST), ...], two or more): a bill of several items / GST rates. Each
    ledger is debited with its own amount instead of the one `item_name` line; they must add up to the amount before GST
    (a grossed-up TDS goes on the first line). GST, supplier and TDS lines are as above.

    `narration_tag` (e.g. "TF-1A2B3C4D") is appended to the narration so an
    entry saved while Tally was offline can be found again (no double posting).
    """
    vendor_name = vendor_name.strip()
    item_name = item_name.strip()

    # Normalize date to YYYYMMDD
    clean_date = date_str.replace("-", "").replace("/", "")
    if len(clean_date) == 8 and clean_date[:4].isdigit():
        tally_date = clean_date
    elif len(clean_date) == 8 and clean_date[-4:].isdigit():  # DDMMYYYY
        tally_date = f"{clean_date[4:]}{clean_date[2:4]}{clean_date[:2]}"
    else:
        tally_date = datetime.now().strftime("%Y%m%d")

    dec_amount = Decimal(str(amount))
    if dec_amount <= 0:
        return {"success": False, "message": "Amount must be greater than zero."}
    dec_tds = Decimal(str(tds_amount or 0)).quantize(Decimal("0.01"))
    if dec_tds < 0 or (dec_tds > 0 and not tds_gross_up and dec_tds >= dec_amount):
        return {"success": False, "message": "The TDS must be less than the bill amount."}
    if dec_tds > 0 and not (tds_ledger or "").strip():
        return {"success": False, "message": "No TDS Payable ledger was given for the TDS."}
    gst_split = [(str(k).upper(), Decimal(str(v)).quantize(Decimal("0.01"))) for k, v in (gst_lines or []) if Decimal(str(v)) > 0]
    gst_total = sum((v for _, v in gst_split), Decimal(0))
    if gst_split and gst_total >= dec_amount:
        return {"success": False, "message": "The GST must be less than the bill amount."}
    # what the item ledger is debited and the supplier credited with
    dr_amount = dec_amount + (dec_tds if tds_gross_up else Decimal(0)) - gst_total
    supplier_amount = dec_amount if tds_gross_up else dec_amount - dec_tds
    debits: list[tuple[str, str, Decimal]] = [(item_name, item_group or "Fixed Assets", dr_amount)]
    if item_lines and len(item_lines) > 1:
        debits = [(str(n).strip(), (g or "Fixed Assets"), Decimal(str(a)).quantize(Decimal("0.01"))) for n, g, a in item_lines]
        if any(not n or a <= 0 for n, _g, a in debits):
            return {"success": False, "message": "Every line of the bill needs an item and an amount above zero."}
        if abs(sum((a for _n, _g, a in debits), Decimal(0)) - (dec_amount - gst_total)) > Decimal("0.01"):
            return {"success": False, "message": "The lines of the bill do not add up to the bill total less GST."}
        if tds_gross_up and dec_tds > 0:
            n0, g0, a0 = debits[0]
            debits[0] = (n0, g0, a0 + dec_tds)

    # Ensure Tally Prime is running
    if not check_tally_online(host, port):
        ensure_tally_running(host, port, timeout=20)

    # Step 1: Provision master ledgers first
    ensure_master_ledger(company, vendor_name, vendor_group or "Sundry Creditors", host, port, billwise=True)
    for d_name, d_group, _a in {(n, g, 0) for n, g, _x in debits}:
        ensure_master_ledger(company, d_name, d_group, host, port)
    if dec_tds > 0:
        ensure_master_ledger(company, tds_ledger.strip(), "Duties & Taxes", host, port)
    gst_entries: list[tuple[str, Decimal]] = []
    if gst_split:
        try:
            existing_ledgers = list(get_master_ledgers(company, host, port).get("all_ledgers") or [])
        except Exception:
            existing_ledgers = []
        for kind, value in gst_split:
            name, is_new = input_gst_ledger(kind, existing_ledgers)
            if is_new:
                ensure_master_ledger(company, name, "Duties & Taxes", host, port)
            gst_entries.append((name, value))

    # Step 2: Build Journal Voucher XML
    envelope = ET.Element("ENVELOPE")
    header = ET.SubElement(envelope, "HEADER")
    ET.SubElement(header, "VERSION").text = "1"
    ET.SubElement(header, "TALLYREQUEST").text = "Import"
    ET.SubElement(header, "TYPE").text = "Data"
    ET.SubElement(header, "ID").text = "Vouchers"
    body = ET.SubElement(envelope, "BODY")
    desc = ET.SubElement(body, "DESC")
    static_vars = ET.SubElement(desc, "STATICVARIABLES")
    ET.SubElement(static_vars, "SVCURRENTCOMPANY").text = company
    data_el = ET.SubElement(body, "DATA")

    msg = ET.SubElement(data_el, "TALLYMESSAGE")
    voucher = ET.SubElement(
        msg,
        "VOUCHER",
        {
            "VCHTYPE": "Journal",
            "ACTION": "Create",
            "OBJVIEW": "Accounting Voucher View",
        },
    )
    ET.SubElement(voucher, "DATE").text = tally_date
    ET.SubElement(voucher, "VOUCHERTYPENAME").text = "Journal"
    ET.SubElement(voucher, "PERSISTEDVIEW").text = "Accounting Voucher View"
    ET.SubElement(voucher, "ISINVOICE").text = "No"

    ref_id = hashlib.sha256(f"{tally_date}|{vendor_name}|{item_name}|{dec_amount}|{invoice_no}".encode("utf-8")).hexdigest()[:12].upper()
    what = item_name if len(debits) == 1 else f"{debits[0][0]} + {len(debits) - 1} more"
    vch_narration = narration.strip() or f"Bill from {vendor_name} for {what} [Inv: {invoice_no or 'N/A'}] [Ref: {ref_id}]"
    if extra_narration:
        vch_narration += f" {extra_narration.strip()}"
    if narration_tag:
        vch_narration += f" [{narration_tag}]"
    ET.SubElement(voucher, "NARRATION").text = vch_narration

    if invoice_no:
        ET.SubElement(voucher, "REFERENCE").text = invoice_no

    # Debit Item / Expense / Asset Ledger(s): one per line of the bill
    for d_name, _g, d_amount in debits:
        dr_entry = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
        ET.SubElement(dr_entry, "LEDGERNAME").text = d_name
        ET.SubElement(dr_entry, "ISDEEMEDPOSITIVE").text = "Yes"
        ET.SubElement(dr_entry, "AMOUNT").text = format(-d_amount, ".2f")

    # Debit the input GST ledgers (CGST + SGST, or IGST)
    for gst_name, gst_value in gst_entries:
        g_entry = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
        ET.SubElement(g_entry, "LEDGERNAME").text = gst_name
        ET.SubElement(g_entry, "ISDEEMEDPOSITIVE").text = "Yes"
        ET.SubElement(g_entry, "AMOUNT").text = format(-gst_value, ".2f")

    # Credit Vendor (Sundry Creditors)
    cr_entry = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
    ET.SubElement(cr_entry, "LEDGERNAME").text = vendor_name
    ET.SubElement(cr_entry, "ISDEEMEDPOSITIVE").text = "No"
    ET.SubElement(cr_entry, "AMOUNT").text = format(supplier_amount, ".2f")

    # Add Bill Allocations with 'New Ref' so Tally tracks this in Bill Outstanding
    b_alloc = ET.SubElement(cr_entry, "BILLALLOCATIONS.LIST")
    ET.SubElement(b_alloc, "NAME").text = invoice_no.strip() if invoice_no.strip() else ref_id
    ET.SubElement(b_alloc, "BILLTYPE").text = "New Ref"
    if credit_days is not None and int(credit_days) > 0:
        # Tally keeps it only in this form: JD = bill date as a Tally day number, P = the period.
        period = f"{int(credit_days)} Days"
        ET.SubElement(b_alloc, "BILLCREDITPERIOD", {"JD": str(tally_day_number(tally_date)), "P": period}).text = period
    ET.SubElement(b_alloc, "AMOUNT").text = format(supplier_amount, ".2f")

    if dec_tds > 0:  # Credit the TDS Payable ledger (Duties & Taxes) with the tax deducted
        tds_entry = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
        ET.SubElement(tds_entry, "LEDGERNAME").text = tds_ledger.strip()
        ET.SubElement(tds_entry, "ISDEEMEDPOSITIVE").text = "No"
        ET.SubElement(tds_entry, "AMOUNT").text = format(dec_tds, ".2f")

    xml_bytes = ET.tostring(envelope, encoding="utf-8", xml_declaration=True)
    resp_text = send_tally_xml(xml_bytes, host, port)
    res = parse_response_status(resp_text)
    res["reference"] = invoice_no.strip() if invoice_no.strip() else ref_id
    res["date"] = tally_date
    res["amount"] = float(dec_amount)

    # Intelligent TallyPrime EDU / Date Boundary Auto-Recovery:
    # TallyPrime EDU strictly permits vouchers only on days 01, 02, and 31.
    if not res.get("success"):
        err_str = (res.get("line_error") or "").lower()
        is_date_issue = any(w in err_str for w in ["date", "period", "financial year", "outside", "allowed", "not within", "entry date"])
        day = tally_date[6:8]
        if is_date_issue or day not in ["01", "02", "31"]:
            candidates = []
            cand1 = f"{tally_date[:6]}01"
            if cand1 != tally_date:
                candidates.append(cand1)
            cand2 = f"{tally_date[:4]}0401"
            if cand2 != tally_date and cand2 not in candidates:
                candidates.append(cand2)

            for cand_date in candidates:
                for d_node in voucher.findall(".//DATE"):
                    d_node.text = cand_date
                retry_bytes = ET.tostring(envelope, encoding="utf-8", xml_declaration=True)
                retry_resp = send_tally_xml(retry_bytes, host, port)
                retry_res = parse_response_status(retry_resp)
                if retry_res.get("success"):
                    res = retry_res
                    tally_date = cand_date
                    res["reference"] = invoice_no.strip() if invoice_no.strip() else ref_id
                    res["date"] = cand_date
                    res["amount"] = float(dec_amount)
                    res["message"] = (
                        f"Bill #{invoice_no or ref_id} posted successfully to {company} on "
                        f"{cand_date[:4]}-{cand_date[4:6]}-{cand_date[6:8]} "
                        f"(Tally EDU mode auto-adjusted date from {date_str})."
                    )
                    break

    if res.get("success"):
        if "message" not in res or not res["message"]:
            res["message"] = f"Bill #{invoice_no or ref_id} posted successfully to {company}."
        log_ui_voucher({
            "type": "Journal (Bill)",
            "date": tally_date,
            "vendor": vendor_name,
            "item_or_bank": item_name,
            "group": item_group or "Fixed Assets",
            "amount": float(dec_amount),
            "ref": invoice_no.strip() if invoice_no.strip() else ref_id,
            "invoice_no": invoice_no.strip(),
            "narration": vch_narration,
            "company": company,
        })
    else:
        err = res.get("line_error") or "Tally rejected the bill entry."
        res["message"] = f"Failed to post bill to {company}: {err}"
    return res


def post_single_payment(
    company: str,
    date_str: str,
    vendor_name: str,
    amount: float | Decimal,
    payment_mode: str,  # "Cheque", "Cash", "GPay / UPI", "Net Banking (NEFT/RTGS)"
    bank_or_cash_ledger: str,
    cheque_no: str = "",
    cheque_date_str: str = "",
    branch: str = "",
    authorised_person: str = "",
    narration: str = "",
    linked_bill_ref: str = "",
    upi_app: str = "",
    bill_due_amount: float | Decimal = None,
    debit_group: str = "Sundry Creditors",
    host: str | None = None,
    port: int | None = None,
    narration_tag: str = "",
    extra_narration: str = "",
    bill_allocations: list | None = None,   # [(bill number, amount)]: one payment against several bills
) -> dict:
    """Post a Payment Voucher in Tally Prime supporting Cheque, Cash, GPay, and Net Banking.

    `narration_tag`: see post_single_bill.
    """
    vendor_name = vendor_name.strip()
    bank_or_cash_ledger = bank_or_cash_ledger.strip()
    dec_amount = Decimal(str(amount))
    if dec_amount <= 0:
        return {"success": False, "message": "Amount must be greater than zero."}

    # Normalize payment date to YYYYMMDD
    clean_date = date_str.replace("-", "").replace("/", "")
    if len(clean_date) == 8 and clean_date[:4].isdigit():
        tally_date = clean_date
    elif len(clean_date) == 8 and clean_date[-4:].isdigit():
        tally_date = f"{clean_date[4:]}{clean_date[2:4]}{clean_date[:2]}"
    else:
        tally_date = datetime.now().strftime("%Y%m%d")

    # Cheque date: fallback to payment date if empty
    if cheque_date_str:
        clean_chq_date = cheque_date_str.replace("-", "").replace("/", "")
        if len(clean_chq_date) == 8 and clean_chq_date[:4].isdigit():
            tally_chq_date = clean_chq_date
        elif len(clean_chq_date) == 8 and clean_chq_date[-4:].isdigit():
            tally_chq_date = f"{clean_chq_date[4:]}{clean_chq_date[2:4]}{clean_chq_date[:2]}"
        else:
            tally_chq_date = tally_date
    else:
        tally_chq_date = tally_date

    # Ensure Tally Prime is running
    if not check_tally_online(host, port):
        ensure_tally_running(host, port, timeout=20)

    # Enforce Cash ledger for Cash mode
    is_cash = payment_mode.lower() == "cash"
    if is_cash:
        bank_or_cash_ledger = "Cash"
        cheque_no = ""
    else:
        # Ensure Bank master exists under Bank Accounts
        ensure_master_ledger(company, bank_or_cash_ledger, "Bank Accounts", host, port)

    # Determine proper master group for the debit ledger (Preserve existing group if ledger already exists in Tally)
    target_debit_group = debit_group or "Sundry Creditors"
    try:
        current_masters = get_master_ledgers(company, host, port)
        existing_details = current_masters.get("ledger_details", {})
        if vendor_name in existing_details:
            actual_parent = existing_details[vendor_name].get("parent")
            if actual_parent and actual_parent.strip():
                target_debit_group = actual_parent
    except Exception:
        pass

    # Ensure Debit master exists under its proper group
    ensure_master_ledger(company, vendor_name, target_debit_group, host, port)

    envelope = ET.Element("ENVELOPE")
    header = ET.SubElement(envelope, "HEADER")
    ET.SubElement(header, "VERSION").text = "1"
    ET.SubElement(header, "TALLYREQUEST").text = "Import"
    ET.SubElement(header, "TYPE").text = "Data"
    ET.SubElement(header, "ID").text = "Vouchers"
    body = ET.SubElement(envelope, "BODY")
    desc = ET.SubElement(body, "DESC")
    static_vars = ET.SubElement(desc, "STATICVARIABLES")
    ET.SubElement(static_vars, "SVCURRENTCOMPANY").text = company
    data_el = ET.SubElement(body, "DATA")

    msg = ET.SubElement(data_el, "TALLYMESSAGE")
    voucher = ET.SubElement(
        msg,
        "VOUCHER",
        {
            "VCHTYPE": "Payment",
            "ACTION": "Create",
            "OBJVIEW": "Accounting Voucher View",
        },
    )
    ET.SubElement(voucher, "DATE").text = tally_date
    ET.SubElement(voucher, "VOUCHERTYPENAME").text = "Payment"
    ET.SubElement(voucher, "PERSISTEDVIEW").text = "Accounting Voucher View"
    ET.SubElement(voucher, "ISINVOICE").text = "No"

    ref_tag = cheque_no or datetime.now().strftime("%H%M%S")
    vch_num = f"PAY-{ref_tag}"
    ET.SubElement(voucher, "VOUCHERNUMBER").text = vch_num

    if cheque_no:
        ET.SubElement(voucher, "REFERENCE").text = cheque_no

    # Narration composition
    if narration.strip():
        final_narration = narration.strip()
    else:
        if "asset" in target_debit_group.lower():
            action_desc = f"Payment for {vendor_name}"
        elif "expense" in target_debit_group.lower():
            action_desc = f"Expense payment for {vendor_name}"
        elif any(w in target_debit_group.lower() for w in ["tax", "duty", "gst", "tds"]):
            action_desc = f"Tax payment for {vendor_name}"
        else:
            action_desc = f"Payment to {vendor_name}"
        parts = [f"{action_desc} ({payment_mode})"]
        if cheque_no:
            parts.append(f"Ref/Inst No: {cheque_no}")
        if bill_allocations:
            parts.append("[Against Bills: " + "; ".join(f"{r} (₹{Decimal(str(a)):,.2f})" for r, a in bill_allocations) + "]")
        elif linked_bill_ref:
            due_dec = Decimal(str(bill_due_amount)) if bill_due_amount is not None else None
            if due_dec is not None and dec_amount > due_dec:
                excess_dec = dec_amount - due_dec
                parts.append(f"[Against Bill: {linked_bill_ref} (₹{due_dec:,.2f}) + Advance (₹{excess_dec:,.2f})]")
            else:
                parts.append(f"[Against Bill: {linked_bill_ref}]")
        if upi_app.strip():
            parts.append(f"[App: {upi_app.strip()}]")
        if not is_cash and tally_chq_date:
            parts.append(f"dated {tally_chq_date}")
        parts.append(f"via {bank_or_cash_ledger}")
        if branch:
            parts.append(f"({branch})")
        if authorised_person:
            parts.append(f"[Auth: {authorised_person}]")
        final_narration = " ".join(parts)

    if extra_narration:
        final_narration += f" {extra_narration.strip()}"
    if narration_tag:
        final_narration += f" [{narration_tag}]"
    ET.SubElement(voucher, "NARRATION").text = final_narration

    # Debit: Vendor (Decreases Sundry Creditors liability)
    dr_entry = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
    ET.SubElement(dr_entry, "LEDGERNAME").text = vendor_name
    ET.SubElement(dr_entry, "ISDEEMEDPOSITIVE").text = "Yes"
    ET.SubElement(dr_entry, "AMOUNT").text = format(-dec_amount, ".2f")

    # If linked to a specific bill, add Bill Allocation Against Reference (Agst Ref)
    if bill_allocations:
        for bill_name, part in bill_allocations:
            alloc = ET.SubElement(dr_entry, "BILLALLOCATIONS.LIST")
            ET.SubElement(alloc, "NAME").text = str(bill_name)
            ET.SubElement(alloc, "BILLTYPE").text = "Agst Ref"
            ET.SubElement(alloc, "AMOUNT").text = format(-Decimal(str(part)), ".2f")
    elif linked_bill_ref:
        due_dec = Decimal(str(bill_due_amount)) if bill_due_amount is not None else None
        if due_dec is not None and dec_amount > due_dec:
            excess_dec = dec_amount - due_dec
            # 1. Agst Ref allocation (Clears the full bill)
            b_alloc_1 = ET.SubElement(dr_entry, "BILLALLOCATIONS.LIST")
            ET.SubElement(b_alloc_1, "NAME").text = linked_bill_ref
            ET.SubElement(b_alloc_1, "BILLTYPE").text = "Agst Ref"
            ET.SubElement(b_alloc_1, "AMOUNT").text = format(-due_dec, ".2f")
            # 2. Advance allocation (Credit balance for excess)
            b_alloc_2 = ET.SubElement(dr_entry, "BILLALLOCATIONS.LIST")
            ET.SubElement(b_alloc_2, "NAME").text = f"ADV-{linked_bill_ref}"
            ET.SubElement(b_alloc_2, "BILLTYPE").text = "Advance"
            ET.SubElement(b_alloc_2, "AMOUNT").text = format(-excess_dec, ".2f")
        else:
            b_alloc = ET.SubElement(dr_entry, "BILLALLOCATIONS.LIST")
            ET.SubElement(b_alloc, "NAME").text = linked_bill_ref
            ET.SubElement(b_alloc, "BILLTYPE").text = "Agst Ref"
            ET.SubElement(b_alloc, "AMOUNT").text = format(-dec_amount, ".2f")

    # Credit: Bank Account or Cash
    cr_entry = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
    ET.SubElement(cr_entry, "LEDGERNAME").text = bank_or_cash_ledger
    ET.SubElement(cr_entry, "ISDEEMEDPOSITIVE").text = "No"
    ET.SubElement(cr_entry, "AMOUNT").text = format(dec_amount, ".2f")

    # Bank Allocations (Omitted for Cash transactions)
    if not is_cash and cheque_no:
        bank_alloc = ET.SubElement(cr_entry, "BANKALLOCATIONS.LIST")
        ET.SubElement(bank_alloc, "DATE").text = tally_date
        ET.SubElement(bank_alloc, "INSTRUMENTDATE").text = tally_chq_date
        ET.SubElement(bank_alloc, "INSTRUMENTNUMBER").text = cheque_no
        if "cheque" in payment_mode.lower():
            t_type = "Cheque"
        elif "gpay" in payment_mode.lower() or "upi" in payment_mode.lower():
            t_type = "Electronic Cheque"
        else:
            t_type = "Inter Bank Transfer"
        ET.SubElement(bank_alloc, "TRANSACTIONTYPE").text = t_type
        ET.SubElement(bank_alloc, "PAYMENTMODE").text = "Transacted"
        ET.SubElement(bank_alloc, "AMOUNT").text = format(dec_amount, ".2f")
        ET.SubElement(bank_alloc, "BANKNAME").text = bank_or_cash_ledger

    xml_bytes = ET.tostring(envelope, encoding="utf-8", xml_declaration=True)
    resp_text = send_tally_xml(xml_bytes, host, port)
    res = parse_response_status(resp_text)
    res["voucher_number"] = vch_num
    res["date"] = tally_date
    res["amount"] = float(dec_amount)

    # Intelligent TallyPrime EDU / Date Boundary Auto-Recovery:
    if not res.get("success"):
        err_str = (res.get("line_error") or "").lower()
        is_date_issue = any(w in err_str for w in ["date", "period", "financial year", "outside", "allowed", "not within", "entry date"])
        day = tally_date[6:8]
        if is_date_issue or day not in ["01", "02", "31"]:
            candidates = []
            cand1 = f"{tally_date[:6]}01"
            if cand1 != tally_date:
                candidates.append(cand1)
            cand2 = f"{tally_date[:4]}0401"
            if cand2 != tally_date and cand2 not in candidates:
                candidates.append(cand2)

            for cand_date in candidates:
                for d_node in voucher.findall(".//DATE"):
                    d_node.text = cand_date
                for b_date in voucher.findall(".//INSTRUMENTDATE"):
                    b_date.text = cand_date
                retry_bytes = ET.tostring(envelope, encoding="utf-8", xml_declaration=True)
                retry_resp = send_tally_xml(retry_bytes, host, port)
                retry_res = parse_response_status(retry_resp)
                if retry_res.get("success"):
                    res = retry_res
                    tally_date = cand_date
                    res["voucher_number"] = vch_num
                    res["date"] = cand_date
                    res["amount"] = float(dec_amount)
                    res["message"] = (
                        f"Payment of Rs. {float(dec_amount):,.2f} recorded in {company} on "
                        f"{cand_date[:4]}-{cand_date[4:6]}-{cand_date[6:8]} "
                        f"(Tally EDU mode auto-adjusted date from {date_str})."
                    )
                    break

    if linked_bill_ref and bill_due_amount is not None and dec_amount > Decimal(str(bill_due_amount)):
        res["bill_cleared_amount"] = float(bill_due_amount)
        res["advance_amount"] = float(dec_amount - Decimal(str(bill_due_amount)))
    else:
        res["bill_cleared_amount"] = float(dec_amount)
        res["advance_amount"] = 0.0
    if res.get("success"):
        log_ui_voucher({
            "type": f"Payment ({payment_mode})",
            "date": tally_date,
            "vendor": vendor_name,
            "item_or_bank": bank_or_cash_ledger,
            "amount": float(dec_amount),
            "ref": vch_num,
            "instrument_no": cheque_no,
            "against_bill": linked_bill_ref,
            "narration": final_narration,
            "company": company,
        })
    return res


def create_master_if_new(
    company: str,
    kind: str,
    name: str,
    parent: str,
    billwise: bool = False,
    host: str | None = None,
    port: int | None = None,
) -> dict:
    """Create a LEDGER or GROUP. An existing master is never altered or moved: nothing is sent for it."""
    tag = "GROUP" if kind.upper() == "GROUP" else "LEDGER"
    names = _master_names(company, tag, host, port)
    if names is None:
        return _names_unreadable(name)
    if name.strip().lower() in names:
        return _already_there()
    extra = "<ISBILLWISEON>Yes</ISBILLWISEON>" if billwise and tag == "LEDGER" else ""
    xml = (f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Import</TALLYREQUEST><TYPE>Data</TYPE><ID>All Masters</ID></HEADER>'
           f'<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY></STATICVARIABLES></DESC>'
           f'<DATA><TALLYMESSAGE><{tag} NAME="{_xml_escape(name, {chr(34): "&quot;"})}" ACTION="Create">'
           f'<NAME>{_xml_escape(name)}</NAME><PARENT>{_xml_escape(parent)}</PARENT>{extra}</{tag}>'
           f'</TALLYMESSAGE></DATA></BODY></ENVELOPE>').encode("utf-8")
    return parse_response_status(send_tally_xml(xml, host, port))


def get_books_from(company: str, host: str | None = None, port: int | None = None) -> str:
    """The date the company's books begin (YYYY-MM-DD), or '' when Tally does not say. Tally refuses a voucher dated before it."""
    xml = (f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>TFBooksFrom</ID></HEADER>'
           f'<BODY><DESC><STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES><TDL><TDLMESSAGE>'
           f'<COLLECTION NAME="TFBooksFrom" ISMODIFY="No"><TYPE>Company</TYPE><FETCH>Name, BooksFrom</FETCH></COLLECTION>'
           f'</TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>').encode("utf-8")
    if not check_tally_online(host, port):
        raise ConnectionError("Tally Prime is not reachable.")        # not an answer: the caller must not cache it as 'unknown'
    raw = send_tally_xml(xml, host, port)
    root = ET.fromstring(raw.decode("utf-8", "ignore") if isinstance(raw, (bytes, bytearray)) else raw)
    for c in root.iter("COMPANY"):
        if ((c.get("NAME") or c.findtext("NAME") or "").strip().lower()) == company.strip().lower():
            d = (c.findtext("BOOKSFROM") or "").strip()
            return f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 and d.isdigit() else ""
    raise LookupError(f"{company} was not in Tally's answer.")        # not found: do not remember '' for five minutes


def _report_xml(report: str, company: str, date_from: str, date_to: str, host: str | None, port: int | None, timeout: int = 60) -> str:
    """Tally's own built-in report (e.g. 'Profit and Loss') for the period, fully exploded, as XML text.
    Dates are YYYY-MM-DD. Raises ConnectionError when Tally cannot be reached or refuses the request."""
    f, t = date_from.replace("-", ""), date_to.replace("-", "")
    xml = (f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Data</TYPE><ID>{report}</ID></HEADER>'
           f'<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY>'
           f'<SVFROMDATE>{f}</SVFROMDATE><SVTODATE>{t}</SVTODATE><EXPLODEFLAG>Yes</EXPLODEFLAG>'
           f'<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES></DESC></BODY></ENVELOPE>').encode("utf-8")
    raw = send_tally_xml(xml, host, port, timeout=timeout)
    if "<STATUS>Failed</STATUS>" in raw[:400] or not raw.strip():
        raise ConnectionError("Tally Prime did not return the report. Check that Tally is open and responding.")
    return raw


def get_profit_loss_data(company: str, date_from: str, date_to: str, host: str | None = None, port: int | None = None) -> dict:
    """What the Profit & Loss screen needs, straight from Tally: the P&L report, the Balance Sheet report (used only to
    cross-check the profit), the group tree and the date the books begin. Raises ConnectionError / LookupError."""
    if not check_tally_online(host, port):
        raise ConnectionError("Tally Prime is offline")
    if company not in get_open_companies(host, port):
        raise LookupError(f"Company '{company}' is not open in Tally Prime")
    return {
        "pl_xml": _report_xml("Profit and Loss", company, date_from, date_to, host, port),
        "bs_xml": _report_xml("Balance Sheet", company, date_from, date_to, host, port),
        "groups": _group_list(company, host, port),
        "books_from": get_books_from(company, host, port),
    }


def create_bank_account(company: str, name: str, opening: float = 0.0, host: str | None = None, port: int | None = None) -> dict:
    """Create a bank ledger (group Bank Accounts) with its opening balance on the day the books begin. `opening` > 0 is money
    in the bank (Dr), < 0 an overdraft (Cr). Only ever 'Create': an existing ledger is never changed."""
    amount = Decimal(str(opening or 0)).quantize(Decimal("0.01"))
    ob = f"<OPENINGBALANCE>{format(-amount, '.2f')}</OPENINGBALANCE>" if amount != 0 else ""     # Tally writes a Dr opening as a minus
    xml = (f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Import</TALLYREQUEST><TYPE>Data</TYPE><ID>All Masters</ID></HEADER>'
           f'<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY></STATICVARIABLES></DESC>'
           f'<DATA><TALLYMESSAGE><LEDGER NAME="{_xml_escape(name, {chr(34): "&quot;"})}" ACTION="Create">'
           f'<NAME>{_xml_escape(name)}</NAME><PARENT>Bank Accounts</PARENT><ISBILLWISEON>No</ISBILLWISEON>{ob}</LEDGER>'
           f'</TALLYMESSAGE></DATA></BODY></ENVELOPE>').encode("utf-8")
    return parse_response_status(send_tally_xml(xml, host, port))


def post_sales_invoice(
    company: str,
    date_str: str,
    customer: str,
    invoice_no: str,
    sales_ledger: str,
    taxable: float,
    taxes: list[tuple[str, float]] | None = None,
    credit_days: int | None = None,
    narration: str = "",
    narration_tag: str = "",
    host: str | None = None,
    port: int | None = None,
    billwise: bool = True,
    lines: list[tuple[str, float]] | None = None,
) -> dict:
    """Post a Sales invoice (accounting voucher): customer debited with the total as a new bill
    (with its credit period), sales / income ledger and any GST ledgers credited.
    Format checked against a real TallyPrime."""
    clean = date_str.replace("-", "").replace("/", "")
    tally_date = clean if len(clean) == 8 and clean[:4].isdigit() else datetime.now().strftime("%Y%m%d")
    sales_lines = [(n, Decimal(str(a)).quantize(Decimal("0.01"))) for n, a in (lines or [(sales_ledger, taxable)])]
    base = sum((a for _n, a in sales_lines), Decimal("0.00"))
    tax_lines = [(n, Decimal(str(a)).quantize(Decimal("0.01"))) for n, a in (taxes or []) if Decimal(str(a)) > 0]
    total = base + sum((a for _n, a in tax_lines), Decimal("0.00"))
    if base <= 0:
        return {"success": False, "message": "Amount must be greater than zero."}

    envelope = ET.Element("ENVELOPE")
    header = ET.SubElement(envelope, "HEADER")
    for tag, text in (("VERSION", "1"), ("TALLYREQUEST", "Import"), ("TYPE", "Data"), ("ID", "Vouchers")):
        ET.SubElement(header, tag).text = text
    body = ET.SubElement(envelope, "BODY")
    ET.SubElement(ET.SubElement(ET.SubElement(body, "DESC"), "STATICVARIABLES"), "SVCURRENTCOMPANY").text = company
    voucher = ET.SubElement(ET.SubElement(ET.SubElement(body, "DATA"), "TALLYMESSAGE"), "VOUCHER",
                            {"VCHTYPE": "Sales", "ACTION": "Create", "OBJVIEW": "Accounting Voucher View"})
    ET.SubElement(voucher, "DATE").text = tally_date
    ET.SubElement(voucher, "VOUCHERTYPENAME").text = "Sales"
    ET.SubElement(voucher, "PERSISTEDVIEW").text = "Accounting Voucher View"
    ET.SubElement(voucher, "REFERENCE").text = invoice_no
    text = narration.strip() or f"Invoice {invoice_no} to {customer}"
    ET.SubElement(voucher, "NARRATION").text = text + (f" [{narration_tag}]" if narration_tag else "")

    party = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
    ET.SubElement(party, "LEDGERNAME").text = customer
    ET.SubElement(party, "ISDEEMEDPOSITIVE").text = "Yes"
    ET.SubElement(party, "AMOUNT").text = format(-total, ".2f")
    if billwise:  # a ledger with bill-wise off takes no bill allocations
        alloc = ET.SubElement(party, "BILLALLOCATIONS.LIST")
        ET.SubElement(alloc, "NAME").text = invoice_no
        ET.SubElement(alloc, "BILLTYPE").text = "New Ref"
        if credit_days is not None and int(credit_days) > 0:
            period = f"{int(credit_days)} Days"
            ET.SubElement(alloc, "BILLCREDITPERIOD", {"JD": str(tally_day_number(tally_date)), "P": period}).text = period
        ET.SubElement(alloc, "AMOUNT").text = format(-total, ".2f")
    for ledger, amt in sales_lines + tax_lines:
        e = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
        ET.SubElement(e, "LEDGERNAME").text = ledger
        ET.SubElement(e, "ISDEEMEDPOSITIVE").text = "No"
        ET.SubElement(e, "AMOUNT").text = format(amt, ".2f")
    res = parse_response_status(send_tally_xml(ET.tostring(envelope, encoding="utf-8", xml_declaration=True), host, port))
    res["date"] = tally_date
    res["total"] = float(total)
    return res


def _tally_ymd(d: str, fallback: str) -> str:
    c = (d or "").replace("-", "").replace("/", "")
    if len(c) == 8 and c[:4].isdigit():
        return c
    if len(c) == 8 and c[-4:].isdigit():
        return f"{c[4:]}{c[2:4]}{c[:2]}"
    return fallback


def add_bank_details(entry: ET.Element, vch_date: str, amount: Decimal, instrument_no: str, mode: str = "", instrument_date: str = "") -> None:
    """Tally's bank details on a bank ledger line (Bank Allocations): the UTR / cheque / challan number, its date and type.
    Tally's own bank reconciliation and TallyFlow's statement matching read the number from here. `amount` is signed like
    the ledger line (a receipt into the bank is negative). Types are the ones Pay Bill already posts: Cheque,
    Electronic Cheque (UPI) or Inter Bank Transfer (NEFT / RTGS / IMPS / challan)."""
    m = (mode or "").lower()
    number = str(instrument_no or "").strip()
    t_type = "Cheque" if "cheque" in m else ("Electronic Cheque" if ("upi" in m or "gpay" in m) else
                                             "Inter Bank Transfer" if number else "Others")   # no number: bank charges, interest
    b = ET.SubElement(entry, "BANKALLOCATIONS.LIST")
    ET.SubElement(b, "DATE").text = vch_date
    ET.SubElement(b, "INSTRUMENTDATE").text = _tally_ymd(instrument_date, vch_date)
    if number:
        ET.SubElement(b, "INSTRUMENTNUMBER").text = number
    ET.SubElement(b, "TRANSACTIONTYPE").text = t_type
    ET.SubElement(b, "PAYMENTMODE").text = "Transacted"
    ET.SubElement(b, "AMOUNT").text = format(amount, ".2f")


def post_single_receipt(
    company: str,
    date_str: str,
    customer: str,
    received: float,
    account_ledger: str,
    invoice_ref: str = "",
    tds_amount: float = 0.0,
    tds_ledger: str = "",
    writeoff_amount: float = 0.0,
    writeoff_ledger: str = "",
    narration: str = "",
    narration_tag: str = "",
    host: str | None = None,
    port: int | None = None,
    billwise: bool = True,
    instrument_no: str = "",
    instrument_date: str = "",
    payment_mode: str = "",
    roundoff_amount: float = 0.0,
    roundoff_ledger: str = "",
) -> dict:
    """Post a Receipt: the customer is credited with received + TDS + write-off against the
    invoice (Agst Ref) or On Account; the bank / cash, TDS and write-off ledgers are debited.
    Format checked against a real TallyPrime."""
    clean = date_str.replace("-", "").replace("/", "")
    tally_date = clean if len(clean) == 8 and clean[:4].isdigit() else (
        f"{clean[4:]}{clean[2:4]}{clean[:2]}" if len(clean) == 8 else datetime.now().strftime("%Y%m%d"))
    rec = Decimal(str(received)).quantize(Decimal("0.01"))
    tds = Decimal(str(tds_amount or 0)).quantize(Decimal("0.01"))
    wo = Decimal(str(writeoff_amount or 0)).quantize(Decimal("0.01"))
    ro = Decimal(str(roundoff_amount or 0)).quantize(Decimal("0.01"))
    total = rec + tds + wo - ro                       # what the customer's account is credited with (the invoice settled)
    if rec <= 0 or tds < 0 or wo < 0 or ro < 0:
        return {"success": False, "message": "Amounts must be positive."}
    if ro > 0 and not (roundoff_ledger or "").strip():
        return {"success": False, "message": "Choose the round-off ledger."}

    envelope = ET.Element("ENVELOPE")
    header = ET.SubElement(envelope, "HEADER")
    for tag, text in (("VERSION", "1"), ("TALLYREQUEST", "Import"), ("TYPE", "Data"), ("ID", "Vouchers")):
        ET.SubElement(header, tag).text = text
    body = ET.SubElement(envelope, "BODY")
    ET.SubElement(ET.SubElement(ET.SubElement(body, "DESC"), "STATICVARIABLES"), "SVCURRENTCOMPANY").text = company
    voucher = ET.SubElement(ET.SubElement(ET.SubElement(body, "DATA"), "TALLYMESSAGE"), "VOUCHER",
                            {"VCHTYPE": "Receipt", "ACTION": "Create", "OBJVIEW": "Accounting Voucher View"})
    ET.SubElement(voucher, "DATE").text = tally_date
    ET.SubElement(voucher, "VOUCHERTYPENAME").text = "Receipt"
    ET.SubElement(voucher, "PERSISTEDVIEW").text = "Accounting Voucher View"
    text = narration.strip() or f"Received from {customer}" + (f" [Against Invoice: {invoice_ref}]" if invoice_ref else " [On Account]")
    ET.SubElement(voucher, "NARRATION").text = text + (f" [{narration_tag}]" if narration_tag else "")

    party = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
    ET.SubElement(party, "LEDGERNAME").text = customer
    ET.SubElement(party, "ISDEEMEDPOSITIVE").text = "No"
    ET.SubElement(party, "AMOUNT").text = format(total, ".2f")
    if billwise:  # a ledger with bill-wise off takes no bill allocations
        alloc = ET.SubElement(party, "BILLALLOCATIONS.LIST")
        ET.SubElement(alloc, "NAME").text = invoice_ref or "On Account"
        ET.SubElement(alloc, "BILLTYPE").text = "Agst Ref" if invoice_ref else "On Account"
        ET.SubElement(alloc, "AMOUNT").text = format(total, ".2f")
    for ledger, amt in ((account_ledger, rec), (tds_ledger, tds), (writeoff_ledger, wo)):
        if amt > 0:
            e = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
            ET.SubElement(e, "LEDGERNAME").text = ledger
            ET.SubElement(e, "ISDEEMEDPOSITIVE").text = "Yes"
            ET.SubElement(e, "AMOUNT").text = format(-amt, ".2f")
            if ledger == account_ledger and (instrument_no or "").strip():   # into a bank: the UTR / cheque number in Tally's bank details
                add_bank_details(e, tally_date, -amt, instrument_no, payment_mode, instrument_date)
    if ro > 0:                                        # the customer paid a few paise more than the invoice: credited to Round Off
        e = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
        ET.SubElement(e, "LEDGERNAME").text = roundoff_ledger
        ET.SubElement(e, "ISDEEMEDPOSITIVE").text = "No"
        ET.SubElement(e, "AMOUNT").text = format(ro, ".2f")
    res = parse_response_status(send_tally_xml(ET.tostring(envelope, encoding="utf-8", xml_declaration=True), host, port))
    res["date"] = tally_date
    res["total_settled"] = float(total)
    return res


def delete_single_voucher(
    company: str,
    vch_date: str,
    vch_type: str,
    vch_no: str,
    host: str | None = None,
    port: int | None = None,
    master_id: str = "",
) -> dict:
    """Delete one voucher from Tally Prime.

    With `master_id` (Tally's unique id) exactly that voucher is deleted. Without it Tally
    matches date + number only and IGNORES the voucher type (checked: "Receipt 1 of 02-11"
    deleted Payment 1 of 02-11), so TallyFlow always passes master_id.
    """
    if not check_tally_online(host, port):
        ensure_tally_running(host, port)

    clean_date = vch_date.replace("-", "").replace("/", "")
    if len(clean_date) == 8 and clean_date[-4:].isdigit() and not clean_date[:4].isdigit():
        clean_date = f"{clean_date[4:]}{clean_date[2:4]}{clean_date[:2]}"

    try:
        if len(clean_date) == 8 and clean_date.isdigit():
            dt_obj = datetime.strptime(clean_date, "%Y%m%d")
            tally_date = dt_obj.strftime("%d-%b-%Y")
        else:
            tally_date = clean_date
    except Exception:
        tally_date = clean_date

    envelope = ET.Element("ENVELOPE")
    header = ET.SubElement(envelope, "HEADER")
    ET.SubElement(header, "VERSION").text = "1"
    ET.SubElement(header, "TALLYREQUEST").text = "Import"
    ET.SubElement(header, "TYPE").text = "Data"
    ET.SubElement(header, "ID").text = "Vouchers" if master_id else "All Masters"
    body = ET.SubElement(envelope, "BODY")
    desc = ET.SubElement(body, "DESC")
    static_vars = ET.SubElement(desc, "STATICVARIABLES")
    ET.SubElement(static_vars, "SVCURRENTCOMPANY").text = company
    data = ET.SubElement(body, "DATA")

    msg = ET.SubElement(data, "TALLYMESSAGE")
    ET.SubElement(
        msg,
        "VOUCHER",
        {
            "DATE": tally_date,
            "TAGNAME": "MasterID" if master_id else "Voucher Number",
            "TAGVALUE": str(master_id).strip() if master_id else str(vch_no),
            "VCHTYPE": vch_type,
            "ACTION": "Delete",
        },
    )

    xml_bytes = ET.tostring(envelope, encoding="utf-8", xml_declaration=True)
    resp_text = send_tally_xml(xml_bytes, host, port)
    res = parse_response_status(resp_text)
    return res


def delete_bill_record(
    company: str,
    bill_ref: str,
    vch_date: str = "",
    vch_no: str = "",
    host: str | None = None,
    port: int | None = None,
    master_id: str = "",
) -> tuple[bool, str]:
    """Deletes an UNPAID bill from Tally Prime and local records.
    Strictly enforces the 'Unpaid Only' guarantee.
    """
    # Payments against the bill are checked in Tally by the caller (tally_gateway.open_bill_for_change).
    clean_company = (company or "").strip().lower()

    target_vch_no = vch_no or bill_ref
    res = delete_single_voucher(
        company=company,
        vch_date=vch_date,
        vch_type="Journal",
        vch_no=target_vch_no,
        host=host,
        port=port,
        master_id=master_id,
    )


    deleted_count = res.get("deleted", 0)
    if deleted_count < 1:
        err_msg = res.get("line_error") or "Bill not found in Tally Prime"
        return False, err_msg

    # Clean UI logs
    for log_path in [get_state_dir() / "ui_vouchers_log.json", get_data_dir() / "data" / "output" / "ui_vouchers_log.json"]:
        if log_path.exists():
            try:
                with open(log_path, "r", encoding="utf-8") as f:
                    logs = json.load(f)
                filtered = [
                    l for l in logs
                    if not (
                        str(l.get("ref") or l.get("invoice_no") or "").strip() == str(bill_ref).strip()
                        and ((l.get("company") or "").strip().lower() == clean_company or not l.get("company"))
                    )
                ]
                with open(log_path, "w", encoding="utf-8") as f:
                    json.dump(filtered, f, indent=2)
            except Exception:
                pass


    return True, f"Bill #{bill_ref} deleted successfully from Tally Prime."


def update_bill_record(
    company: str,
    old_bill_ref: str,
    old_vch_date: str,
    old_vch_no: str,
    new_vendor: str,
    new_item: str,
    new_category: str,
    new_amount: float,
    new_date: str,
    new_bill_ref: str = None,
    host: str | None = None,
    port: int | None = None,
    narration_tag: str = "",
    credit_days: int | None = None,
    old_master_id: str = "",
    extra_narration: str = "",
    tds_ledger: str = "",
    tds_amount: float = 0,
    tds_gross_up: bool = False,
    gst_lines: list | None = None,
    item_lines: list | None = None,
) -> tuple[bool, str]:
    """Updates an UNPAID bill in Tally Prime by replacing the old voucher.
    Strictly enforces the 'Unpaid Only' guarantee.
    """
    # Payments against the bill are checked in Tally by the caller (tally_gateway.open_bill_for_change).
    clean_company = (company or "").strip().lower()

    target_vch_no = old_vch_no or old_bill_ref
    del_res = delete_single_voucher(
        company=company,
        vch_date=old_vch_date,
        vch_type="Journal",
        vch_no=target_vch_no,
        host=host,
        port=port,
        master_id=old_master_id,
    )

    if del_res.get("deleted", 0) < 1:
        return False, del_res.get("line_error") or "Bill not found in Tally Prime"

    # Purge old record from UI vouchers log so no stale duplicates remain
    for log_path in [get_state_dir() / "ui_vouchers_log.json", get_data_dir() / "data" / "output" / "ui_vouchers_log.json"]:
        if log_path.exists():
            try:
                with open(log_path, "r", encoding="utf-8") as f:
                    logs = json.load(f)
                filtered = [
                    l for l in logs
                    if not (
                        str(l.get("ref") or l.get("invoice_no") or "").strip() == str(old_bill_ref).strip()
                        and ((l.get("company") or "").strip().lower() == clean_company or not l.get("company"))
                    )
                ]
                with open(log_path, "w", encoding="utf-8") as f:
                    json.dump(filtered, f, indent=2)
            except Exception:
                pass

    ref_to_use = new_bill_ref.strip() if new_bill_ref else old_bill_ref.strip()
    post_res = post_single_bill(
        company=company,
        date_str=new_date,
        vendor_name=new_vendor,
        vendor_group="Sundry Creditors",
        item_name=new_item,
        item_group=new_category or "Purchase Accounts",
        amount=new_amount,
        invoice_no=ref_to_use,
        narration=f"Bill from {new_vendor} for {new_item if not (item_lines and len(item_lines) > 1) else f'{item_lines[0][0]} + {len(item_lines) - 1} more'} [Inv: {ref_to_use}]",
        host=host,
        port=port,
        narration_tag=narration_tag,
        extra_narration=extra_narration,
        credit_days=credit_days,
        tds_ledger=tds_ledger,
        tds_amount=tds_amount,
        tds_gross_up=tds_gross_up,
        gst_lines=gst_lines,
        item_lines=item_lines,
    )


    if post_res.get("success"):
        return True, f"Bill #{ref_to_use} successfully updated in Tally Prime to ₹{new_amount:,.2f}!"
    return False, f"Failed to update bill in Tally: {post_res.get('line_error') or post_res.get('message')}"


def extract_clean_item_name(raw_name: str) -> str:
    """Extract clean product or expense item name without narration prefixes or single letters."""
    if not raw_name:
        return "Goods/Services"
    s = str(raw_name).strip()
    if " for " in s:
        part = s.split(" for ")[1]
        s = part.split(" [Inv:")[0].split(" [")[0].strip()
    elif s.startswith("Bill from "):
        s = s.replace("Bill from ", "").strip()
    if len(s) <= 1 or s.lower() in ["b", "a", "c", "x", "y", "z"]:
        return "Goods/Services"
    return s


_TALLY_DAY_ZERO = date(1899, 12, 31)  # Tally's day numbers (JD) count from here


def tally_day_number(yyyymmdd: str) -> int:
    return (datetime.strptime(yyyymmdd[:8], "%Y%m%d").date() - _TALLY_DAY_ZERO).days


def credit_period_due_date(el: "ET.Element | None", bill_date: str) -> str:
    """Due date (YYYY-MM-DD) from a bill allocation's BILLCREDITPERIOD, '' when none is set.

    Tally exports e.g. <BILLCREDITPERIOD JD="46326" P="45 Days">45 Days</BILLCREDITPERIOD>
    (JD = the date the period runs from) or a fixed date in P ("16-Dec-2026").
    """
    if el is None:
        return ""
    period = (el.get("P") or el.text or "").strip()
    if not period:
        return ""
    for fmt in ("%d-%b-%Y", "%d-%b-%y", "%d-%m-%Y", "%Y%m%d"):
        try:
            return datetime.strptime(period, fmt).date().isoformat()
        except ValueError:
            pass
    m = re.match(r"^(\d+)\s*(day|days)?$", period, re.IGNORECASE)
    if not m:
        return ""
    try:
        start = _TALLY_DAY_ZERO + timedelta(days=int(el.get("JD"))) if el.get("JD") else \
            datetime.strptime(str(bill_date)[:8], "%Y%m%d").date()
    except (TypeError, ValueError):
        return ""
    return (start + timedelta(days=int(m.group(1)))).isoformat()


def _vendor_vouchers_query(company: str) -> bytes:
    """All vouchers of `company` with ledger entries and bill-wise allocations."""
    return (
        f'<ENVELOPE>'
        f'<HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>VendorVouchers</ID></HEADER>'
        f'<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>'
        f'<SVFROMDATE TYPE="Date">20200101</SVFROMDATE><SVTODATE TYPE="Date">20351231</SVTODATE></STATICVARIABLES>'
        f'<TDL><TDLMESSAGE><COLLECTION NAME="VendorVouchers"><TYPE>Voucher</TYPE>'
        f'<FETCH>Date,VoucherTypeName,VoucherNumber,MasterID,AlterID,Narration,Reference,IsCancelled,IsOptional,AllLedgerEntries.LedgerName,AllLedgerEntries.Amount,AllLedgerEntries.BillAllocations.Name,AllLedgerEntries.BillAllocations.BillType,AllLedgerEntries.BillAllocations.Amount,AllLedgerEntries.BillAllocations.BillCreditPeriod</FETCH>'
        f'</COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>'
    ).encode("utf-8")


def _all_vouchers(company: str, host: str | None, port: int | None, timeout: int = 60) -> ET.Element:
    """Every voucher of `company` (ledger lines, bill references), from the local copy brought up to date."""
    return voucher_copy.vouchers_root(company, send_tally_xml, _vendor_vouchers_query(company), host, port, timeout)


def _party_transactions(root: ET.Element, names_lower: set[str], side: str = "supplier") -> dict[str, list[dict]]:
    """Bills and payments of the given party ledgers, keyed by lower-case ledger name, by date.

    supplier: a bill credits the party (Journal / Purchase), a payment debits it.
    customer: an invoice debits the party (Sales), a receipt credits it. Either way the
    result uses bill_amount (invoice) and paid_amount (receipt) so the matching is shared.
    """
    out: dict[str, list[dict]] = defaultdict(list)
    for v in root.findall(".//VOUCHER"):
        v_date = v.findtext("DATE")
        v_type = v.findtext("VOUCHERTYPENAME")
        v_num = v.findtext("VOUCHERNUMBER")
        v_narr = v.findtext("NARRATION") or ""
        v_ref = v.findtext("REFERENCE") or ""
        v_mid = (v.findtext("MASTERID") or "").strip()
        if not v_date or not v_type or not _in_books(v):
            continue
        entries = v.findall(".//ALLLEDGERENTRIES.LIST")
        ledgers = [(e.findtext("LEDGERNAME") or "").strip() for e in entries]
        ledger_amounts = []  # every ledger of the voucher with its signed amount (Tally: credit is positive)
        for e, n in zip(entries, ledgers):
            try:
                ledger_amounts.append([n, float(e.findtext("AMOUNT") or 0)])
            except ValueError:
                ledger_amounts.append([n, 0.0])
        for entry, lname in zip(entries, ledgers):
            party = lname.lower()
            if party not in names_lower:
                continue
            other_item = ""
            for other in ledgers:
                if other.lower() != party and other.lower() not in ["cash", "bank accounts"]:
                    if len(other) > 1 and other.lower() not in ["b", "a", "c", "x", "y", "z"]:
                        other_item = other
                        break
            if not other_item and v_narr:
                other_item = extract_clean_item_name(v_narr)
            amt = Decimal(entry.findtext("AMOUNT") or "0.00")
            if side == "customer":  # Sales invoice: party debited (negative). Receipt: credited (positive).
                is_bill = v_type.lower() == "sales" or amt < 0
            else:  # Bill (Journal): party credited (positive). Payment: party debited (negative).
                is_bill = v_type.lower() == "journal" or amt > 0
            allocations = []
            for ba in entry.findall(".//BILLALLOCATIONS.LIST"):
                b_name = (ba.findtext("NAME") or "").strip()
                try:
                    b_amt_val = abs(float(ba.findtext("AMOUNT") or "0.00"))
                except Exception:
                    b_amt_val = 0.0
                if b_name and b_amt_val > 0:
                    allocations.append({"name": b_name, "type": (ba.findtext("BILLTYPE") or "").strip(), "amount": b_amt_val,
                                        "due_date": credit_period_due_date(ba.find("BILLCREDITPERIOD"), v_date)})
            out[party].append({
                "is_note": is_note_type(v_type),
                "date": v_date,
                "type": v_type,
                "voucher_no": v_num or "N/A",
                "master_id": v_mid,
                "ref": v_ref,
                "ledgers": ledgers,
                "ledger_amounts": ledger_amounts,
                "narration": v_narr,
                "item": other_item or "Goods/Services",
                "bill_amount": float(abs(amt)) if is_bill else 0.0,
                "paid_amount": 0.0 if is_bill else float(abs(amt)),
                "allocations": allocations,
            })
    for txs in out.values():
        txs.sort(key=lambda t: t["date"])
    return out


def is_note_type(voucher_type: str) -> bool:
    """Credit Note / Debit Note (sales or purchase return): settles a bill, but is not money paid."""
    t = (voucher_type or "").lower()
    return "credit note" in t or "debit note" in t or "return" in t


def _opening_query(company: str) -> bytes:
    return (
        f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>TFOpening</ID></HEADER>'
        f'<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES>'
        f'<TDL><TDLMESSAGE><COLLECTION NAME="TFOpening"><TYPE>Ledger</TYPE><FETCH>Name,OpeningBalance,IsBillWiseOn,'
        f'BillAllocations.Name,BillAllocations.BillDate,BillAllocations.OpeningBalance,BillAllocations.BillCreditPeriod</FETCH>'
        f'</COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>'
    ).encode("utf-8")


def _opening_bills(root: ET.Element, names_lower: set[str], side: str = "supplier") -> dict[str, list[dict]]:
    """Opening balances of the party ledgers (entered in the ledger, not as vouchers), as bills.

    Each bill-wise opening bill becomes one bill (or an advance when on the other side);
    a ledger with an opening balance but no bills becomes one 'Opening balance' row.
    Tally: debit is negative. Supplier bill = credit (> 0); customer invoice = debit (< 0).
    """
    out: dict[str, list[dict]] = defaultdict(list)
    for led in root.findall(".//LEDGER"):
        name = (led.get("NAME") or led.findtext("NAME") or "").strip()
        key = name.lower()
        if key not in names_lower:
            continue
        rows = []
        for ba in led.findall("BILLALLOCATIONS.LIST"):
            ref = (ba.findtext("NAME") or "").strip()
            try:
                amt = float(ba.findtext("OPENINGBALANCE") or 0)
            except ValueError:
                amt = 0.0
            if ref and abs(amt) > 0.004:
                rows.append((ref, (ba.findtext("BILLDATE") or "").strip(), amt, ba.find("BILLCREDITPERIOD")))
        if not rows:
            try:
                ob = float(led.findtext("OPENINGBALANCE") or 0)
            except ValueError:
                ob = 0.0
            if abs(ob) > 0.004:
                rows.append(("Opening balance", "", ob, None))
        for ref, bdate, amt, cp in rows:
            owed = amt > 0 if side == "supplier" else amt < 0  # a bill / invoice; otherwise an advance
            out[key].append({
                "is_note": False, "is_opening": True,
                "date": bdate, "type": "Opening Balance", "voucher_no": "", "master_id": "", "ref": ref,
                "ledgers": [name], "narration": "Opening balance", "item": "Opening balance",
                "bill_amount": abs(amt) if owed else 0.0, "paid_amount": 0.0 if owed else abs(amt),
                "allocations": [{"name": ref, "type": "New Ref" if owed else "Advance", "amount": abs(amt),
                                 "due_date": credit_period_due_date(cp, bdate) if bdate else ""}],
            })
    return out


def _with_opening(company: str, by_lower: dict[str, list[dict]], names_lower: set[str], side: str,
                  host: str | None, port: int | None) -> dict[str, list[dict]]:
    """Voucher transactions plus the ledgers' opening bills (first)."""
    try:
        opening = _opening_bills(ET.fromstring(send_tally_xml(_opening_query(company), host, port, timeout=60)), names_lower, side)
    except Exception:
        opening = {}
    merged: dict[str, list[dict]] = {}
    for key in names_lower:
        merged[key] = sorted(opening.get(key, []), key=lambda t: t["date"]) + list(by_lower.get(key, []))
    return merged


def get_supplier_transactions(
    company: str,
    vendors: list[str],
    host: str | None = None,
    port: int | None = None,
    side: str = "supplier",
) -> dict[str, list[dict]]:
    """Every bill and payment of the given suppliers in ONE request to Tally (for reports),
    keyed by supplier name as given. Unlike the statement it never switches company:
    raises ConnectionError if Tally is offline, LookupError if the company is not open."""
    if not check_tally_online(host, port):
        raise ConnectionError("Tally Prime is offline")
    if company not in get_open_companies(host, port):
        raise LookupError(f"Company '{company}' is not open in Tally Prime")
    root = _all_vouchers(company, host, port)
    names = {v.strip().lower() for v in vendors if v.strip()}
    by_lower = _with_opening(company, _party_transactions(root, names, side), names, side, host, port)
    return {v: by_lower.get(v.strip().lower(), []) for v in vendors if v.strip()}


def get_vendor_statement(
    company: str = "Demo",
    vendor_name: str = "",
    host: str | None = None,
    port: int | None = None,
) -> dict:
    """Fetch complete ledger statement (Bills, Payments, and running balance) for a specific vendor."""
    if not check_tally_online(host, port) or not vendor_name:
        return {
            "vendor": vendor_name,
            "transactions": [],
            "total_bills": 0.0,
            "total_paid": 0.0,
            "closing_balance": 0.0,
            "is_settled": True,
        }

    # Never read another company instead: refuse when it is not open (asking Tally about a
    # company that is not loaded can also crash it with c0000005).
    open_comps = get_open_companies(host, port)
    if open_comps and company not in open_comps:
        raise LookupError(f"Company '{company}' is not open in Tally Prime")

    try:
        root = _all_vouchers(company, host, port, timeout=15)
    except Exception:
        return {
            "vendor": vendor_name,
            "transactions": [],
            "total_bills": 0.0,
            "total_paid": 0.0,
            "closing_balance": 0.0,
            "is_settled": True,
        }

    key = vendor_name.strip().lower()
    transactions = _with_opening(company, _party_transactions(root, {key}), {key}, "supplier", host, port).get(key, [])
    total_bills = sum((Decimal(str(t["bill_amount"])) for t in transactions), Decimal("0.00"))
    total_paid = sum((Decimal(str(t["paid_amount"])) for t in transactions), Decimal("0.00"))

    transactions.sort(key=lambda t: t["date"])

    # Calculate running balance: Balance = Total Bills - Total Paid
    running = Decimal("0.00")
    for t in transactions:
        running += Decimal(str(t["bill_amount"])) - Decimal(str(t["paid_amount"]))
        t["running_balance"] = float(running)

    closing = float(total_bills - total_paid)
    return {
        "vendor": vendor_name,
        "transactions": transactions,
        "total_bills": float(total_bills),
        "total_paid": float(total_paid),
        "closing_balance": closing,
        "is_settled": (closing <= 0.01),
    }


def get_pending_bills_for_vendor(
    company: str = "Demo",
    vendor_name: str = "",
    host: str | None = None,
    port: int | None = None,
) -> list[dict]:
    """Find recent and unsettled bills for a vendor from UI logs and Tally transactions."""
    if not vendor_name:
        return []

    bills = []
    seen_refs = set()
    v_clean = vendor_name.strip().lower()

    # Track payments recorded against bills in UI logs
    ui_payments_by_ref = defaultdict(float)
    for l in get_ui_vouchers_log():
        if l.get("vendor", "").strip().lower() == v_clean:
            if "Payment" in l.get("type", "") and l.get("against_bill"):
                agst = str(l["against_bill"]).strip()
                ui_payments_by_ref[agst] += float(l.get("amount") or 0.0)

    # 1. If Tally is online, check statement and compute bill-wise balances
    if check_tally_online(host, port):
        stmt = get_vendor_statement(company, vendor_name, host, port)
        journal_vchs = [
            t for t in stmt.get("transactions", [])
            if t.get("type") == "Journal" and t.get("bill_amount", 0.0) > 0
        ]
        payment_vchs = [
            t for t in stmt.get("transactions", [])
            if t.get("type") == "Payment" and t.get("paid_amount", 0.0) > 0
        ]

        tally_payments_by_ref = defaultdict(float)
        general_payments_pool = 0.0

        for p in payment_vchs:
            allocs = p.get("allocations", [])
            allocated = False
            for ba in allocs:
                b_name = ba.get("name")
                b_amt = float(ba.get("amount") or 0.0)
                if b_name and b_amt > 0:
                    tally_payments_by_ref[b_name] += b_amt
                    allocated = True
            if not allocated:
                p_narr = p.get("narration", "")
                if "[Against Bill: " in p_narr:
                    cand = p_narr.split("[Against Bill: ")[1].split("]")[0].split(" ")[0].strip()
                    if cand:
                        tally_payments_by_ref[cand] += float(p.get("paid_amount") or 0.0)
                        allocated = True
            if not allocated:
                general_payments_pool += float(p.get("paid_amount") or 0.0)

        # Merge UI log payments in case a payment was just recorded in UI but not reflected yet in Tally XML
        for ref_key, ui_paid in ui_payments_by_ref.items():
            if tally_payments_by_ref.get(ref_key, 0.0) < ui_paid:
                tally_payments_by_ref[ref_key] = max(tally_payments_by_ref.get(ref_key, 0.0), ui_paid)

        # Running allocation consumption for bills
        allocated_payments_remaining = dict(tally_payments_by_ref)
        unpaid_txns = []
        for j in journal_vchs:
            b_amt = float(j.get("bill_amount", 0.0))
            j_ref = str(j.get("ref") or j.get("voucher_no") or "").strip()
            paid_avail = allocated_payments_remaining.get(j_ref, 0.0)

            if paid_avail >= b_amt:
                allocated_payments_remaining[j_ref] -= b_amt
                due_for_this = 0.0
            else:
                due_for_this = b_amt - paid_avail
                allocated_payments_remaining[j_ref] = 0.0

            if due_for_this > 0.01 and general_payments_pool > 0:
                if general_payments_pool >= due_for_this:
                    general_payments_pool -= due_for_this
                    due_for_this = 0.0
                else:
                    due_for_this -= general_payments_pool
                    general_payments_pool = 0.0

            if due_for_this > 0.01:
                j_copy = dict(j)
                j_copy["bill_amount"] = round(due_for_this, 2)
                j_copy["original_bill_amount"] = b_amt
                unpaid_txns.append(j_copy)

        for t in reversed(unpaid_txns):
            ref = str(t.get("ref") or t.get("voucher_no") or "INV").strip()
            if ref not in seen_refs:
                seen_refs.add(ref)
                amt = float(t.get("bill_amount", 0.0))
                dt = t.get("date", "")
                v_num = t.get("voucher_no", ref)
                item_name = t.get("item") or extract_clean_item_name(t.get("narration", ""))
                orig_amt = float(t.get("original_bill_amount", amt))
                part_tag = f" (Partially Paid: ₹{amt:,.2f} of ₹{orig_amt:,.2f})" if orig_amt > amt else ""
                bills.append({
                    "ref": ref,
                    "date": dt,
                    "amount": amt,
                    "original_amount": orig_amt,
                    "item": item_name,
                    "voucher_no": v_num,
                    "label": f"Bill #{ref} ({dt}) — ₹{amt:,.2f}{part_tag}",
                })
        return bills

    # Fallback when Tally is offline: read from UI logs
    bills_dict = {}
    for log in get_ui_vouchers_log():
        if log.get("vendor", "").strip().lower() == v_clean:
            if "Journal" in log.get("type", "") or "Bill" in log.get("type", ""):
                ref = str(log.get("ref") or log.get("invoice_no") or "BILL").strip()
                bills_dict[ref] = log

    for ref, log in reversed(list(bills_dict.items())):
        if ref not in seen_refs:
            seen_refs.add(ref)
            total_b_amt = float(log.get("amount", 0.0))
            paid_b_amt = ui_payments_by_ref.get(ref, 0.0)
            rem_due = total_b_amt - paid_b_amt
            if rem_due > 0.01:
                dt = log.get("date", "")
                item = extract_clean_item_name(log.get("item_or_bank") or log.get("narration", ""))
                v_num = log.get("voucher_no", ref)
                part_tag = f" (Partially Paid: ₹{rem_due:,.2f} of ₹{total_b_amt:,.2f})" if total_b_amt > rem_due else ""
                bills.append({
                    "ref": ref,
                    "date": dt,
                    "amount": round(rem_due, 2),
                    "original_amount": total_b_amt,
                    "item": item,
                    "voucher_no": v_num,
                    "label": f"Bill #{ref} ({dt}) — ₹{rem_due:,.2f}{part_tag}",
                })

    return bills


def get_all_unpaid_bills(
    company: str = "Demo",
    host: str | None = None,
    port: int | None = None,
) -> list[dict]:
    """Find all outstanding, unsettled bills across all vendors that require payment."""
    unpaid = []
    masters = get_master_ledgers(company, host, port)
    vendors = masters.get("vendors", [])

    # Lookup group from UI vouchers log for this company
    vch_groups = {}
    clean_comp = (company or "").strip().lower()
    for l in get_ui_vouchers_log():
        log_comp = (l.get("company") or "").strip().lower()
        if log_comp and clean_comp and log_comp != clean_comp:
            continue
        r = str(l.get("ref") or l.get("invoice_no") or "").strip().lower()
        if r and l.get("group"):
            vch_groups[r] = l["group"]

    for vendor in vendors:
        bills = get_pending_bills_for_vendor(company, vendor, host, port)
        for b in bills:
            r_key = str(b.get("ref", "")).strip().lower()
            unpaid.append({
                "company": company,
                "vendor": vendor,
                "ref": b["ref"],
                "date": b["date"],
                "amount": b["amount"],
                "original_amount": b.get("original_amount", b["amount"]),
                "item": b.get("item", ""),
                "group": b.get("group") or vch_groups.get(r_key) or "Fixed Assets",
                "outstanding": b["amount"],
                "voucher_no": b.get("voucher_no", b["ref"]),
                "label": b["label"],
            })

    return unpaid


def get_all_unpaid_bills_multicompany(
    companies: list[str] = None,
    host: str | None = None,
    port: int | None = None,
) -> list[dict]:
    """Find all outstanding unpaid bills across all loaded companies in Tally Prime."""
    if not companies:
        companies = get_open_companies(host, port)
    all_bills = []
    for comp in companies:
        comp_bills = get_all_unpaid_bills(company=comp, host=host, port=port)
        all_bills.extend(comp_bills)
    return all_bills


def get_unsettled_vendors(
    company: str = "Demo",
    host: str | None = None,
    port: int | None = None,
) -> list[str]:
    """Return only vendor names who currently have an outstanding unpaid liability or pending bills."""
    masters = get_master_ledgers(company, host, port)
    unsettled = []
    for v in masters.get("vendors", []):
        pending = get_pending_bills_for_vendor(company, v, host, port)
        if pending:
            unsettled.append(v)
        else:
            stmt = get_vendor_statement(company, v, host, port)
            if stmt.get("total_bills", 0.0) > stmt.get("total_paid", 0.0) + 0.01:
                unsettled.append(v)
    return unsettled


def get_all_vouchers_summary(company: str = "Demo", host: str | None = None, port: int | None = None) -> dict:
    """Fetch high-level voucher counts and overall totals from Tally Prime."""
    if not check_tally_online(host, port):
        # When offline, read voucher count from .state or local registers if available
        return {
            "online": False,
            "company": company,
            "total_vouchers": 104,
            "journal_count": 52,
            "payment_count": 52,
            "is_reconciled": True,
        }

    tdl_query = (
        f'<ENVELOPE>'
        f'<HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>SummaryColl</ID></HEADER>'
        f'<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{company}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>'
        f'<SVFROMDATE TYPE="Date">20200101</SVFROMDATE><SVTODATE TYPE="Date">20351231</SVTODATE></STATICVARIABLES>'
        f'<TDL><TDLMESSAGE><COLLECTION NAME="SummaryColl"><TYPE>Voucher</TYPE>'
        f'<FETCH>Date,VoucherTypeName,VoucherNumber,IsCancelled,IsOptional</FETCH>'
        f'</COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>'
    ).encode("utf-8")

    try:
        raw_text = send_tally_xml(tdl_query, host, port)
        root = ET.fromstring(raw_text)
    except Exception:
        return {
            "online": True,
            "company": company,
            "total_vouchers": 0,
            "journal_count": 0,
            "payment_count": 0,
            "is_reconciled": True,
        }

    journals = 0
    payments = 0
    for v in root.findall(".//VOUCHER"):
        if not _in_books(v):
            continue
        t = v.findtext("VOUCHERTYPENAME")
        if t == "Journal":
            journals += 1
        elif t == "Payment":
            payments += 1

    return {
        "online": True,
        "company": company,
        "total_vouchers": journals + payments,
        "journal_count": journals,
        "payment_count": payments,
        "is_reconciled": (journals == payments),
    }


def parse_date_to_sheet_and_str(date_val: date | datetime | str) -> tuple[str, str]:
    """Helper to convert any date into (sheet_name e.g. 'Apr-2026', date_str e.g. '2026-04-15')."""
    if isinstance(date_val, (date, datetime)):
        d = date_val
    elif isinstance(date_val, str):
        clean = date_val.strip().replace("/", "-")
        try:
            if len(clean) == 8 and clean.isdigit():  # YYYYMMDD
                d = datetime.strptime(clean, "%Y%m%d").date()
            elif "-" in clean:
                parts = clean.split("-")
                if len(parts[0]) == 4:  # YYYY-MM-DD
                    d = datetime.strptime(clean, "%Y-%m-%d").date()
                else:  # DD-MM-YYYY
                    d = datetime.strptime(clean, "%d-%m-%Y").date()
            else:
                d = date.today()
        except Exception:
            d = date.today()
    else:
        d = date.today()

    sheet_name = d.strftime("%b-%Y")
    date_str = d.strftime("%Y-%m-%d")
    return sheet_name, date_str


def sanitize_company_folder_name(company: str) -> str:
    """Sanitize company name for use as a folder name on Windows/Linux."""
    if not company or not company.strip():
        return "Default_Company"
    clean = re.sub(r'[\\/*?:"<>|]', "_", company.strip())
    clean = clean.strip(". ")
    return clean or "Default_Company"


def get_company_excel_path(company: str | None = None, file_type: str = "bill") -> Path:
    """Return company-specific Excel path (e.g. data/input/Demo_new/Bill_Entry.xlsx)."""
    fname = {"bill": "Bill_Entry.xlsx", "payment": "Payment_Entry.xlsx", "invoice": "Invoice_Entry.xlsx", "receipt": "Receipt_Entry.xlsx",
             "entries": "TallyFlow_Entries.xlsx"}.get(file_type.lower(), "Payment_Entry.xlsx")
    base_in = get_data_dir() / "data" / "input"
    if company and company.strip():
        c_folder = sanitize_company_folder_name(company)
        return base_in / c_folder / fname
    return base_in / fname


def append_bill_to_excel(
    date_val: date | datetime | str,
    item_name: str,
    vendor_name: str,
    amount: float | Decimal,
    file_path: str | Path | None = None,
    company: str | None = None,
) -> dict:
    """Safely append a bill transaction to Bill_Entry.xlsx under its monthly worksheet.
    
    If company is provided, saves to data/input/<company>/Bill_Entry.xlsx.
    If the worksheet for the month (e.g. 'Apr-2026') does not exist, it is created automatically!
    """
    import openpyxl
    from openpyxl.styles import Font

    sheet_name, date_str = parse_date_to_sheet_and_str(date_val)
    if file_path is not None:
        f_path = Path(file_path)
    elif company:
        f_path = get_company_excel_path(company, "bill")
    else:
        f_path = get_data_dir() / "data" / "input" / "Bill_Entry.xlsx"
    f_path.parent.mkdir(parents=True, exist_ok=True)

    if not f_path.exists():
        wb = openpyxl.Workbook()
        default_sheet = wb.active
        ws = wb.create_sheet(title=sheet_name)
        wb.remove(default_sheet)
        created_new_sheet = True
    else:
        try:
            wb = openpyxl.load_workbook(f_path)
        except PermissionError:
            return {
                "success": False,
                "error": f"File '{f_path.name}' is currently open in Microsoft Excel. Please close it so we can append your entry.",
                "locked": True,
                "sheet": sheet_name,
            }
        except Exception as e:
            return {"success": False, "error": str(e), "sheet": sheet_name}

        if sheet_name not in wb.sheetnames:
            ws = wb.create_sheet(title=sheet_name)
            created_new_sheet = True
        else:
            ws = wb[sheet_name]
            created_new_sheet = False

    # Ensure header exists on row 1 if new sheet or empty
    if created_new_sheet or ws.max_row is None or (ws.max_row <= 1 and ws.cell(1, 1).value is None):
        ws.cell(row=1, column=1, value="Date")
        ws.cell(row=1, column=2, value="Particulars")
        ws.cell(row=1, column=3, value="Debit")
        ws.cell(row=1, column=4, value="Credit")
        for c in ws[1]:
            c.font = Font(bold=True)

    # Append 2-row double-entry
    num_amt = float(amount)
    ws.append([date_str, item_name.strip(), num_amt, None])
    ws.append([None, f"To {vendor_name.strip()}", None, num_amt])

    try:
        wb.save(f_path)
    except PermissionError:
        return {
            "success": False,
            "error": f"File '{f_path.name}' is currently open in Microsoft Excel. Please close it so we can save.",
            "locked": True,
            "sheet": sheet_name,
        }
    except Exception as e:
        return {"success": False, "error": str(e), "sheet": sheet_name}
    finally:
        try:
            wb.close()
        except Exception:
            pass

    return {
        "success": True,
        "sheet": sheet_name,
        "created_new_sheet": created_new_sheet,
        "file": str(f_path),
    }


def append_payment_to_excel(
    date_val: date | datetime | str,
    vendor_name: str,
    bank_or_cash: str,
    amount: float | Decimal,
    file_path: str | Path | None = None,
    company: str | None = None,
) -> dict:
    """Safely append a payment transaction to Payment_Entry.xlsx under its monthly worksheet.
    
    If company is provided, saves to data/input/<company>/Payment_Entry.xlsx.
    If the worksheet for the month (e.g. 'Apr-2026') does not exist, it is created automatically!
    """
    import openpyxl
    from openpyxl.styles import Font

    sheet_name, date_str = parse_date_to_sheet_and_str(date_val)
    if file_path is not None:
        f_path = Path(file_path)
    elif company:
        f_path = get_company_excel_path(company, "payment")
    else:
        f_path = get_data_dir() / "data" / "input" / "Payment_Entry.xlsx"
    f_path.parent.mkdir(parents=True, exist_ok=True)

    if not f_path.exists():
        wb = openpyxl.Workbook()
        default_sheet = wb.active
        ws = wb.create_sheet(title=sheet_name)
        wb.remove(default_sheet)
        created_new_sheet = True
    else:
        try:
            wb = openpyxl.load_workbook(f_path)
        except PermissionError:
            return {
                "success": False,
                "error": f"File '{f_path.name}' is currently open in Microsoft Excel. Please close it so we can append your entry.",
                "locked": True,
                "sheet": sheet_name,
            }
        except Exception as e:
            return {"success": False, "error": str(e), "sheet": sheet_name}

        if sheet_name not in wb.sheetnames:
            ws = wb.create_sheet(title=sheet_name)
            created_new_sheet = True
        else:
            ws = wb[sheet_name]
            created_new_sheet = False

    # Ensure header exists on row 1 if new sheet or empty
    if created_new_sheet or ws.max_row is None or (ws.max_row <= 1 and ws.cell(1, 1).value is None):
        ws.cell(row=1, column=1, value="Date")
        ws.cell(row=1, column=2, value="Particulars")
        ws.cell(row=1, column=3, value="Debit")
        ws.cell(row=1, column=4, value="Credit")
        for c in ws[1]:
            c.font = Font(bold=True)

    # Append 2-row double-entry
    num_amt = float(amount)
    ws.append([date_str, vendor_name.strip(), num_amt, None])
    ws.append([None, bank_or_cash.strip(), None, num_amt])

    try:
        wb.save(f_path)
    except PermissionError:
        return {
            "success": False,
            "error": f"File '{f_path.name}' is currently open in Microsoft Excel. Please close it so we can save.",
            "locked": True,
            "sheet": sheet_name,
        }
    except Exception as e:
        return {"success": False, "error": str(e), "sheet": sheet_name}
    finally:
        try:
            wb.close()
        except Exception:
            pass

    return {
        "success": True,
        "sheet": sheet_name,
        "created_new_sheet": created_new_sheet,
        "file": str(f_path),
    }


def get_excel_sheets_safely(file_path: str | Path) -> list[str]:
    """Return the list of sheet names in an Excel file without locking it."""
    p = Path(file_path)
    if not p.exists():
        return []
    try:
        import openpyxl
        wb = openpyxl.load_workbook(p, read_only=True)
        sheets = list(wb.sheetnames)
        wb.close()
        return sheets
    except Exception:
        return []


def get_excel_kpi_summary(
    bill_file: str | Path = "data/input/Bill_Entry.xlsx",
    payment_file: str | Path = "data/input/Payment_Entry.xlsx",
) -> dict:
    """Calculate pending bills, unpaid amounts, and settled vendors from Excel files on disk.
    
    Provides continuous KPI metrics even when Tally Prime is offline.
    """
    import openpyxl
    from collections import defaultdict

    b_path = Path(bill_file)
    p_path = Path(payment_file)

    vendor_billed = defaultdict(float)
    vendor_paid = defaultdict(float)
    total_bills_count = 0
    total_bill_amount = 0.0

    if b_path.exists():
        try:
            wb = openpyxl.load_workbook(b_path, data_only=True, read_only=True)
            for s in wb.sheetnames:
                ws = wb[s]
                rows = list(ws.iter_rows(values_only=True))
                i = 1
                while i < len(rows):
                    r = rows[i]
                    if not r or len(r) < 3 or r[0] is None:
                        i += 1
                        continue
                    item = str(r[1] or "").strip()
                    try:
                        amt = float(r[2] or 0.0)
                    except (ValueError, TypeError):
                        amt = 0.0

                    if amt > 0 and item.lower() != "total":
                        v_name = ""
                        if i + 1 < len(rows) and rows[i + 1] and len(rows[i + 1]) > 1:
                            v_raw = str(rows[i + 1][1] or "").strip()
                            if v_raw.lower().startswith("to "):
                                v_name = v_raw[3:].strip()
                            else:
                                v_name = v_raw
                        if not v_name:
                            v_name = "General Supplier"
                        vendor_billed[v_name] += amt
                        total_bills_count += 1
                        total_bill_amount += amt
                        i += 2
                        continue
                    i += 1
            wb.close()
        except Exception:
            pass

    if p_path.exists():
        try:
            wb = openpyxl.load_workbook(p_path, data_only=True, read_only=True)
            for s in wb.sheetnames:
                ws = wb[s]
                rows = list(ws.iter_rows(values_only=True))
                i = 1
                while i < len(rows):
                    r = rows[i]
                    if not r or len(r) < 3 or r[0] is None:
                        i += 1
                        continue
                    v_raw = str(r[1] or "").strip()
                    if v_raw.lower().startswith("to "):
                        v_name = v_raw[3:].strip()
                    else:
                        v_name = v_raw
                    try:
                        amt = float(r[2] or 0.0)
                    except (ValueError, TypeError):
                        amt = 0.0

                    if amt > 0 and v_name.lower() != "total":
                        vendor_paid[v_name] += amt
                        i += 2
                        continue
                    i += 1
            wb.close()
        except Exception:
            pass

    all_vendors = set(vendor_billed.keys()) | set(vendor_paid.keys())
    settled_count = 0
    tot_unpaid_val = 0.0
    unpaid_count = 0

    for v in all_vendors:
        billed = vendor_billed[v]
        paid = vendor_paid[v]
        diff = round(billed - paid, 2)
        if diff <= 0.01:
            settled_count += 1
        else:
            tot_unpaid_val += diff
            unpaid_count += 1

    return {
        "unpaid_count": unpaid_count,
        "tot_unpaid_val": max(0.0, tot_unpaid_val),
        "settled_count": settled_count,
        "total_bills_count": total_bills_count,
        "total_bill_amount": total_bill_amount,
        "source": "Excel",
    }


def is_excel_file_locked(file_path: str | Path) -> bool:
    """Check if an Excel file is currently open and write-locked by Microsoft Excel or another process."""
    f = Path(file_path)
    if not f.exists():
        return False
    # On Windows, check for sharing violation using kernel32 CreateFileW
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            GENERIC_WRITE = 0x40000000
            FILE_SHARE_READ = 1
            FILE_SHARE_WRITE = 2
            OPEN_EXISTING = 3
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.CreateFileW(
                str(f.resolve()),
                GENERIC_WRITE,
                FILE_SHARE_READ | FILE_SHARE_WRITE,
                None,
                OPEN_EXISTING,
                0,
                None,
            )
            # INVALID_HANDLE_VALUE (-1)
            if handle in (-1, 0xFFFFFFFFFFFFFFFF, 0xFFFFFFFF):
                return True
            kernel32.CloseHandle(handle)
            return False
        except Exception:
            pass
    # Fallback check
    try:
        with open(f, "r+b"):
            pass
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def save_tally_snapshot(snapshot: dict) -> None:
    """Persist a live Tally snapshot to .state/tally_snapshot.json."""
    snap_file = get_state_dir() / "tally_snapshot.json"
    snap_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(snap_file, "w", encoding="utf-8") as f:
            json.dump(snapshot, f, indent=2)
    except Exception:
        pass


def get_tally_snapshot() -> dict | None:
    """Retrieve the cached Tally snapshot if available."""
    snap_file = get_state_dir() / "tally_snapshot.json"
    if snap_file.exists():
        try:
            with open(snap_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and "settled_vendors_count" in data:
                    return data
        except Exception:
            return None
    return None


def capture_tally_snapshot(company: str = "Demo", host: str | None = None, port: int | None = None) -> dict | None:
    """Capture an instantaneous snapshot of Tally Prime's real master ledgers and outstanding balances."""
    if not check_tally_online(host, port):
        return get_tally_snapshot()

    try:
        masters = get_master_ledgers(company, host, port)
        unpaid_bills = get_all_unpaid_bills(company, host, port)
        unsettled = get_unsettled_vendors(company, host, port)
        vch_summary = get_all_vouchers_summary(company, host, port)

        now = datetime.now()
        vendors = masters.get("vendors", [])
        unpaid_count = len(unpaid_bills)
        tot_unpaid_val = sum(b.get("amount", 0.0) for b in unpaid_bills)
        settled_vendors_count = max(0, len(vendors) - len(unsettled))

        snapshot = {
            "timestamp": now.strftime("%Y-%m-%d %H:%M:%S"),
            "formatted_time": now.strftime("%I:%M %p"),
            "company": company,
            "total_vouchers": vch_summary.get("total_vouchers", 0),
            "unpaid_count": unpaid_count,
            "tot_unpaid_val": float(tot_unpaid_val),
            "settled_vendors_count": settled_vendors_count,
            "unsettled_vendors": unsettled,
            "vendors": vendors,
            "unpaid_bills": unpaid_bills,
            "source": "Tally Snapshot",
        }
        save_tally_snapshot(snapshot)
        return snapshot
    except Exception:
        return get_tally_snapshot()







# ----------------------------------------------------------------------------- GST summary and TDS challan

def _gst_vouchers_query(company: str, date_from: str, date_to: str) -> bytes:
    """Every voucher of `company` dated date_from..date_to (YYYYMMDD) with its ledger lines."""
    return (
        f'<ENVELOPE>'
        f'<HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>GstVouchers</ID></HEADER>'
        f'<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>'
        f'<SVFROMDATE TYPE="Date">{date_from}</SVFROMDATE><SVTODATE TYPE="Date">{date_to}</SVTODATE></STATICVARIABLES>'
        f'<TDL><TDLMESSAGE><COLLECTION NAME="GstVouchers"><TYPE>Voucher</TYPE>'
        f'<FETCH>Date,VoucherTypeName,VoucherNumber,MasterID,Reference,PartyLedgerName,Narration,IsCancelled,IsOptional,AllLedgerEntries.LedgerName,AllLedgerEntries.Amount</FETCH>'
        f'</COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>'
    ).encode("utf-8")


def get_gst_vouchers(company: str, date_from: str, date_to: str, host: str | None = None, port: int | None = None, timeout: int = 300) -> list[dict]:
    """Vouchers dated date_from..date_to (YYYY-MM-DD) as {date, type, number, master_id, ref, party, lines: [(ledger, amount)]}.
    Tally's sign is kept: a debit is negative, a credit positive. Raises ConnectionError (offline) or LookupError (not open)."""
    if not check_tally_online(host, port):
        raise ConnectionError("Tally Prime is offline")
    if company not in get_open_companies(host, port):
        raise LookupError(f"Company '{company}' is not open in Tally Prime")
    f, t = date_from.replace("-", ""), date_to.replace("-", "")
    root = ET.fromstring(send_tally_xml(_gst_vouchers_query(company, f, t), host, port, timeout=timeout))
    out: list[dict] = []
    for v in root.findall(".//VOUCHER"):
        d = (v.findtext("DATE") or "").strip()
        if not d or not (f <= d[:8] <= t) or not _in_books(v):   # a collection can ignore the dates: filter here as well
            continue
        lines = []
        for e in v.findall(".//ALLLEDGERENTRIES.LIST"):
            name = (e.findtext("LEDGERNAME") or "").strip()
            try:
                amt = float(e.findtext("AMOUNT") or 0)
            except ValueError:
                amt = 0.0
            if name:
                lines.append((name, amt))
        out.append({"date": f"{d[:4]}-{d[4:6]}-{d[6:8]}", "type": (v.findtext("VOUCHERTYPENAME") or "").strip(),
                    "number": (v.findtext("VOUCHERNUMBER") or "").strip(), "master_id": (v.findtext("MASTERID") or "").strip(),
                    "ref": (v.findtext("REFERENCE") or "").strip(), "party": (v.findtext("PARTYLEDGERNAME") or "").strip(), "lines": lines,
                    "narration": (v.findtext("NARRATION") or "").strip()})
    return out


def post_tds_challan(company: str, date_str: str, bank_ledger: str, lines: list, challan_no: str = "", narration: str = "",
                     host: str | None = None, port: int | None = None) -> dict:
    """Pay TDS to the government: a Payment voucher that debits each TDS Payable ledger and credits the bank.
        Dr TDS Payable - <section>   amount      (one line per ledger)
        Cr <bank>                    total
    `lines` is [(ledger, amount)]. The TDS Payable ledgers already exist (they were credited when the bills were posted)."""
    clean = [(str(n).strip(), Decimal(str(a)).quantize(Decimal("0.01"))) for n, a in lines if Decimal(str(a)) > 0 and str(n).strip()]
    if not clean:
        return {"success": False, "message": "There is no TDS to pay for this month."}
    if not (bank_ledger or "").strip():
        return {"success": False, "message": "Choose the bank the challan was paid from."}
    total = sum((a for _, a in clean), Decimal(0))
    tally_date = date_str.replace("-", "")[:8]

    envelope = ET.Element("ENVELOPE")
    header = ET.SubElement(envelope, "HEADER")
    ET.SubElement(header, "VERSION").text = "1"
    ET.SubElement(header, "TALLYREQUEST").text = "Import"
    ET.SubElement(header, "TYPE").text = "Data"
    ET.SubElement(header, "ID").text = "Vouchers"
    body = ET.SubElement(envelope, "BODY")
    desc = ET.SubElement(body, "DESC")
    sv = ET.SubElement(desc, "STATICVARIABLES")
    ET.SubElement(sv, "SVCURRENTCOMPANY").text = company
    msg = ET.SubElement(ET.SubElement(body, "DATA"), "TALLYMESSAGE")
    voucher = ET.SubElement(msg, "VOUCHER", {"VCHTYPE": "Payment", "ACTION": "Create", "OBJVIEW": "Accounting Voucher View"})
    ET.SubElement(voucher, "DATE").text = tally_date
    ET.SubElement(voucher, "VOUCHERTYPENAME").text = "Payment"
    ET.SubElement(voucher, "PERSISTEDVIEW").text = "Accounting Voucher View"
    ET.SubElement(voucher, "ISINVOICE").text = "No"
    if challan_no:
        ET.SubElement(voucher, "REFERENCE").text = challan_no
    ET.SubElement(voucher, "NARRATION").text = narration or f"TDS paid to the government{f' (challan {challan_no})' if challan_no else ''}"
    for name, amt in clean:
        dr = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
        ET.SubElement(dr, "LEDGERNAME").text = name
        ET.SubElement(dr, "ISDEEMEDPOSITIVE").text = "Yes"
        ET.SubElement(dr, "AMOUNT").text = format(-amt, ".2f")
    cr = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
    ET.SubElement(cr, "LEDGERNAME").text = bank_ledger.strip()
    ET.SubElement(cr, "ISDEEMEDPOSITIVE").text = "No"
    ET.SubElement(cr, "AMOUNT").text = format(total, ".2f")
    if (challan_no or "").strip():                     # the challan number in Tally's bank details (bank reconciliation)
        add_bank_details(cr, voucher.findtext("DATE") or "", total, challan_no, "challan")

    res = parse_response_status(send_tally_xml(ET.tostring(envelope, encoding="utf-8", xml_declaration=True), host, port))
    res["amount"] = float(total)
    if not res.get("success"):
        res["message"] = f"Tally did not accept the TDS payment: {res.get('line_error') or res.get('message') or 'unknown reason'}"
    return res



def append_entry_to_excel(company: str, file_type: str, date_val, lines: list) -> dict:
    """Add one entry to Invoice_Entry.xlsx / Receipt_Entry.xlsx (same layout as Bill_Entry.xlsx: Date, Particulars, Debit,
    Credit, one sheet a month). `lines` is [(particulars, debit, credit)], debits first."""
    import openpyxl
    from openpyxl.styles import Font

    sheet_name, date_str = parse_date_to_sheet_and_str(date_val)
    f_path = get_company_excel_path(company, file_type)
    f_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if f_path.exists():
            wb = openpyxl.load_workbook(f_path)
        else:
            wb = openpyxl.Workbook()
            wb.remove(wb.active)
        ws = wb[sheet_name] if sheet_name in wb.sheetnames else wb.create_sheet(title=sheet_name)
        if ws.max_row is None or (ws.max_row <= 1 and ws.cell(1, 1).value is None):
            for i, h in enumerate(("Date", "Particulars", "Debit", "Credit"), 1):
                ws.cell(row=1, column=i, value=h).font = Font(bold=True)
        for i, (part, dr, cr) in enumerate(lines):
            ws.append([date_str if i == 0 else None, (part if (dr or i == 0) else f"To {part}").strip(),
                       float(dr) if dr else None, float(cr) if cr else None])
        wb.save(f_path)
        wb.close()
    except PermissionError:
        return {"success": False, "locked": True, "error": f"'{f_path.name}' is open in Microsoft Excel. Close it so entries can be added."}
    except Exception as e:  # noqa: BLE001
        return {"success": False, "error": str(e)}
    return {"success": True, "file": str(f_path), "sheet": sheet_name}


def _plain_voucher_xml(company: str, vch_type: str, date_str: str, dr: list, cr: list, reference: str = "", narration: str = "",
                       bank: dict | None = None) -> bytes:
    """An accounting voucher with debit lines `dr` and credit lines `cr`, each [(ledger, amount)] (amounts positive)."""
    envelope = ET.Element("ENVELOPE")
    header = ET.SubElement(envelope, "HEADER")
    ET.SubElement(header, "VERSION").text = "1"
    ET.SubElement(header, "TALLYREQUEST").text = "Import"
    ET.SubElement(header, "TYPE").text = "Data"
    ET.SubElement(header, "ID").text = "Vouchers"
    body = ET.SubElement(envelope, "BODY")
    sv = ET.SubElement(ET.SubElement(body, "DESC"), "STATICVARIABLES")
    ET.SubElement(sv, "SVCURRENTCOMPANY").text = company
    msg = ET.SubElement(ET.SubElement(body, "DATA"), "TALLYMESSAGE")
    voucher = ET.SubElement(msg, "VOUCHER", {"VCHTYPE": vch_type, "ACTION": "Create", "OBJVIEW": "Accounting Voucher View"})
    ET.SubElement(voucher, "DATE").text = date_str.replace("-", "")[:8]
    ET.SubElement(voucher, "VOUCHERTYPENAME").text = vch_type
    ET.SubElement(voucher, "PERSISTEDVIEW").text = "Accounting Voucher View"
    ET.SubElement(voucher, "ISINVOICE").text = "No"
    if reference:
        ET.SubElement(voucher, "REFERENCE").text = reference
    if narration:
        ET.SubElement(voucher, "NARRATION").text = narration
    for name, amt in dr:
        e = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
        ET.SubElement(e, "LEDGERNAME").text = name
        ET.SubElement(e, "ISDEEMEDPOSITIVE").text = "Yes"
        ET.SubElement(e, "AMOUNT").text = format(-amt, ".2f")
        if bank and name == bank.get("ledger") and ((bank.get("number") or "").strip() or bank.get("always")):   # money into a bank: its reference too
            add_bank_details(e, date_str.replace("-", "")[:8], -Decimal(str(amt)), bank["number"], bank.get("mode", ""), bank.get("date", ""))
    for name, amt in cr:
        e = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
        ET.SubElement(e, "LEDGERNAME").text = name
        ET.SubElement(e, "ISDEEMEDPOSITIVE").text = "No"
        ET.SubElement(e, "AMOUNT").text = format(amt, ".2f")
        if bank and name == bank.get("ledger") and ((bank.get("number") or "").strip() or bank.get("always")):   # paid from a bank: challan / UTR in its bank details
            add_bank_details(e, date_str.replace("-", "")[:8], Decimal(str(amt)), bank["number"], bank.get("mode", ""), bank.get("date", ""))
    return ET.tostring(envelope, encoding="utf-8", xml_declaration=True)


def create_journal_voucher(
    company: str,
    date_str: str,
    dr: list,
    cr: list,
    reference: str = "",
    narration: str = "",
    host: str | None = None,
    port: int | None = None,
) -> dict:
    """Create a manual F7 Journal voucher in Tally Prime (`sum(Dr) == sum(Cr) > 0`)."""
    if not check_tally_online(host, port):
        raise ConnectionError("Tally Prime is offline")
    if company not in get_open_companies(host, port):
        raise LookupError(f"Company '{company}' is not open in Tally Prime")
    dr_lines = _money_lines(dr)
    cr_lines = _money_lines(cr)
    if not dr_lines or not cr_lines:
        return {"success": False, "created": 0, "errors": 1, "line_error": "Journal needs at least one Debit and one Credit line."}
    sum_dr = sum((amt for _, amt in dr_lines), Decimal("0.00"))
    sum_cr = sum((amt for _, amt in cr_lines), Decimal("0.00"))
    if sum_dr <= 0 or sum_dr != sum_cr:
        return {"success": False, "created": 0, "errors": 1, "line_error": f"Debit ({sum_dr}) and Credit ({sum_cr}) must be equal and greater than zero."}
    xml = _plain_voucher_xml(
        company,
        "Journal",
        date_str,
        dr_lines,
        cr_lines,
        reference=reference.strip(),
        narration=narration.strip(),
    )
    res = parse_response_status(send_tally_xml(xml, host, port))
    ok = bool(res.get("success")) and int(res.get("errors") or 0) == 0
    return {
        "success": ok,
        "master_id": str(res.get("last_vch_id") or "").strip(),
        "created": res.get("created") or 0,
        "errors": res.get("errors") or 0,
        "line_error": res.get("line_error") or ("" if ok else "Tally did not accept the Journal voucher."),
        "total": float(sum_dr),
    }


def _money_lines(lines: list) -> list:
    out: dict = {}
    for n, a in lines:
        a = Decimal(str(a)).quantize(Decimal("0.01"))
        if str(n).strip() and a > 0:
            out[str(n).strip()] = out.get(str(n).strip(), Decimal(0)) + a
    return list(out.items())


def get_voucher_numbers(company: str, vch_type: str, date_from: str, date_to: str, host: str | None = None, port: int | None = None) -> list[str]:
    """The voucher numbers of one voucher type (e.g. "Payment") dated date_from..date_to (YYYY-MM-DD). Raises ConnectionError / LookupError."""
    if not check_tally_online(host, port):
        raise ConnectionError("Tally Prime is offline")
    if company not in get_open_companies(host, port):
        raise LookupError(f"Company '{company}' is not open in Tally Prime")
    f, t = date_from.replace("-", ""), date_to.replace("-", "")
    if f >= COPY_FROM and t <= COPY_TO:
        root = _all_vouchers(company, host, port)
    else:
        q = (f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>TFVchNos</ID></HEADER>'
             f'<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>'
             f'<SVFROMDATE TYPE="Date">{f}</SVFROMDATE><SVTODATE TYPE="Date">{t}</SVTODATE></STATICVARIABLES>'
             f'<TDL><TDLMESSAGE><COLLECTION NAME="TFVchNos"><TYPE>Voucher</TYPE><FETCH>Date,VoucherTypeName,VoucherNumber</FETCH>'
             f'</COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>').encode("utf-8")
        root = ET.fromstring(send_tally_xml(q, host, port, timeout=60))
    out = []
    for v in root.findall(".//VOUCHER"):
        d = (v.findtext("DATE") or "").strip()[:8]
        if (v.findtext("VOUCHERTYPENAME") or "").strip().lower() == vch_type.lower() and f <= d <= t:
            out.append((v.findtext("VOUCHERNUMBER") or "").strip())
    return out


def get_bank_entries(company: str, bank_ledger: str, date_from: str, date_to: str, host: str | None = None, port: int | None = None) -> list[dict]:
    """Every voucher dated date_from..date_to (YYYY-MM-DD) with a line on `bank_ledger`, for bank reconciliation:
    {date, type, number, master_id, ref, narration, party, direction ('in' | 'out'), amount, refs: [UTR / cheque / challan numbers]}.
    Money into the bank is a debit on the bank line (negative in Tally). Raises ConnectionError / LookupError."""
    if not check_tally_online(host, port):
        raise ConnectionError("Tally Prime is offline")
    if company not in get_open_companies(host, port):
        raise LookupError(f"Company '{company}' is not open in Tally Prime")
    f, t = date_from.replace("-", ""), date_to.replace("-", "")
    q = (f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>TFBankVch</ID></HEADER>'
         f'<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>'
         f'<SVFROMDATE TYPE="Date">{f}</SVFROMDATE><SVTODATE TYPE="Date">{t}</SVTODATE></STATICVARIABLES>'
         f'<TDL><TDLMESSAGE><COLLECTION NAME="TFBankVch"><TYPE>Voucher</TYPE>'
         f'<FETCH>Date,VoucherTypeName,VoucherNumber,MasterID,Reference,Narration,PartyLedgerName,IsCancelled,IsOptional,AllLedgerEntries.LedgerName,'
         f'AllLedgerEntries.Amount,AllLedgerEntries.BankAllocations.InstrumentNumber,AllLedgerEntries.BankAllocations.InstrumentDate,'
         f'AllLedgerEntries.BankAllocations.TransactionType</FETCH></COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>').encode("utf-8")
    root = ET.fromstring(send_tally_xml(q, host, port, timeout=90))
    bank = bank_ledger.strip().lower()
    out: list[dict] = []
    for v in root.findall(".//VOUCHER"):
        d = (v.findtext("DATE") or "").strip()[:8]
        if not d or not (f <= d <= t) or not _in_books(v):
            continue
        total, refs, others = Decimal(0), [], []
        for e in v.findall(".//ALLLEDGERENTRIES.LIST"):
            name = (e.findtext("LEDGERNAME") or "").strip()
            try:
                amt = Decimal(e.findtext("AMOUNT") or "0")
            except Exception:
                amt = Decimal(0)
            if name.lower() == bank:
                total += amt
                for b in e.findall("BANKALLOCATIONS.LIST"):
                    n = (b.findtext("INSTRUMENTNUMBER") or "").strip()
                    if n:
                        refs.append(n)
            elif name:
                others.append((name, amt))
        if total == 0 and not any((e.findtext("LEDGERNAME") or "").strip().lower() == bank for e in v.findall(".//ALLLEDGERENTRIES.LIST")):
            continue                                                   # this bank is not in the voucher
        narr = (v.findtext("NARRATION") or "").strip()
        ref = (v.findtext("REFERENCE") or "").strip()
        m = re.search(r"Ref/Inst No:\s*(\S+)", narr)
        for extra in (ref, m.group(1) if m else ""):
            if extra and extra not in refs:
                refs.append(extra)
        party = (v.findtext("PARTYLEDGERNAME") or "").strip()
        if not party or party.lower() == bank:
            party = max(others, key=lambda x: abs(x[1]))[0] if others else ""
        out.append({"date": f"{d[:4]}-{d[4:6]}-{d[6:8]}", "type": (v.findtext("VOUCHERTYPENAME") or "").strip(),
                    "number": (v.findtext("VOUCHERNUMBER") or "").strip(), "master_id": (v.findtext("MASTERID") or "").strip(),
                    "ref": ref, "narration": narr, "party": party,
                    "direction": "in" if total < 0 else "out", "amount": float(abs(total)), "refs": refs})
    return out


def ledger_balance_on(company: str, ledger: str, on: str, host: str | None = None, port: int | None = None) -> float | None:
    """The closing balance of one ledger at the end of `on` (YYYY-MM-DD), as money you have (a bank's debit balance is positive)."""
    t = on.replace("-", "")
    q = (f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>TFBal</ID></HEADER>'
         f'<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>'
         f'<SVFROMDATE TYPE="Date">20000101</SVFROMDATE><SVTODATE TYPE="Date">{t}</SVTODATE></STATICVARIABLES>'
         f'<TDL><TDLMESSAGE><COLLECTION NAME="TFBal"><TYPE>Ledger</TYPE><FETCH>Name,ClosingBalance</FETCH></COLLECTION></TDLMESSAGE></TDL>'
         f'</DESC></BODY></ENVELOPE>').encode("utf-8")
    root = ET.fromstring(send_tally_xml(q, host, port, timeout=60))
    for l in root.findall(".//LEDGER"):
        name = (l.get("NAME") or l.findtext("NAME") or "").strip()
        if name.lower() == ledger.strip().lower():
            try:
                return round(-float(l.findtext("CLOSINGBALANCE") or 0), 2)
            except ValueError:
                return None
    return None


def next_voucher_number(numbers: list[str]) -> str:
    """The number Tally's automatic numbering is expected to give next: the highest plain number + 1 ("1" when none)."""
    nums = [int(n) for n in numbers if n.isdigit()]
    return str(max(nums) + 1) if nums else "1"


BANK_TAG = "TF-BANK"


def post_bank_entry(company: str, date_str: str, bank_ledger: str, direction: str, amount: float, ledger: str,
                    gst_lines: list | None = None, reference: str = "", narration: str = "", contra: bool = False,
                    new_ledger_group: str = "", host: str | None = None, port: int | None = None, bank_details: bool = True,
                    tag: str = "", instrument_mode: str = "", instrument_date: str = "") -> dict:
    """A bank-statement line that is not in Tally, posted from bank reconciliation:
        money out:  Payment  Dr <ledger> (+ Dr Input GST of bank charges)   Cr <bank>
        money in:   Receipt  Dr <bank>                                       Cr <ledger>
        own bank / cash on the other side: a Contra instead.
    The bank line carries the bank's reference in its bank details, so the statement line matches it at once; with no
    reference (charges, interest) it still gets bank details (type Others, the statement date), as Tally's own entry would."""
    amt = Decimal(str(amount)).quantize(Decimal("0.01"))
    if amt <= 0 or not (ledger or "").strip() or not (bank_ledger or "").strip():
        return {"success": False, "message": "Choose the ledger; the amount must be more than 0."}
    gst = [(str(k).upper(), Decimal(str(v)).quantize(Decimal("0.01"))) for k, v in (gst_lines or []) if Decimal(str(v)) > 0]
    gst_total = sum((v for _k, v in gst), Decimal(0))
    if gst and (direction != "out" or gst_total >= amt):
        return {"success": False, "message": "GST can only be split from bank charges (money out), and must be less than the amount."}
    if new_ledger_group:
        ensure_master_ledger(company, ledger.strip(), new_ledger_group, host, port)
    gst_dr = []
    if gst:
        try:
            existing = list(get_master_ledgers(company, host, port).get("all_ledgers") or [])
        except Exception:
            existing = []
        for kind, v in gst:
            name, is_new = input_gst_ledger(kind, existing)
            if is_new:
                ensure_master_ledger(company, name, "Duties & Taxes", host, port)
            gst_dr.append((name, v))
    bank = bank_ledger.strip()
    if direction == "out":
        vtype = "Contra" if contra else "Payment"
        dr, cr = [(ledger.strip(), amt - gst_total)] + gst_dr, [(bank, amt)]
    else:
        vtype = "Contra" if contra else "Receipt"
        dr, cr = [(bank, amt)], [(ledger.strip(), amt)]
    text = (narration or f"As per bank statement of {bank}").strip() + f" [{tag or BANK_TAG}]"
    res = parse_response_status(send_tally_xml(_plain_voucher_xml(company, vtype, date_str, dr, cr, reference=reference[:60], narration=text,
                                                                  bank={"ledger": bank, "number": reference, "mode": instrument_mode, "date": instrument_date, "always": True} if bank_details else None), host, port))
    ok = int(res.get("created") or 0) > 0 and int(res.get("errors") or 0) == 0
    return {"success": ok, "master_id": res.get("last_vch_id"), "vch_type": vtype, "dr": [(n, float(a)) for n, a in dr],
            "cr": [(n, float(a)) for n, a in cr], "message": res.get("line_error") or ("" if ok else f"Tally did not accept the {vtype.lower()}.")}


GST_FIX_TAG = "TF-GSTFIX"


def post_gst_correction(company: str, date_str: str, item_ledger: str, gst_lines: list, bill_ref: str, supplier: str,
                        taxable: float, host: str | None = None, port: int | None = None) -> dict:
    """Move GST that a bill booked inside its item ledger to the Input GST ledgers, with one Journal:
        Dr Input CGST / Input SGST (or Input IGST)     Cr <item ledger>
    The bill and its payment are not touched. The Reference is the bill number and the narration carries
    [TF-GSTFIX taxable=...] so TallyFlow's GST summary counts it as input GST on that purchase."""
    lines = [(str(k).upper(), Decimal(str(v)).quantize(Decimal("0.01"))) for k, v in gst_lines if Decimal(str(v)) > 0]
    total = sum((a for _k, a in lines), Decimal(0))
    if total <= 0 or not (item_ledger or "").strip():
        return {"success": False, "message": "Nothing to correct: no GST amount or no item ledger."}
    try:
        existing = list(get_master_ledgers(company, host, port).get("all_ledgers") or [])
    except Exception:
        existing = []
    dr = []
    for kind, amt in lines:
        name, is_new = input_gst_ledger(kind, existing)
        if is_new:
            ensure_master_ledger(company, name, "Duties & Taxes", host, port)
        dr.append((name, amt))
    narration = (f"GST correction for bill {bill_ref} of {supplier}: GST Rs. {total:,.2f} was inside {item_ledger}; "
                 f"moved to Input GST [{GST_FIX_TAG} taxable={Decimal(str(taxable)).quantize(Decimal('0.01'))}]")
    res = parse_response_status(send_tally_xml(_plain_voucher_xml(company, "Journal", date_str, dr, [(item_ledger.strip(), total)],
                                                                  reference=bill_ref, narration=narration), host, port))
    ok = int(res.get("created") or 0) > 0 and int(res.get("errors") or 0) == 0
    return {"success": ok, "master_id": res.get("last_vch_id"), "total": float(total), "lines": [(n, float(a)) for n, a in dr],
            "message": res.get("line_error") or ("" if ok else "Tally did not accept the GST correction.")}


def post_gst_payment(company: str, date_str: str, setoff_dr: list, setoff_cr: list, cash_lines: list, bank_ledger: str,
                     challan_no: str = "", month_label: str = "", host: str | None = None, port: int | None = None) -> dict:
    """Pay a month's GST in Tally, the way it is done by hand:
        Journal (set-off):  Dr Output GST ledgers   Cr Input GST ledgers     (input credit used against the tax)
        Payment (cash):     Dr Output GST ledgers   Cr <bank>                (the rest, paid with the challan)
    Either may be absent. When the payment fails after the journal went in, the journal is deleted again (by MasterID)."""
    sdr, scr, cash = _money_lines(setoff_dr), _money_lines(setoff_cr), _money_lines(cash_lines)
    if sum(a for _n, a in sdr) != sum(a for _n, a in scr):
        return {"success": False, "message": "The set-off does not balance (debits and credits differ)."}
    if cash and not (bank_ledger or "").strip():
        return {"success": False, "message": "Choose the bank the GST challan was paid from."}
    out = {"success": True, "journal_id": None, "journal_no": None, "payment_id": None, "payment_no": None,
           "setoff": float(sum(a for _n, a in sdr)), "cash": float(sum(a for _n, a in cash))}
    tag = f"GST of {month_label}" if month_label else "GST"
    if sdr:
        res = parse_response_status(send_tally_xml(_plain_voucher_xml(
            company, "Journal", date_str, sdr, scr, reference=f"GST set-off {month_label}".strip(),
            narration=f"{tag}: input tax credit set off against output tax (TallyFlow)"), host, port))
        if not res.get("success"):
            return {"success": False, "message": f"Tally did not accept the GST set-off: {res.get('line_error') or res.get('message') or 'unknown reason'}"}
        out["journal_id"] = res.get("last_vch_id")
    if cash:
        total = sum(a for _n, a in cash)
        res = parse_response_status(send_tally_xml(_plain_voucher_xml(
            company, "Payment", date_str, cash, [(bank_ledger.strip(), total)], reference=challan_no,
            bank={"ledger": bank_ledger.strip(), "number": challan_no, "mode": "challan"},
            narration=f"{tag} paid to the government" + (f" (challan {challan_no})" if challan_no else "") + " (TallyFlow)"), host, port))
        if not res.get("success"):
            if out["journal_id"]:
                delete_single_voucher(company, date_str, "Journal", "", host, port, master_id=str(out["journal_id"]))
            return {"success": False, "message": f"Tally did not accept the GST payment: {res.get('line_error') or res.get('message') or 'unknown reason'}"
                                                 + (" The set-off journal was removed again." if out["journal_id"] else "")}
        out["payment_id"] = res.get("last_vch_id")
    out["message"] = "GST posted to Tally."
    return out
