"""GST numbers of vendors and customers: checked, kept on the Tally ledger, shown in the GST summary. Tally is faked."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest

from backend.app.services import gst_summary as gs, gstin, tally_gateway
from src import tally_service as ts

CO = "QA_Company_A"
GOOD = "27AAPFU0939F1ZV"


@pytest.mark.parametrize("typed", [GOOD, "27aapfu0939f1zv", " 27AAPFU 0939F1ZV "])
def test_a_good_number_is_tidied(typed):
    assert gstin.clean(typed) == GOOD


@pytest.mark.parametrize("typed", ["27AAPFU0939F1Z", "27AAPFU0939F1ZX", "AAAAPFU0939F1ZV", "27AAPFU0939F1Z<"])
def test_a_mistyped_number_is_refused(typed):
    with pytest.raises(ValueError):
        gstin.clean(typed)


def _ledgers(body: str) -> str:
    return f"<ENVELOPE><BODY><DATA><COLLECTION>{body}</COLLECTION></DATA></BODY></ENVELOPE>"


def _fake_tally(monkeypatch, body: str) -> list:
    sent = []

    def send(xml, *a, **k):
        if b"<TALLYREQUEST>Export" in xml:
            return _ledgers(body)
        sent.append(ET.fromstring(xml).find(".//LEDGER"))
        return "<RESPONSE><ALTERED>1</ALTERED><ERRORS>0</ERRORS></RESPONSE>"
    monkeypatch.setattr(ts, "send_tally_xml", send)
    return sent


def _rows(node) -> list:
    return [{c.tag: c.text for c in e} for e in node.findall("LEDGSTREGDETAILS.LIST")]


def test_the_number_is_read_from_the_latest_registration_else_the_old_field():
    new = ET.fromstring("<LEDGER><LEDGSTREGDETAILS.LIST><APPLICABLEFROM>20250401</APPLICABLEFROM><GSTIN>B</GSTIN></LEDGSTREGDETAILS.LIST>"
                        "<LEDGSTREGDETAILS.LIST><APPLICABLEFROM>20170701</APPLICABLEFROM><GSTIN>A</GSTIN></LEDGSTREGDETAILS.LIST></LEDGER>")
    old = ET.fromstring("<LEDGER><PARTYGSTIN>C</PARTYGSTIN><LEDGSTREGDETAILS.LIST>  </LEDGSTREGDETAILS.LIST></LEDGER>")
    assert (ts._ledger_gstin(new), ts._ledger_gstin(old)) == ("B", "C")


def test_saving_sends_back_every_registration_tally_holds_and_changes_only_the_latest(monkeypatch):
    sent = _fake_tally(monkeypatch, '<LEDGER NAME="Blue Star">'
                       "<LEDGSTREGDETAILS.LIST><APPLICABLEFROM>20170701</APPLICABLEFROM><GSTIN>OLD1</GSTIN><STATE>Kerala</STATE></LEDGSTREGDETAILS.LIST>"
                       "<LEDGSTREGDETAILS.LIST><APPLICABLEFROM>20250401</APPLICABLEFROM><GSTREGISTRATIONTYPE>Composition</GSTREGISTRATIONTYPE>"
                       "<GSTIN>OLD2</GSTIN><ISTRANSPORTER/></LEDGSTREGDETAILS.LIST></LEDGER>")
    assert ts.set_ledger_gstin(CO, "blue star", GOOD)["errors"] == 0
    node = sent[0]
    assert node.get("ACTION") == "Alter" and node.get("NAME") == "Blue Star" and node.findtext("PARTYGSTIN") == GOOD
    assert _rows(node) == [{"APPLICABLEFROM": "20170701", "GSTIN": "OLD1", "STATE": "Kerala"},
                           {"APPLICABLEFROM": "20250401", "GSTREGISTRATIONTYPE": "Composition", "GSTIN": GOOD}]
    assert node.find("PARENT") is None and node.find("OPENINGBALANCE") is None


def test_a_first_number_makes_a_regular_registration_and_removing_it_unregisters(monkeypatch):
    sent = _fake_tally(monkeypatch, '<LEDGER NAME="Asha"/>')
    ts.set_ledger_gstin(CO, "Asha", GOOD)
    assert _rows(sent[0]) == [{"APPLICABLEFROM": "20170701", "GSTIN": GOOD, "GSTREGISTRATIONTYPE": "Regular"}]
    sent = _fake_tally(monkeypatch, f'<LEDGER NAME="Asha"><LEDGSTREGDETAILS.LIST><APPLICABLEFROM>20170701</APPLICABLEFROM>'
                       f"<GSTREGISTRATIONTYPE>Regular</GSTREGISTRATIONTYPE><GSTIN>{GOOD}</GSTIN></LEDGSTREGDETAILS.LIST></LEDGER>")
    ts.set_ledger_gstin(CO, "Asha", "")
    assert _rows(sent[0]) == [{"APPLICABLEFROM": "20170701", "GSTREGISTRATIONTYPE": "Unregistered/Consumer", "GSTIN": None}]


def test_nothing_is_written_for_a_missing_ledger_or_over_an_existing_number_of_a_new_party(monkeypatch):
    sent = _fake_tally(monkeypatch, f'<LEDGER NAME="Asha"><PARTYGSTIN>{GOOD}</PARTYGSTIN></LEDGER>')
    assert ts.set_ledger_gstin(CO, "Nobody", GOOD)["success"] is False
    assert ts.set_ledger_gstin(CO, "Asha", "29AABCU9603R1ZJ", only_if_missing=True)["success"] is True
    assert sent == []


def test_the_api_saves_only_for_a_vendor_or_customer(client, superadmin_headers, monkeypatch):
    saved = []
    from backend.app.routers import masters
    monkeypatch.setattr(masters, "fetch_masters", lambda c: {"vendors": ["Blue Star"], "customers": [], "gstin": {}})
    monkeypatch.setattr(masters, "set_party_gstin_transaction", lambda c, p, g: saved.append((c, p, g)) or (True, ""))
    put = lambda party, number: client.put("/api/masters/gstin", json={"company": CO, "party": party, "gstin": number}, headers=superadmin_headers)
    assert put("blue star", GOOD.lower()).status_code == 200
    assert put("Rent", GOOD).status_code == 422
    assert put("Blue Star", "123").status_code == 422
    assert saved == [(CO, "Blue Star", GOOD)]


def test_a_failed_save_after_posting_is_a_note_not_an_error(monkeypatch):
    monkeypatch.setattr(tally_gateway, "set_party_gstin_transaction", lambda *a, **k: (False, "Tally is busy"))
    assert "Tally is busy" in gstin.save_after_posting(CO, "Blue Star", GOOD)
    assert gstin.save_after_posting(CO, "Blue Star", "") == ""


def test_the_gst_summary_and_its_excel_show_each_partys_number():
    import io
    from openpyxl import load_workbook
    sale = {"date": "2026-11-05", "type": "Sales", "number": "1", "ref": "INV/1", "party": "Asha Stores",
            "lines": [("Asha Stores", -1180), ("Sales", 1000), ("Output CGST", 90), ("Output SGST", 90)]}
    rep = gs.compute(CO, [sale], ["Asha Stores"], "2026-11-01", "2026-11-30", gstins={"asha stores": GOOD})
    assert rep["vouchers"][0]["gstin"] == GOOD
    ws = load_workbook(io.BytesIO(gs.to_xlsx(rep)))["Vouchers"]
    rows = [[c.value for c in r] for r in ws.iter_rows()]
    header = next(r for r in rows if "GSTIN" in r)
    assert rows[rows.index(header) + 1][header.index("GSTIN")] == GOOD
