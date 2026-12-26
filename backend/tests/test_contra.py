"""Contra: cash deposit, cash withdrawal and bank transfer."""

from __future__ import annotations

import pytest

from backend.app.services import contra, tally_gateway
from src import tally_service

CO = "Contra Co"


@pytest.fixture
def tally(monkeypatch):
    """A pretend Tally with one cash account and two banks; `posted` / `deleted` record what was sent."""
    state = {"posted": [], "deleted": [], "ok": True}
    monkeypatch.setattr(tally_gateway, "ensure_tally_online", lambda *a, **k: True)
    monkeypatch.setattr(tally_gateway, "fetch_books_from", lambda c: "2026-04-01")
    monkeypatch.setattr(tally_gateway, "fetch_masters", lambda c: {"bank_ledgers": ["HDFC", "SBI"], "cash": ["Cash"]})

    def post(company, date, bank, direction, amount, ledger, **kw):
        state["posted"].append({"bank": bank, "direction": direction, "amount": amount, "ledger": ledger, **kw})
        return {"success": state["ok"], "master_id": "77" if state["ok"] else None, "message": "" if state["ok"] else "no"}

    def delete(company, date, vch_type, number, **kw):
        state["deleted"].append((vch_type, kw.get("master_id")))
        return {"success": True}

    monkeypatch.setattr(tally_service, "post_bank_entry", post)
    monkeypatch.setattr(tally_service, "delete_single_voucher", delete)
    monkeypatch.setattr(tally_gateway, "execute_tally_write", lambda f, *a, **k: f(*a, **k))
    return state


def body(kind, source, target, amount=500, **extra):
    return {"company": CO, "kind": kind, "date": "2026-04-02", "from_account": source, "to_account": target, "amount": amount, **extra}


@pytest.mark.parametrize("kind,source,target,bank,direction,other", [
    ("deposit", "Cash", "HDFC", "HDFC", "in", "Cash"),          # Dr HDFC, Cr Cash
    ("withdraw", "HDFC", "cash", "HDFC", "out", "Cash"),        # Dr Cash, Cr HDFC
    ("transfer", "HDFC", "SBI", "HDFC", "out", "SBI"),          # Dr SBI, Cr HDFC
])
def test_each_kind_is_one_contra_the_right_way_round(client, superadmin_headers, tally, kind, source, target, bank, direction, other):
    r = client.post("/api/contra", json=body(kind, source, target), headers=superadmin_headers)
    assert r.status_code == 201, r.text
    sent = tally["posted"][-1]
    assert (sent["bank"], sent["direction"], sent["ledger"], sent["contra"], sent["amount"]) == (bank, direction, other, True, 500)
    got = client.get("/api/contra", params={"company": CO, "kind": kind}, headers=superadmin_headers).json()
    assert got["items"][0]["id"] == r.json()["id"] and got["accounts"] == {"bank": ["HDFC", "SBI"], "cash": ["Cash"]}


@pytest.mark.parametrize("change,says", [
    (body("deposit", "HDFC", "SBI"), "cash account"),
    (body("withdraw", "HDFC", "SBI"), "cash account"),
    (body("transfer", "HDFC", "HDFC"), "same account"),
    (body("transfer", "HDFC", "Some Supplier"), "bank account"),
    (body("transfer", "HDFC", "SBI", date="2026-03-01"), "books of"),
])
def test_wrong_entries_never_reach_tally(client, superadmin_headers, tally, change, says):
    r = client.post("/api/contra", json=change, headers=superadmin_headers)
    assert r.status_code == 422 and says in r.json()["detail"], r.text
    assert tally["posted"] == []


def test_refused_by_tally_is_not_listed(client, superadmin_headers, tally):
    tally["ok"] = False
    before = client.get("/api/contra", params={"company": CO, "kind": "transfer"}, headers=superadmin_headers).json()["items"]
    r = client.post("/api/contra", json=body("transfer", "SBI", "HDFC", 9), headers=superadmin_headers)
    assert r.status_code == 400
    assert client.get("/api/contra", params={"company": CO, "kind": "transfer"}, headers=superadmin_headers).json()["items"] == before


def test_delete_removes_that_contra_by_its_tally_id_only_once(client, superadmin_headers, tally):
    made = client.post("/api/contra", json=body("deposit", "Cash", "SBI", 42), headers=superadmin_headers).json()
    url = f"/api/contra/{made['id']}"
    r = client.request("DELETE", url, json={"company": CO, "reason": "typo"}, headers=superadmin_headers)
    assert r.status_code == 200 and tally["deleted"] == [("Contra", "77")]
    assert client.request("DELETE", url, json={"company": CO}, headers=superadmin_headers).status_code == 409
