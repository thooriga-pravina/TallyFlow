"""The CGST / SGST / IGST columns of the bill and invoice templates."""

from __future__ import annotations

from datetime import date

import pytest

from backend.app.services import excel_import as ei, import_templates as tpl
from backend.tests.test_excel_import import CO, tally  # noqa: F401  (fixture)
from backend.tests.test_import_money import upload, texts, xlsx
from backend.tests.test_voucher_folders import env  # noqa: F401  (fixture)
from backend.app.models import ImportBatch

DAY = date(2026, 12, 2)


def bill(ref, cgst=None, sgst=None, igst=None, amount=1000):
    return [DAY, "Blue Star", ref, "Work", "Indirect Expenses", amount, cgst, sgst, igst]


def test_the_templates_have_three_gst_columns_and_no_rate_or_type():
    for kind in ("bill", "invoice"):
        heads = tpl.headings(kind)
        assert ["CGST (Rs.)", "SGST (Rs.)", "IGST (Rs.)"] == heads[6:9]
        assert "GST rate %" not in heads and "GST type" not in heads


@pytest.mark.parametrize("gst,text", [
    (dict(cgst=90), "SGST is missing"),
    (dict(sgst=90), "CGST is missing"),
    (dict(cgst=90, sgst=90, igst=180), "not all three"),
    (dict(cgst=90, igst=180), "not all three"),
    (dict(cgst=90, sgst=80), "must be the same"),
])
def test_a_wrong_mix_is_a_problem(client, superadmin_headers, tally, gst, text):
    doc = upload(client, superadmin_headers, "bill", [bill("G-1", **gst)])["docs"][0]
    assert doc["label"] == "problem" and text in texts(doc), texts(doc)


def test_right_amounts_are_read_with_their_rate_and_kind(client, superadmin_headers, tally, TestingSessionLocal):
    docs = upload(client, superadmin_headers, "bill", [bill("G-2", 90, 90), bill("G-3", igst=180), bill("G-4")])["docs"]
    assert [(d["data"]["gst_kind"], d["data"]["lines"][0]["gst_rate"], d["result"]["preview"]["gst"]) for d in docs] == [
        ("intra", 18, 180), ("inter", 18, 180), ("intra", 0, 0)]
    with TestingSessionLocal() as db:
        req = ei._bill_request(ImportBatch(company=CO), {**docs[0]["data"], "_tally_party": "Blue Star"}, False, db)
    assert (req.gst_kind, req.gst_amount, req.amount) == ("intra", 180, 1180)


def test_lines_of_one_bill_cannot_mix_cgst_with_igst(client, superadmin_headers, tally):
    doc = upload(client, superadmin_headers, "bill", [bill("G-5", 90, 90), bill("G-5", igst=180)])["docs"][0]
    assert doc["label"] == "problem" and "same GST on every line" in texts(doc), texts(doc)


def test_an_invoice_keeps_the_typed_gst(client, superadmin_headers, tally):
    row = [DAY, "Asha Stores", None, "Sales", "Paper", 1000, 90.5, 90.5, None]
    doc = upload(client, superadmin_headers, "invoice", [row])["docs"][0]
    req = ei._invoice_request(ImportBatch(company=CO), {**doc["data"], "_tally_party": "Asha Stores"})
    assert req.lines[0].gst_amount == 181 and req.lines[0].gst_rate == 18


@pytest.mark.parametrize("base,gst,rate", [(1000, 180, 18), (10, 0.5, 5), (99.99, 18, 18), (1000, 75, 7.5), (0, 0, 0)])
def test_the_rate_behind_an_amount(base, gst, rate):
    assert ei.usual_rate(base, gst) == rate
