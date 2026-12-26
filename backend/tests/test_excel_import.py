"""Excel import of bills and invoices: reading the template, grouping lines, the checks, fixing on the screen,
posting in date order through Add Bill / Add Invoice, Continue after a stop, the result file and Undo. Tally is faked."""

from __future__ import annotations

import io
from datetime import date

import pytest
from openpyxl import load_workbook

from backend.app.models import AppSetting, GstPayment, ImportBatch, ImportDoc, TdsDeposit
from backend.app.routers import bills as bills_router
from backend.app.routers import customers as customers_router
from backend.app.services import customer_changes, excel_import as ei, import_templates as tpl, tally_gateway
from backend.tests.test_voucher_folders import env  # noqa: F401  (fixture: fake Tally for Add Bill)
from src import tally_service
from src.audit_service import get_audit_logs

CO = "QA_Company_A"


def xlsx(kind, rows, headings=None):
    """A filled template (rows = lists in template column order, without the worked-out columns)."""
    wb = load_workbook(io.BytesIO(tpl.build(kind)))
    ws = wb[tpl.SHEET[kind]]
    # rows here are in the EARLIER template's order (GST rate % and type): such files must still be read
    headings = headings or (old_headings(kind) if kind in tpl.OLD_COLS else None)
    if headings:
        for i in range(1, max(len(headings), ws.max_column) + 1):
            ws.cell(row=1, column=i).value = headings[i - 1] if i <= len(headings) else None
    for r, row in enumerate(rows, start=2):
        for c, v in enumerate(row, start=1):
            ws.cell(row=r, column=c, value=v)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def old_headings(kind):
    return [h for _k, h, _w, _t, _n in tpl.OLD_COLS[kind]]


def bill(d, sup, ref, item, amt, rate=18, **kw):
    row = [d, sup, ref, item, kw.get("group", "Indirect Expenses"), amt, rate, kw.get("gst_amount"), kw.get("gst_kind", "CGST + SGST"),
           kw.get("days"), kw.get("tds"), kw.get("section"), kw.get("tds_rate"), kw.get("reason")]
    return row


def inv(d, cust, no, ledger, amt, rate=18, **kw):
    return [d, cust, no, ledger, kw.get("desc", "Work"), amt, rate, kw.get("gst_kind", "CGST + SGST"), kw.get("days"), kw.get("group")]


@pytest.fixture
def tally(env, monkeypatch, TestingSessionLocal):  # noqa: F811
    with TestingSessionLocal() as db:
        for m in (ImportBatch, ImportDoc, TdsDeposit, GstPayment):
            db.query(m).delete()
        db.query(AppSetting).filter(AppSetting.key.like("import_names|%") | AppSetting.key.like("tally_edu|%")).delete(synchronize_session=False)
        db.commit()
    state = {"bills": {"Blue Star": [{"ref": "OLD-1", "bill_amount": 100.0, "allocations": []}]},
             "invoice_refs": ["INV/2026-27/005"], "posted_invoices": [], "unpaid": [], "deleted": [], "fail": set()}
    masters = {"vendors": ["Blue Star", "Sharma Stationers", "Ravi Steel Traders"], "customers": ["Asha Stores", "Meena Traders"],
               "income_ledgers": ["Sales", "Course Fees"], "all_ledgers": ["Sales", "Course Fees", "Cash", "Rent"], "cash": ["Cash"]}
    monkeypatch.setattr(tally_gateway, "ensure_tally_online", lambda: None)
    monkeypatch.setattr(tally_gateway, "fetch_masters", lambda c: masters)
    monkeypatch.setattr(tally_gateway, "fetch_open_companies", lambda: [CO])
    monkeypatch.setattr(tally_gateway, "fetch_supplier_transactions",
                        lambda c, names: {n: [dict(t) for t in state["bills"].get(n, [])] for n in names})
    monkeypatch.setattr(tally_gateway, "fetch_customer_transactions", lambda c, names: {})
    from backend.app.services import invoices
    monkeypatch.setattr(invoices, "invoice_refs", lambda tx: list(state["invoice_refs"]))

    inner = bills_router.create_bill_transaction                    # the env fake: records the voucher for the folder lookup

    def create(**kw):
        if kw["ref"] in state["fail"]:
            return False, "Tally said no"
        state["unpaid"].append({"company": CO, "vendor": kw["vendor"], "ref": kw["ref"], "date": kw["date"].replace("-", ""),
                                "voucher_no": "9", "master_id": f"M-{kw['ref']}", "amount": kw["amount"], "original_amount": kw["amount"],
                                "settled_amount": 0, "payments": []})
        state.setdefault("bill_calls", []).append(kw)
        return inner(**kw)
    monkeypatch.setattr(bills_router, "create_bill_transaction", create)
    monkeypatch.setattr(tally_gateway, "create_bill_transaction", create)
    monkeypatch.setattr(tally_gateway, "fetch_unpaid_bills", lambda cs: [dict(r) for r in state["unpaid"]])
    monkeypatch.setattr(tally_gateway, "execute_tally_write", lambda f, *a, **k: f(*a, **k))

    def delete(company, vch_date, vch_type, vch_no, host=None, port=None, master_id=""):
        assert master_id, "a Tally voucher must only ever be deleted by its MasterID"
        state["deleted"].append((vch_type, master_id))
        state["unpaid"] = [r for r in state["unpaid"] if r["master_id"] != master_id]
        return {"deleted": 1}
    monkeypatch.setattr(tally_service, "delete_single_voucher", delete)

    def post_invoice(db, user, req):
        if req.invoice_no in state["fail"]:
            from fastapi import HTTPException
            raise HTTPException(400, "Tally said no")
        no = req.invoice_no or f"INV/2026-27/{len(state['posted_invoices']) + 10:03d}"
        state["posted_invoices"].append(req)
        return {"success": True, "invoice_no": no, "customer": req.customer, "voucher_no": str(len(state["posted_invoices"])), "tally_id": "TF-X"}
    monkeypatch.setattr(customers_router, "post_invoice_entry", post_invoice)
    monkeypatch.setattr(customer_changes, "delete_invoice", lambda db, user, c, cust, ref, reason: state["deleted"].append(("Sales", ref)))
    yield state


def upload(client, headers, kind, rows, **kw):
    return client.post("/api/imports", data={"kind": kind, "company": CO}, headers=headers,
                       files={"file": ("bills.xlsx", xlsx(kind, rows, **kw), "application/octet-stream")})


def docs_by_ref(rep):
    return {d["data"]["ref"] or f"row{d['rows'][0]}": d for d in rep["docs"]}


# ----------------------------------------------------------------------------- the template and reading

def test_the_template_has_the_sheets_and_the_company_names():
    wb = load_workbook(io.BytesIO(tpl.build("bill", [{"schedule": "393(1)", "serial": "Sl. 2(ii)(a)", "category": "Rent"}], ["Blue Star"], ["Rent"])))
    assert wb.sheetnames == ["How to fill", "Bills", "TDS sections", "Lists", "Example"]
    assert [c.value for c in wb["Bills"][1]][:6] == ["Bill date *", "Supplier name *", "Bill / invoice no *", "Item / service", "Goes to (Tally group)", "Amount before GST (Rs.) *"]
    assert wb["TDS sections"]["A2"].value == "393(1) Sl. 2(ii)(a)" and wb["Lists"]["D1"].value == "Blue Star"
    wb = load_workbook(io.BytesIO(tpl.build("invoice")))
    assert wb.sheetnames == ["How to fill", "Invoices", "Lists", "Example"]


def test_cells_are_read_kindly():
    assert ei.parse_amount("Rs. 1,180.50") == (1180.5, "") and ei.parse_amount("₹ 500") == (500.0, "") and ei.parse_amount("abc")[0] is None
    assert ei.parse_date(date(2026, 12, 2))[0] == "2026-12-02" and ei.parse_date("02-Dec-2026")[0] == "2026-12-02"
    iso, doubt, _ = ei.parse_date("03/04/2026")
    assert iso == "2026-04-03" and "day first" in doubt                  # could be 3 April or 4 March: Check
    assert ei.parse_date("25/12/2026") == ("2026-12-25", "", "") and ei.parse_date("31/02/2026")[2]


def test_a_changed_or_wrong_file_is_refused(client, superadmin_headers, tally):
    heads = old_headings("bill")
    heads[1], heads[2] = heads[2], heads[1]
    r = upload(client, superadmin_headers, "bill", [bill(date(2026, 12, 1), "Blue Star", "B-1", "Rent", 100)], headings=heads)
    assert r.status_code == 422 and "Column B should be 'Supplier name'" in r.json()["detail"]
    r = client.post("/api/imports", data={"kind": "invoice", "company": CO}, headers=superadmin_headers,
                    files={"file": ("x.xlsx", xlsx("bill", [bill(date(2026, 12, 1), "Blue Star", "B-1", "Rent", 100)]), "application/octet-stream")})
    assert r.status_code == 422 and "bill template" in r.json()["detail"]
    assert upload(client, superadmin_headers, "bill", []).status_code == 422


# ----------------------------------------------------------------------------- checks

def test_rows_of_one_bill_become_one_bill_with_lines_and_each_bill_is_checked(client, superadmin_headers, tally):
    rows = [bill(date(2026, 12, 3), "Ravi Steel Traders", "RST/889", "Steel rods", 60000, 18, group="Purchase Accounts", gst_kind="IGST"),
            bill(None, "Ravi Steel Traders", "RST/889", "Cement", "Rs. 20,000", 28, gst_kind=None),
            bill(None, "Ravi Steel Traders", "RST/889", "Freight", 2000, 5, gst_kind=None),
            bill(date(2026, 12, 2), "Sharma Stationer", "SS/1", "Paper", 1000),            # name not quite right
            bill(date(2026, 12, 2), "Blue Star", "OLD-1", "Rent", 100),                    # already in Tally
            bill("03/04/2026", "Blue Star", "B-7", "Rent", 500, gst_kind=None),            # date could be read two ways, GST type empty
            bill(date(2026, 12, 4), "Blue Star", "B-8", "Rent", "abc")]
    r = upload(client, superadmin_headers, "bill", rows)
    assert r.status_code == 200, r.text
    rep = r.json()
    d = docs_by_ref(rep)
    assert rep["counts"]["total"] == 5 and rep["counts"]["lines"] == 7
    rst = d["RST/889"]
    assert rst["rows"] == [2, 3, 4] and rst["label"] == "ready" and rst["result"]["preview"] == {"base": 82000.0, "gst": 16500.0, "total": 98500.0, "party": "Ravi Steel Traders", "new": []}
    assert rst["data"]["gst_kind"] == "inter"
    assert d["SS/1"]["label"] == "new" and "Did you mean: Sharma Stationers" in d["SS/1"]["messages"][0]["text"]     # not in Tally: asked, not refused
    assert d["OLD-1"]["label"] == "problem" and "already in Tally" in d["OLD-1"]["messages"][0]["text"]
    texts = [m["text"] for m in d["B-7"]["messages"]]
    assert d["B-7"]["label"] == "check" and any("day first" in t for t in texts) and any("CGST + SGST" in t for t in texts)
    assert d["B-8"]["label"] == "problem" and any("'abc' is not a number" in m["text"] for m in d["B-8"]["messages"])
    assert [x["data"]["ref"] for x in rep["docs"]] == ["B-7", "SS/1", "OLD-1", "RST/889", "B-8"]      # posting order: by date


def test_lines_of_one_bill_that_disagree_are_a_problem(client, superadmin_headers, tally):
    rows = [bill(date(2026, 12, 3), "Blue Star", "B-1", "Rent", 100, days=15), bill(date(2026, 12, 4), "Blue Star", "B-1", "Water", 50, days=30)]
    d = upload(client, superadmin_headers, "bill", rows).json()["docs"][0]
    assert d["label"] == "problem" and sum("All lines of one bill must agree" in m["text"] for m in d["messages"]) == 2


def test_fix_on_the_screen_and_the_name_is_remembered(client, superadmin_headers, tally):
    rep = upload(client, superadmin_headers, "bill", [bill(date(2026, 12, 2), "Sharma Stationer", "SS/1", "Paper", 1000)]).json()
    doc = rep["docs"][0]
    r = client.patch(f"/api/imports/{rep['id']}/docs/{doc['id']}", json={"data": {"party": "Sharma Stationers"}}, headers=superadmin_headers)
    assert r.status_code == 200 and r.json()["docs"][0]["label"] == "ready"
    again = upload(client, superadmin_headers, "bill", [bill(date(2026, 12, 5), "Sharma Stationer", "SS/2", "Paper", 10)]).json()["docs"][0]
    assert again["label"] == "ready" and "chosen in an earlier import" in again["messages"][0]["text"]
    assert get_audit_logs(company=CO, action="IMPORT_ROW_EDITED", limit=1)


def test_month_already_paid_is_a_check(client, superadmin_headers, tally, TestingSessionLocal):
    with TestingSessionLocal() as db:
        db.add(GstPayment(company=CO, month="2026-12", plan="{}", cash=0, carry="{}", paid_by="t"))
        db.commit()
    d = upload(client, superadmin_headers, "bill", [bill(date(2026, 12, 2), "Blue Star", "B-1", "Rent", 100)]).json()["docs"][0]
    assert d["label"] == "check" and "GST of 2026-12 is already paid" in d["messages"][0]["text"]


# ----------------------------------------------------------------------------- posting, continue, result, undo

def test_post_in_date_order_through_add_bill_and_never_twice(client, superadmin_headers, tally):
    rows = [bill(date(2026, 12, 5), "Blue Star", "B-2", "Rent", 1000),
            bill(date(2026, 12, 3), "Ravi Steel Traders", "RST/9", "Steel rods", 60000, group="Purchase Accounts"),
            bill(None, "Ravi Steel Traders", "RST/9", "Freight", 2000, 5),
            bill(date(2026, 12, 4), "Nobody", "X-1", "Rent", 10),                       # New supplier, not allowed: never posted
            bill(date(2026, 12, 6), "Blue Star", "B-3", "Rent", 10)]                     # unticked: skipped
    rep = upload(client, superadmin_headers, "bill", rows).json()
    skip = docs_by_ref(rep)["B-3"]["id"]
    client.patch(f"/api/imports/{rep['id']}/docs/{skip}", json={"include": False}, headers=superadmin_headers)
    out = client.post(f"/api/imports/{rep['id']}/post?limit=1", headers=superadmin_headers).json()
    assert out["status"] == "posting" and out["counts"]["posted"] == 1
    out = client.post(f"/api/imports/{rep['id']}/post", headers=superadmin_headers).json()
    assert out["status"] == "done" and out["counts"]["posted"] == 2
    calls = tally["bill_calls"]
    assert [c["ref"] for c in calls] == ["RST/9", "B-2"]
    assert calls[0]["item_lines"] == [("Steel rods", "Purchase Accounts", 60000.0), ("Freight", "Indirect Expenses", 2000.0)]
    assert calls[0]["amount"] == 72900 and calls[0]["gst_lines"] == [("CGST", 5450.0), ("SGST", 5450.0)]
    d = docs_by_ref(out)
    assert d["X-1"]["status"] == "waiting" and d["B-3"]["status"] == "waiting" and not d["B-3"]["postable"]
    client.post(f"/api/imports/{rep['id']}/post", headers=superadmin_headers)
    assert len(tally["bill_calls"]) == 2                                                   # nothing posted twice
    wb = load_workbook(io.BytesIO(client.get(f"/api/imports/{rep['id']}/result", headers=superadmin_headers).content))
    vals = [r for r in wb["Result"].iter_rows(values_only=True) if r and isinstance(r[0], int)]
    assert {r[3]: r[9] for r in vals if r[3]} == {"RST/9": "Posted", "X-1": "Not posted: new", "B-2": "Posted", "B-3": "Skipped (unticked)"}


def test_a_failed_bill_does_not_stop_the_others_and_can_be_tried_again(client, superadmin_headers, tally):
    tally["fail"].add("B-1")
    rep = upload(client, superadmin_headers, "bill", [bill(date(2026, 12, 1), "Blue Star", "B-1", "Rent", 10),
                                                      bill(date(2026, 12, 2), "Blue Star", "B-2", "Rent", 20)]).json()
    out = client.post(f"/api/imports/{rep['id']}/post", headers=superadmin_headers).json()
    d = docs_by_ref(out)
    assert out["status"] == "done" and d["B-1"]["status"] == "failed" and "Tally said no" in d["B-1"]["result"]["message"] and d["B-2"]["status"] == "posted"
    tally["fail"].clear()
    out = client.post(f"/api/imports/{rep['id']}/post?retry_failed=true", headers=superadmin_headers).json()
    assert docs_by_ref(out)["B-1"]["status"] == "posted" and [c["ref"] for c in tally["bill_calls"]] == ["B-2", "B-1"]


def test_tally_offline_puts_bills_in_pending_and_undo_removes_them(client, superadmin_headers, tally, env):  # noqa: F811
    rep = upload(client, superadmin_headers, "bill", [bill(date(2026, 12, 1), "Blue Star", "B-1", "Rent", 10)]).json()
    env.online = False
    out = client.post(f"/api/imports/{rep['id']}/post", headers=superadmin_headers).json()
    assert out["docs"][0]["status"] == "pending" and out["docs"][0]["result"]["pending_id"]
    env.online = True
    out = client.request("DELETE", f"/api/imports/{rep['id']}", json={"reason": "wrong file"}, headers=superadmin_headers).json()
    assert out["status"] == "undone" and out["docs"][0]["status"] == "undone" and out["undo"]["deleted"] == 1


def test_undo_deletes_each_posted_bill_by_masterid_and_keeps_a_paid_one(client, superadmin_headers, tally):
    rep = upload(client, superadmin_headers, "bill", [bill(date(2026, 12, 1), "Blue Star", "B-1", "Rent", 10),
                                                      bill(date(2026, 12, 2), "Blue Star", "B-2", "Rent", 20)]).json()
    client.post(f"/api/imports/{rep['id']}/post", headers=superadmin_headers)
    tally["unpaid"][1]["settled_amount"] = 5                                             # B-2 got a payment in the meantime
    tally["unpaid"].append({**tally["unpaid"][0], "vendor": "Sharma Stationers", "master_id": "M-OTHER"})   # same number, other supplier
    out = client.request("DELETE", f"/api/imports/{rep['id']}", json={"reason": "wrong month"}, headers=superadmin_headers).json()
    assert tally["deleted"] == [("Journal", "M-B-1")]                                     # only Blue Star's B-1, by MasterID
    assert out["undo"]["deleted"] == 1 and "B-2" in out["undo"]["kept"][0] and "payments against it" in out["undo"]["kept"][0]
    assert out["status"] != "undone" and docs_by_ref(out)["B-2"]["status"] == "posted"
    mine = [x for x in get_audit_logs(company=CO, action="IMPORT_UNDONE", limit=50) if rep["id"] in (x.get("diff_summary") or "")]
    assert mine and "wrong month" in mine[0]["diff_summary"]


# ----------------------------------------------------------------------------- invoices

def test_invoices_lines_new_names_and_numbers(client, superadmin_headers, tally):
    rows = [inv(date(2026, 12, 2), "Asha Stores", None, "Sales", 10000),
            inv(date(2026, 12, 3), "Meena Traders", "INV/2026-27/101", "Course Fees", 20000),
            inv(date(2026, 12, 3), "Meena Traders", "INV/2026-27/101", "Sales", 1500, 0),
            inv(date(2026, 12, 4), "Delhi Tech", None, "Software Sales", 50000, gst_kind="IGST"),
            inv(date(2026, 12, 5), "Asha Stores", "INV/2026-27/005", "Sales", 10),             # number already in Tally
            inv(date(2026, 12, 6), "Asha Stores", "INV/2026-27/101", "Sales", 10)]             # same number, other customer
    rep = upload(client, superadmin_headers, "invoice", rows).json()
    d = docs_by_ref(rep)
    assert rep["counts"]["total"] == 4
    assert d["row2"]["label"] == "ready" and d["INV/2026-27/101"]["label"] == "problem"
    assert any("One invoice number, one customer" in m["text"] for m in d["INV/2026-27/101"]["messages"])
    assert d["INV/2026-27/005"]["label"] == "problem"
    new = d["row5"]
    assert new["label"] == "new" and not new["postable"]
    assert {m["text"].split("'")[1] for m in new["messages"] if m["level"] == "new"} == {"Delhi Tech", "Software Sales"}
    client.patch(f"/api/imports/{rep['id']}/docs/{new['id']}", json={"accept_new": True}, headers=superadmin_headers)
    out = client.post(f"/api/imports/{rep['id']}/post", headers=superadmin_headers).json()
    assert out["counts"]["posted"] == 2
    reqs = tally["posted_invoices"]
    assert [(r.customer, r.invoice_no, r.gst_kind, [(x.ledger, x.amount, x.gst_rate) for x in r.lines]) for r in reqs] == [
        ("Asha Stores", "", "intra", [("Sales", 10000.0, 18.0)]), ("Delhi Tech", "", "inter", [("Software Sales", 50000.0, 18.0)])]
    out = client.request("DELETE", f"/api/imports/{rep['id']}", json={"reason": "test"}, headers=superadmin_headers).json()
    assert sorted(x[1] for x in tally["deleted"]) == ["INV/2026-27/010", "INV/2026-27/011"]


def test_needs_the_add_bill_or_add_invoice_permission(client, customer_a_headers, tally):
    r = upload(client, customer_a_headers, "invoice", [inv(date(2026, 12, 1), "Asha Stores", None, "Sales", 10)])   # has add_bill only
    assert r.status_code == 403 and "add_invoice" in r.json()["detail"]
    assert client.get("/api/imports/template?kind=invoice", headers=customer_a_headers).status_code == 403
    assert client.get("/api/imports/template?kind=bill", headers=customer_a_headers).status_code == 200


from backend.tests.test_tds_posting import tds  # noqa: E402,F401  (fixture: TDS on for the company, Blue Star has a PAN)


def test_with_tds_on_each_bill_needs_a_tds_choice_and_shows_the_tds(client, superadmin_headers, tds, tally):  # noqa: F811
    rows = [bill(date(2026, 12, 1), "Blue Star", "T-1", "Repairs", 100000, tds="Deduct", section="393(1) Sl. 6(i)(b)"),
            bill(date(2026, 12, 2), "Blue Star", "T-2", "Repairs", 100),
            bill(date(2026, 12, 3), "Blue Star", "T-3", "Paper", 100, tds="Not applicable"),
            bill(date(2026, 12, 4), "Blue Star", "T-4", "Paper", 100, tds="Deduct", section="999 Sl. 1")]
    d = docs_by_ref(upload(client, superadmin_headers, "bill", rows).json())
    assert d["T-1"]["result"]["preview"]["tds"] == 2000.0 and "2% u/s" in d["T-1"]["result"]["preview"]["tds_text"]
    assert d["T-2"]["label"] == "problem" and "fill the TDS column" in d["T-2"]["messages"][-1]["text"]
    assert d["T-3"]["label"] == "problem" and "write why" in d["T-3"]["messages"][-1]["text"]
    assert d["T-4"]["label"] == "problem" and "not in TallyFlow's TDS sections" in d["T-4"]["messages"][-1]["text"]
    only_t1 = upload(client, superadmin_headers, "bill", rows[:1]).json()["id"]          # a file with just the good bill
    out = client.post(f"/api/imports/{only_t1}/post", headers=superadmin_headers).json()
    assert out["docs"][0]["status"] == "posted" and out["docs"][0]["result"]["tds"] == 2000.0
    assert tds.calls[-1]["tds_amount"] == 2000.0 and tds.calls[-1]["ref"] == "T-1"


# ----------------------------------------------------------------------------- names that are not in Tally: ask once per name

def names(client, headers, bid, **body):
    return client.put(f"/api/imports/{bid}/names", json=body, headers=headers)


def test_a_new_supplier_is_asked_once_and_then_created_for_all_its_bills(client, superadmin_headers, tally):
    rows = [bill(date(2026, 12, 1), "Ravi Steels", "RS-1", "Steel", 1000), bill(date(2026, 12, 2), "Ravi Steels", "RS-2", "Steel", 2000),
            bill(date(2026, 12, 3), "Blue Star", "B-1", "Rent", 10)]
    rep = upload(client, superadmin_headers, "bill", rows).json()
    d = docs_by_ref(rep)
    assert (d["RS-1"]["label"], d["RS-2"]["label"], d["B-1"]["label"]) == ("new", "new", "ready")
    (nn,) = rep["new_names"]
    assert (nn["kind"], nn["name"], nn["docs"], nn["similar"]) == ("party", "Ravi Steels", 2, ["Ravi Steel Traders"])
    r = names(client, superadmin_headers, rep["id"], name="Ravi Steels", action="create", group="Made Up Group")
    assert r.status_code == 422 and "Sundry Creditors" in r.json()["detail"]                   # only groups that exist in Tally
    out = names(client, superadmin_headers, rep["id"], name="Ravi Steels", action="create").json()
    d = docs_by_ref(out)
    assert d["RS-1"]["label"] == d["RS-2"]["label"] == "ready" and out["counts"]["to_post"] == 3
    assert any("will be created in Tally (group Sundry Creditors)" in m["text"] for m in d["RS-1"]["messages"])
    client.post(f"/api/imports/{rep['id']}/post", headers=superadmin_headers)
    calls = {c["ref"]: c for c in tally["bill_calls"]}
    assert calls["RS-1"]["vendor"] == "Ravi Steels" and calls["RS-1"]["vendor_group"] == "Sundry Creditors" and "vendor_group" not in calls["B-1"]
    assert "Ravi Steels" in get_audit_logs(company=CO, action="IMPORT_NEW_NAME", limit=5)[0]["diff_summary"]


def test_a_look_alike_name_needs_a_second_confirmation(client, superadmin_headers, tally):
    rep = upload(client, superadmin_headers, "bill", [bill(date(2026, 12, 1), "Sharma Stationer", "S-1", "Paper", 100)]).json()
    assert rep["new_names"][0]["lookalike"] == "Sharma Stationers"
    out = names(client, superadmin_headers, rep["id"], name="Sharma Stationer", action="create").json()
    doc = out["docs"][0]
    assert doc["label"] == "new" and "looks like 'Sharma Stationers'" in doc["messages"][-1]["text"]
    out = names(client, superadmin_headers, rep["id"], name="Sharma Stationer", action="create", confirm_similar=True).json()
    assert out["docs"][0]["label"] == "ready"
    out = names(client, superadmin_headers, rep["id"], name="Sharma Stationer", action="undo").json()
    assert out["docs"][0]["label"] == "new"                                                    # the choice can be taken back


def test_use_an_existing_name_for_every_bill_and_remember_it(client, superadmin_headers, tally):
    rows = [bill(date(2026, 12, 1), "Sharma Stationer", "S-1", "Paper", 100), bill(date(2026, 12, 2), "Sharma Stationer", "S-2", "Ink", 50)]
    rep = upload(client, superadmin_headers, "bill", rows).json()
    assert names(client, superadmin_headers, rep["id"], name="Sharma Stationer", action="use", use="Nobody").status_code == 422
    out = names(client, superadmin_headers, rep["id"], name="Sharma Stationer", action="use", use="sharma stationers").json()
    assert {x["data"]["party"] for x in out["docs"]} == {"Sharma Stationers"} and out["new_names"] == []
    assert {x["label"] for x in out["docs"]} == {"ready"}
    again = upload(client, superadmin_headers, "bill", [bill(date(2026, 12, 3), "Sharma Stationer", "S-3", "Paper", 1)]).json()
    assert again["docs"][0]["label"] == "ready"                                                 # remembered for the next file


def test_a_new_supplier_without_pan_gets_the_no_pan_rate_and_the_pan_fixes_it(client, superadmin_headers, tds, tally):  # noqa: F811
    rows = [bill(date(2026, 12, 1), "New Builder", "NB-1", "Repairs", 100000, tds="Deduct", section="393(1) Sl. 6(i)(b)")]
    rep = upload(client, superadmin_headers, "bill", rows).json()
    out = names(client, superadmin_headers, rep["id"], name="New Builder", action="create").json()
    doc = out["docs"][0]
    assert doc["label"] == "check" and any("No PAN" in m["text"] for m in doc["messages"]) and doc["result"]["preview"]["tds"] == 20000.0
    assert names(client, superadmin_headers, rep["id"], name="New Builder", action="create", pan="BAD").status_code == 422
    out = names(client, superadmin_headers, rep["id"], name="New Builder", action="create", pan="aaacn1234c").json()
    doc = out["docs"][0]
    assert doc["label"] == "ready" and doc["result"]["preview"]["tds"] == 2000.0                 # 2% with a PAN instead of 20%
    assert out["new_names"][0]["pan"] == "AAACN1234C"


def test_new_customers_and_sales_ledgers_are_asked_once_per_name(client, superadmin_headers, tally):
    rows = [inv(date(2026, 12, 1), "Delhi Tech", None, "Software Sales", 100), inv(date(2026, 12, 2), "Delhi Tech", None, "Sales", 200)]
    rep = upload(client, superadmin_headers, "invoice", rows).json()
    assert [(n["kind"], n["name"], n["docs"]) for n in rep["new_names"]] == [("party", "Delhi Tech", 2), ("ledger", "Software Sales", 1)]
    names(client, superadmin_headers, rep["id"], name="Delhi Tech", action="create")
    out = names(client, superadmin_headers, rep["id"], kind="ledger", name="Software Sales", action="create").json()
    assert {x["label"] for x in out["docs"]} == {"ready"}
    out = client.post(f"/api/imports/{rep['id']}/post", headers=superadmin_headers).json()
    assert out["counts"]["posted"] == 2 and tally["posted_invoices"][0].customer_group == "Sundry Debtors"
    out = client.request("DELETE", f"/api/imports/{rep['id']}", json={"reason": "test"}, headers=superadmin_headers).json()
    assert set(out["undo"]["names_left"]) == {"Delhi Tech", "Software Sales"} and "stay in Tally" in out["undo"]["note"]


# ----------------------------------------------------------------------------- fixing a failed row; Tally in Educational mode

def test_a_fixed_failed_row_is_posted_by_the_normal_post_and_the_old_error_goes(client, superadmin_headers, tally):
    tally["fail"].add("B-1")
    rep = upload(client, superadmin_headers, "bill", [bill(date(2026, 12, 1), "Blue Star", "B-1", "Rent", 10)]).json()
    out = client.post(f"/api/imports/{rep['id']}/post", headers=superadmin_headers).json()
    doc = out["docs"][0]
    assert doc["status"] == "failed" and out["counts"]["to_post"] == 0 and out["counts"]["to_retry"] == 1
    tally["fail"].clear()
    out = client.patch(f"/api/imports/{rep['id']}/docs/{doc['id']}", json={"data": {"date": "2026-12-02"}}, headers=superadmin_headers).json()
    doc = out["docs"][0]
    assert doc["status"] == "waiting" and "message" not in doc["result"] and out["counts"]["to_post"] == 1   # fixed: ready again
    out = client.post(f"/api/imports/{rep['id']}/post", headers=superadmin_headers).json()   # the normal Post, no "try again"
    assert out["docs"][0]["status"] == "posted" and tally["bill_calls"][-1]["date"] == "2026-12-02"


def test_pressing_post_with_nothing_to_post_writes_no_audit_entry(client, superadmin_headers, tally):
    rep = upload(client, superadmin_headers, "bill", [bill(date(2026, 12, 1), "Blue Star", "B-1", "Rent", 10)]).json()
    client.post(f"/api/imports/{rep['id']}/post", headers=superadmin_headers)
    mine = lambda: [x for x in get_audit_logs(company=CO, action="IMPORT_POSTED", limit=50) if rep["id"] in x["diff_summary"]]  # noqa: E731
    assert len(mine()) == 1
    for _ in range(3):
        client.post(f"/api/imports/{rep['id']}/post", headers=superadmin_headers)
    assert len(mine()) == 1


def test_tally_in_educational_mode_is_found_once_and_remembered(client, superadmin_headers, tally, TestingSessionLocal, monkeypatch):
    def edu_create(**kw):
        tally.setdefault("tried", []).append(kw["ref"])
        if kw["date"][8:10] not in ("01", "02", "31"):
            return False, ("Bill date was rejected by Tally Prime. If running Tally in Educational Mode (TallyPrime EDU), vouchers are "
                           "restricted to the 1st, 2nd, or 31st of the month.")
        return True, "posted"
    from backend.app.routers import bills as br
    monkeypatch.setattr(br, "create_bill_transaction", edu_create)
    rows = [bill(date(2026, 12, 14), "Blue Star", "E-1", "Rent", 10), bill(date(2026, 12, 15), "Blue Star", "E-2", "Rent", 10),
            bill(date(2026, 12, 16), "Blue Star", "E-3", "Rent", 10), bill(date(2026, 12, 31), "Blue Star", "E-4", "Rent", 10)]
    rep = upload(client, superadmin_headers, "bill", rows).json()
    out = client.post(f"/api/imports/{rep['id']}/post", params={"limit": 4}, headers=superadmin_headers).json()
    d = docs_by_ref(out)
    assert out["tally_edu"] is True and tally["tried"] == ["E-1", "E-2", "E-4"]              # two refused dates; E-3 not sent
    assert not d["E-1"]["result"]["message"].startswith("Tally is in Educational mode")        # one refusal: maybe only a wrong date
    assert "Tally is in Educational mode" in d["E-2"]["result"]["message"] and "Not sent to Tally" in d["E-3"]["result"]["message"]
    assert d["E-4"]["status"] == "posted"
    again = upload(client, superadmin_headers, "bill", [bill(date(2026, 12, 20), "Blue Star", "E-5", "Rent", 10)]).json()
    assert again["docs"][0]["label"] == "check" and "Educational mode last time" in again["docs"][0]["messages"][0]["text"]
    monkeypatch.setattr(br, "create_bill_transaction", lambda **kw: (True, "posted"))      # a licensed Tally now
    out = client.post(f"/api/imports/{again['id']}/post", headers=superadmin_headers).json()
    assert out["docs"][0]["status"] == "posted" and out["tally_edu"] is False               # the mark is cleared by itself
    with TestingSessionLocal() as db:
        db.query(AppSetting).filter(AppSetting.key.like("tally_edu|%")).delete(synchronize_session=False)
        db.commit()


def test_create_all_allows_only_names_with_nothing_like_them_and_two_spellings_are_joined(client, superadmin_headers, tally):
    rows = [bill(date(2026, 12, 1), "Kaveri Agencies", "K-1", "Paper", 100), bill(date(2026, 12, 1), "Kaveri Agencies", "K-2", "Ink", 50),
            bill(date(2026, 12, 2), "Zenith Plastics", "Z-1", "Paper", 10),
            bill(date(2026, 12, 2), "AADHITH.M", "A-1", "Paper", 10), bill(date(2026, 12, 2), "Aadhith M", "A-2", "Paper", 20),
            bill(date(2026, 12, 3), "Ravi Steels", "RS-1", "Steel", 1000),          # like 'Ravi Steel Traders' in Tally
            bill(date(2026, 12, 3), "Sharma Stationer", "S-1", "Paper", 100)]       # looks like 'Sharma Stationers'
    rep = upload(client, superadmin_headers, "bill", rows).json()
    nn = {n["name"]: n for n in rep["new_names"]}
    assert nn["AADHITH.M"]["twins"] == ["Aadhith M"] and nn["Kaveri Agencies"]["twins"] == []
    r = client.put(f"/api/imports/{rep['id']}/names/all", json={"group": "Made Up Group"}, headers=superadmin_headers)
    assert r.status_code == 422
    out = client.put(f"/api/imports/{rep['id']}/names/all", json={}, headers=superadmin_headers).json()
    assert out["created_names"] == 2
    nn = {n["name"]: n for n in out["new_names"]}
    assert {k for k, n in nn.items() if n.get("create")} == {"Kaveri Agencies", "Zenith Plastics"}
    assert nn["Kaveri Agencies"]["group"] == "Sundry Creditors"
    d = docs_by_ref(out)
    assert (d["K-1"]["label"], d["K-2"]["label"], d["Z-1"]["label"]) == ("ready", "ready", "ready")
    assert {d[r]["label"] for r in ("A-1", "A-2", "RS-1", "S-1")} == {"new"}                   # left to decide one by one
    assert "2 new suppliers allowed at once" in get_audit_logs(company=CO, action="IMPORT_NEW_NAME", limit=1)[0]["diff_summary"]
    # one spelling for both: then it is safe and is created by the next 'create all'
    assert names(client, superadmin_headers, rep["id"], name="AADHITH.M", action="merge", use="Nobody").status_code == 422
    out = names(client, superadmin_headers, rep["id"], name="AADHITH.M", action="merge", use="Aadhith M").json()
    assert {x["data"]["party"] for x in out["docs"] if x["data"]["ref"] in ("A-1", "A-2")} == {"Aadhith M"}
    nn = {n["name"]: n for n in out["new_names"]}
    assert "AADHITH.M" not in nn and nn["Aadhith M"]["docs"] == 2 and nn["Aadhith M"]["twins"] == []
    out = client.put(f"/api/imports/{rep['id']}/names/all", json={}, headers=superadmin_headers).json()
    assert out["created_names"] == 1 and {docs_by_ref(out)[r]["label"] for r in ("A-1", "A-2")} == {"ready"}


def test_a_date_before_the_books_begin_is_not_taken_for_educational_mode(client, superadmin_headers, tally, TestingSessionLocal, monkeypatch):
    # a licensed Tally whose books begin on 1 April 2026: 27 March is 'Out of Range', the April dates post
    def create(**kw):
        tally.setdefault("tried", []).append(kw["ref"])
        if kw["date"] < "2026-04-01":
            return False, "Voucher date '2026-03-27' was rejected by Tally Prime for 'QA'. The date 27-3-2026 is Out of Range! Check that the "                           "date is not before the company's 'Books beginning from' date ... In Educational Mode (TallyPrime EDU) only the 1st ..."
        return True, "posted"
    from backend.app.routers import bills as br
    monkeypatch.setattr(br, "create_bill_transaction", create)
    rows = [bill(date(2026, 3, 27), "Blue Star", "M-1", "Rent", 10), bill(date(2026, 4, 13), "Blue Star", "M-2", "Rent", 10),
            bill(date(2026, 4, 15), "Blue Star", "M-3", "Rent", 10)]
    rep = upload(client, superadmin_headers, "bill", rows).json()
    out = client.post(f"/api/imports/{rep['id']}/post", params={"limit": 3}, headers=superadmin_headers).json()
    d = docs_by_ref(out)
    assert tally["tried"] == ["M-1", "M-2", "M-3"] and out["tally_edu"] is False             # every bill was sent to Tally
    assert d["M-1"]["status"] == "failed" and "Out of Range" in d["M-1"]["result"]["message"]
    assert "Tally is in Educational mode" not in d["M-1"]["result"]["message"]
    assert d["M-2"]["status"] == d["M-3"]["status"] == "posted"
    with TestingSessionLocal() as db:
        assert db.get(AppSetting, "tally_edu|" + CO.lower()).value == "0"                     # licensed: shown by the 13th posting
        db.query(AppSetting).filter(AppSetting.key.like("tally_edu|%")).delete(synchronize_session=False)
        db.commit()


def test_a_date_before_the_books_begin_is_flagged_before_anything_is_posted(client, superadmin_headers, tally, monkeypatch):
    from backend.app.services import tally_gateway as tg
    monkeypatch.setattr(tg, "fetch_books_from", lambda company: "2026-04-01")
    rows = [bill(date(2026, 3, 27), "Blue Star", "B-1", "Rent", 10), bill(date(2026, 4, 1), "Blue Star", "B-2", "Rent", 10)]
    d = docs_by_ref(upload(client, superadmin_headers, "bill", rows).json())
    assert d["B-1"]["label"] == "problem"
    assert "27-03-2026 is before this company's books begin (01-04-2026)" in str(d["B-1"]["messages"])
    assert d["B-2"]["label"] != "problem"                                                    # the first day of the books is fine
    monkeypatch.setattr(tg, "fetch_books_from", lambda company: "")                          # Tally says nothing: no new rule
    assert docs_by_ref(upload(client, superadmin_headers, "bill", rows).json())["B-1"]["label"] != "problem"


def test_the_invoice_file_has_a_tally_group_and_an_older_file_without_it_is_still_read():
    heads = old_headings("invoice")
    assert heads[-2:] == ["Tally group (new sales ledger)", "Customer GST number"]
    row = inv(date(2026, 12, 2), "Asha Stores", None, "Sales", 100)
    wb = load_workbook(io.BytesIO(xlsx("invoice", [row])))
    wb["Invoices"].delete_cols(len(heads))                      # a file made before the column existed
    buf = io.BytesIO()
    wb.save(buf)
    old = ei.read_rows(buf.getvalue(), "invoice")
    assert ei.group_docs("invoice", old)[0]["lines"][0]["group"] == "Sales Accounts"
    filled = [{**old[0], "ledger_group": "Indirect Incomes"}]
    assert ei.group_docs("invoice", filled)[0]["lines"][0]["group"] == "Indirect Incomes"


def test_edit_to_duplicate_bill_no_in_same_batch_and_skip_restore_and_repeated_line_warning(client, superadmin_headers, tally):
    rows = [
        bill(date(2026, 12, 2), "Blue Star", "OLD-1", "Rent", 500),            # duplicate of Tally's OLD-1 -> Problem
        bill(date(2026, 12, 3), "Blue Star", "B-NEW", "Rent", 600),
        bill(date(2026, 12, 3), "Blue Star", "B-NEW", "Rent", 600),            # repeated identical item + amount -> Check
        bill(date(2026, 12, 4), "Ravi Steel Traders", "B-NEW", "Steel", 700, group="Purchase Accounts"),  # different supplier, same ref -> ok
    ]
    rep = upload(client, superadmin_headers, "bill", rows).json()
    d = docs_by_ref(rep)
    assert d["OLD-1"]["label"] == "problem" and rep["counts"]["problem"] == 1
    assert any(doc["data"]["party"] == "Blue Star" and doc["data"]["ref"] == "B-NEW" and doc["label"] == "check"
               and "repeat the same item and amount" in str(doc["messages"]) for doc in rep["docs"])
    assert any(doc["data"]["party"] == "Ravi Steel Traders" and doc["data"]["ref"] == "B-NEW" and doc["label"] == "ready"
               for doc in rep["docs"])

    # Editing OLD-1 to B-NEW for Blue Star (same supplier in batch) flags both clashing waiting rows Problem
    dup_edit = client.patch(
        f"/api/imports/{rep['id']}/docs/{d['OLD-1']['id']}",
        json={"data": {"ref": "B-NEW"}},
        headers=superadmin_headers,
    )
    assert dup_edit.status_code == 200
    edited_doc = next(x for x in dup_edit.json()["docs"] if x["id"] == d["OLD-1"]["id"])
    assert edited_doc["label"] == "problem" and dup_edit.json()["counts"]["problem"] == 2
    assert "used on another line" in str(edited_doc["messages"])

    # Restore OLD-1 back to OLD-1 -> original Blue Star B-NEW becomes Check again; post the 2 valid bills
    client.patch(f"/api/imports/{rep['id']}/docs/{d['OLD-1']['id']}", json={"data": {"ref": "OLD-1"}}, headers=superadmin_headers)
    posted = client.post(f"/api/imports/{rep['id']}/post", headers=superadmin_headers).json()
    assert posted["counts"]["posted"] == 2 and posted["counts"]["problem"] == 1

    # Editing OLD-1 to clash with the ALREADY-POSTED Blue Star B-NEW flags it Problem ("already posted in this import")
    still_dup = client.patch(
        f"/api/imports/{rep['id']}/docs/{d['OLD-1']['id']}",
        json={"data": {"ref": "B-NEW"}},
        headers=superadmin_headers,
    ).json()
    still_doc = next(x for x in still_dup["docs"] if x["id"] == d["OLD-1"]["id"])
    assert still_doc["label"] == "problem"
    assert "already posted in this import" in str(still_doc["messages"])

    # Skip clears the Problem counter cleanly and records Skipped in the Result Excel; Restore brings it back
    skipped = client.patch(
        f"/api/imports/{rep['id']}/docs/{d['OLD-1']['id']}",
        json={"skip": True},
        headers=superadmin_headers,
    )
    assert skipped.status_code == 200
    sk_body = skipped.json()
    assert sk_body["counts"]["problem"] == 0 and sk_body["counts"]["skipped"] == 1
    assert next(x for x in sk_body["docs"] if x["id"] == d["OLD-1"]["id"])["status"] == "skipped"

    wb = load_workbook(io.BytesIO(client.get(f"/api/imports/{rep['id']}/result", headers=superadmin_headers).content))
    vals = [r for r in wb["Result"].iter_rows(values_only=True) if r and isinstance(r[0], int)]
    assert any(r[0] == 2 and r[9] == "Skipped" for r in vals)

    restored = client.patch(
        f"/api/imports/{rep['id']}/docs/{d['OLD-1']['id']}",
        json={"skip": False},
        headers=superadmin_headers,
    )
    assert restored.status_code == 200
    rs_body = restored.json()
    assert rs_body["counts"]["skipped"] == 0 and rs_body["counts"]["problem"] == 1
