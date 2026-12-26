"""Excel import of payments and receipts, and the GST number column of bills and invoices. Tally is faked."""

from __future__ import annotations

import io
from datetime import date

import pytest
from openpyxl import load_workbook

from backend.app.models import ImportBatch, ImportDoc, PendingEntry
from backend.app.services import excel_import as ei, import_money, import_templates as tpl, tally_gateway

CO = "QA_Company_A"
DAY = date(2026, 12, 2)
GOOD, OTHER = "27AAPFU0939F1ZV", "29AABCU9603R1ZJ"


def xlsx(kind, rows):
    wb = load_workbook(io.BytesIO(tpl.build(kind, parties=["Blue Star"], ledgers=["HDFC"], company=CO)))
    ws = wb[tpl.SHEET[kind]]
    for r, row in enumerate(rows, start=2):
        for c, v in enumerate(row, start=1):
            ws.cell(row=r, column=c, value=v)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def tally(monkeypatch, TestingSessionLocal):
    with TestingSessionLocal() as db:
        for m in (ImportBatch, ImportDoc, PendingEntry):
            db.query(m).delete()
        db.commit()
    masters = {"vendors": ["Blue Star"], "customers": ["Asha Stores"], "bank_ledgers": ["HDFC"], "cash": ["Cash"], "gstin": {"Blue Star": GOOD}}
    state = {"bills": [{"vendor": "Blue Star", "ref": "B-1", "amount": 1000.0}], "invoices": [{"vendor": "Asha Stores", "ref": "I-1", "amount": 500.0}],
             "paid": {}}
    monkeypatch.setattr(tally_gateway, "ensure_tally_online", lambda: None)
    monkeypatch.setattr(tally_gateway, "fetch_masters", lambda c: masters)
    monkeypatch.setattr(tally_gateway, "fetch_open_companies", lambda: [CO])
    monkeypatch.setattr(tally_gateway, "fetch_books_from", lambda c: "")
    monkeypatch.setattr(tally_gateway, "fetch_unpaid_bills", lambda c: state["bills"])
    monkeypatch.setattr(tally_gateway, "fetch_unpaid_invoices", lambda c: state["invoices"])
    monkeypatch.setattr(tally_gateway, "fetch_supplier_transactions", lambda c, names: {n: state["paid"].get(n, []) for n in names})
    monkeypatch.setattr(tally_gateway, "fetch_customer_transactions", lambda c, names: {n: state["paid"].get(n, []) for n in names})
    return state


def upload(client, headers, kind, rows):
    res = client.post("/api/imports", data={"kind": kind, "company": CO}, headers=headers,
                      files={"file": (f"{kind}.xlsx", xlsx(kind, rows), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert res.status_code == 200, res.text
    return res.json()


def pay(ref, amount, mode="NEFT", bank="HDFC", utr="HDFC12345678", day=DAY, who="Blue Star"):
    return [day, who, ref, amount, mode, bank, utr, None]


def texts(doc):
    return " ".join(m["text"] for m in doc["messages"])


def test_payment_rows_are_checked_like_the_pay_bill_screen(client, superadmin_headers, tally):
    docs = upload(client, superadmin_headers, "payment", [
        pay("B-1", 600, utr="HDFC00000001"),
        pay("B-1", 600, utr="HDFC00000002"),                  # only 400 left after the row above
        pay("B-9", 10),                                       # not an unpaid bill
        pay("B-1", 100, mode="UPI", utr="123"),               # UTR too short
        pay("B-1", 100, bank="Nowhere Bank"),
        pay("B-1", 100, who="Blue Stars"),
    ])["docs"]
    by_row = {d["rows"][0]: d for d in docs}
    assert by_row[2]["label"] == "ready", texts(by_row[2])
    assert "after the rows above" in texts(by_row[3])
    assert "not an unpaid bill" in texts(by_row[4])
    assert "12 alphanumeric" in texts(by_row[5])
    assert "not a bank ledger" in texts(by_row[6])
    assert "Did you mean: Blue Star" in texts(by_row[7])
    assert [by_row[r]["label"] for r in range(3, 8)] == ["problem"] * 5


def test_a_payment_already_in_tally_and_a_repeated_row_are_not_posted(client, superadmin_headers, tally):
    tally["paid"] = {"Blue Star": [{"date": "20261202", "paid_amount": 250.0, "bill_amount": 0, "allocations": [{"name": "B-1"}]}]}
    docs = upload(client, superadmin_headers, "payment", [pay("B-1", 250), pay("B-1", 100), pay("B-1", 100)])["docs"]
    assert "already in Tally" in texts(docs[0])
    assert all("also on row" in texts(d) and d["label"] == "problem" for d in docs[1:])


def test_receipts_allow_an_advance_and_check_the_invoice_balance(client, superadmin_headers, tally):
    docs = upload(client, superadmin_headers, "receipt", [
        [DAY, "Asha Stores", "I-1", 450, "Cash", None, None, None, 50, None, None],
        [DAY, "Asha Stores", None, 200, "UPI", "HDFC", "123456789012", None, None, None, None],
        [DAY, "Asha Stores", "I-1", 1, "Cash", None, None, None, None, None, None],
        [DAY, "Asha Stores", None, 200000, "Cash", None, None, None, None, None, None],
    ])["docs"]
    assert [d["label"] for d in docs] == ["ready", "check", "problem", "problem"], [texts(d) for d in docs]
    assert "advance" in texts(docs[1])


def test_posting_goes_through_the_screens_own_requests(client, superadmin_headers, tally, monkeypatch):
    sent = []

    def fake_post(db, user, ctx, company, data, party):
        sent.append((ctx.kind, party, data["ref"], data["amount"], data["mode"]))
        return {"voucher_no": "7", "tally_id": "TF-abc", "message": "ok"}
    monkeypatch.setattr(import_money, "post", fake_post)
    batch = upload(client, superadmin_headers, "payment", [pay("B-1", 100, mode="neft")])
    res = client.post(f"/api/imports/{batch['id']}/post", headers=superadmin_headers).json()
    assert res["docs"][0]["status"] == "posted" and res["status"] == "done"
    assert sent == [("payment", "Blue Star", "B-1", 100, "Net Banking (NEFT)")]
    assert client.get(f"/api/imports/{batch['id']}/result", headers=superadmin_headers).status_code == 200


def test_undo_deletes_the_voucher_carrying_the_rows_tallyflow_id(monkeypatch):
    from backend.app.services import payment_changes
    deleted = []
    monkeypatch.setattr(payment_changes, "fresh_transactions", lambda c, v: [
        {"narration": "Paid [TF-zzz]", "paid_amount": 5, "master_id": "1"}, {"narration": "Paid [TF-abc]", "paid_amount": 5, "master_id": "2"}])
    monkeypatch.setattr(payment_changes, "delete_payment", lambda db, u, c, v, mid, why: deleted.append(mid))
    import_money.undo(None, None, "payment", CO, "Blue Star", "TF-abc", "test")
    assert deleted == ["2"]


def bill(ref, gst, party="Blue Star"):
    return [DAY, party, ref, "Work", "Indirect Expenses", 100, 18, None, "CGST + SGST", None, None, None, None, None, None, gst]


def test_the_bill_template_has_a_gst_number_column_that_is_checked(client, superadmin_headers, tally, TestingSessionLocal):
    assert tpl.headings("bill")[-1] == "Supplier GST number" and tpl.headings("invoice")[-1] == "Customer GST number"
    assert not any("GST number" in h for k in ("payment", "receipt") for h in tpl.headings(k))
    docs = upload(client, superadmin_headers, "bill", [bill("N-1", "123"), bill("N-2", OTHER), bill("N-3", GOOD.lower())])["docs"]
    assert docs[0]["label"] == "problem" and "15 characters" in texts(docs[0])
    assert "two GST numbers" in texts(docs[1]) or "already has GST number" in texts(docs[1])
    assert docs[2]["data"]["gstin"] == GOOD
    from backend.app.models import ImportBatch as B
    with TestingSessionLocal() as db:
        req = ei._bill_request(B(company=CO), {**docs[2]["data"], "_tally_party": "Blue Star"}, False, db)
    assert req.party_gstin == GOOD
