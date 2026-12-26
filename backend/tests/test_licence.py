"""TallyFlow refuses to work while TallyPrime is in Educational mode."""

from __future__ import annotations

import pytest

from backend.app.services import licence

YES = '<ENVELOPE><BODY><DATA><RESULT TYPE="Logical">Yes</RESULT></DATA></BODY></ENVELOPE>'
NO = YES.replace("Yes", "No")


@pytest.fixture
def tally(monkeypatch):
    """A pretend Tally: set `reply` / `online`."""
    state = {"reply": YES, "online": True}
    monkeypatch.delenv("TALLYFLOW_ALLOW_EDU", raising=False)
    monkeypatch.setattr(licence, "check_tally_online", lambda *a, **k: state["online"])
    monkeypatch.setattr(licence, "send_tally_xml", lambda *a, **k: state["reply"])
    licence._last.update(at=0.0, where=None, edu=None)
    yield state
    licence._last.update(at=0.0, where=None, edu=None)


def test_educational_tally_blocks_reading_and_saving(client, superadmin_headers, tally):
    for method, path in (("get", "/api/companies"), ("post", "/api/bills"), ("delete", "/api/imports/x")):
        r = client.request(method.upper(), path, headers=superadmin_headers, json={})
        assert r.status_code == 423, path
        assert r.json()["detail"]["code"] == "tally_edu"
    assert client.get("/api/licence").json()["blocked"] is True


def test_sign_in_health_and_connection_stay_open(client, superadmin_headers, tally):
    for path in ("/api/health", "/api/auth/me", "/api/licence"):
        assert client.get(path, headers=superadmin_headers).status_code == 200, path


def test_licensed_tally_works_again_without_restart(client, superadmin_headers, tally):
    assert client.get("/api/licence").json()["blocked"] is True
    tally["reply"] = NO
    assert client.get("/api/licence").json()["blocked"] is False
    assert client.get("/api/audit/logs", headers=superadmin_headers).status_code != 423


def test_busy_or_closed_tally_keeps_the_last_answer(tally):
    assert licence.blocked() is True
    tally["reply"] = "<RESPONSE><STATUS>Failed</STATUS></RESPONSE>"
    assert licence.blocked() is True
    tally["online"] = False
    assert licence.blocked() is True


def test_closed_tally_is_not_taken_for_educational(tally):
    tally["online"] = False
    assert licence.blocked() is False


def test_developer_switch_is_ignored_by_the_installed_app(tally, monkeypatch):
    monkeypatch.setenv("TALLYFLOW_ALLOW_EDU", "1")
    assert licence.blocked() is False
    monkeypatch.setattr(licence, "is_frozen", lambda: True)
    assert licence.blocked() is True
