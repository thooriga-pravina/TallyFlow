"""Several bills of one supplier paid by one payment voucher."""

from __future__ import annotations

from xml.etree import ElementTree as ET

import pytest

from backend.app.services.statement_matching import match_bills_and_payments
from backend.tests.test_no_advance_payments import pay, tally  # noqa: F401  (fixture)
from backend.tests.test_voucher_folders import env  # noqa: F401  (fixture)

BOTH = [{"ref": "6489", "amount": 15000}, {"ref": "6490", "amount": 1000}]


def test_two_bills_are_paid_together_with_their_own_amounts(client, tally, superadmin_headers):
    r = pay(client, superadmin_headers, ref="", amount=16000, bills=BOTH)
    assert r.status_code == 201, r.text


@pytest.mark.parametrize("amount,bills,text", [
    (15000, BOTH, "not the total"),
    (30000, [BOTH[0], BOTH[0]], "chosen twice"),
    (19000.01, [BOTH[0], {"ref": "6490", "amount": 4000.01}], "only Rs. 4,000.00"),
    (15100, [BOTH[0], {"ref": "NOPE", "amount": 100}], "not an unpaid bill"),
])
def test_wrong_bill_lists_are_refused(client, tally, superadmin_headers, amount, bills, text):
    r = pay(client, superadmin_headers, amount=amount, bills=bills)
    assert r.status_code == 422 and text in r.json()["detail"], r.text


def test_the_voucher_marks_each_bill_with_its_share(monkeypatch):
    import src.tally_service as ts
    sent = []
    monkeypatch.setattr(ts, "check_tally_online", lambda *a, **k: True)
    monkeypatch.setattr(ts, "ensure_master_ledger", lambda *a, **k: {"success": True})
    monkeypatch.setattr(ts, "get_master_ledgers", lambda *a, **k: {})
    monkeypatch.setattr(ts, "send_tally_xml", lambda xml, *a, **k: sent.append(xml) or "")
    monkeypatch.setattr(ts, "parse_response_status", lambda t: {"success": True})
    monkeypatch.setattr(ts, "log_ui_voucher", lambda *a, **k: None)
    ts.post_single_payment("Co", "2026-12-01", "Blue Star", 16000, "Net Banking", "HDFC", cheque_no="UTR12345678",
                           linked_bill_ref="6489, 6490", bill_allocations=[("6489", 15000), ("6490", 1000)])
    allocs = [(a.findtext("NAME"), a.findtext("BILLTYPE"), a.findtext("AMOUNT"))
              for a in ET.fromstring(sent[-1]).iter("BILLALLOCATIONS.LIST")]
    assert allocs == [("6489", "Agst Ref", "-15000.00"), ("6490", "Agst Ref", "-1000.00")]


def test_statements_give_each_bill_only_its_share():
    bills = [{"voucher_no": "1", "ref": "A", "date": "20261101", "bill_amount": 1000},
             {"voucher_no": "2", "ref": "B", "date": "20261102", "bill_amount": 500}]
    paid = {"voucher_no": "9", "date": "20261103", "paid_amount": 800, "narration": "", "ref": "",
            "allocations": [{"name": "A", "amount": 300}, {"name": "B", "amount": 500}]}
    items, left = match_bills_and_payments(bills, [paid])
    assert [(i.paid_amount, i.balance_amount, i.status) for i in items] == [(300, 700, "PARTIALLY_PAID"), (500, 0, "SETTLED")]
    assert not left


def test_an_unpaid_bill_carries_the_tds_of_its_tally_voucher():
    from backend.app.services import unpaid_bills
    bill = {"voucher_no": "1", "ref": "T-1", "date": "20261101", "bill_amount": 45000, "narration": "",
            "ledger_amounts": [["Blue Star", 45000.0], ["TDS on Professional Fees", 5000.0], ["Fees", -50000.0]]}
    rows = unpaid_bills.from_transactions("Co", {"Blue Star": [bill]}, groups={})
    assert rows[0]["amount"] == 45000 and rows[0]["tally_tds"] == 5000
