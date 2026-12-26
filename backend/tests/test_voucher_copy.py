"""The local copy of Tally's vouchers must always match what a full read would give."""

from __future__ import annotations

import re

import pytest

from src import voucher_copy
from src.tally_service import _vendor_vouchers_query

QUERY = _vendor_vouchers_query("Test Co")


class FakeTally:
    def __init__(self):
        self.vouchers, self.vch, self.mst, self.guid, self.asked, self.fail = {}, 0, 5, "g1", [], None

    def add(self, mid, text="x"):
        self.vch += 1
        self.vouchers[mid] = (self.vch, text)

    def delete(self, mid):
        self.vch += 2
        del self.vouchers[mid]

    def send(self, query, host=None, port=None, timeout=15):
        q = query.decode()
        kind = "marker" if "TFMarker" in q else "changed" if "TFNewer" in q else "ids" if "<FETCH>MasterID,AlterID</FETCH>" in q else "full"
        self.asked.append(kind)
        if kind == self.fail:
            return "<RESPONSE><STATUS>Failed</STATUS><LINEERROR>timed out</LINEERROR></RESPONSE>"
        if kind == "marker":
            return (f'<E><GUID TYPE="String">{self.guid}</GUID><ALTVCHID TYPE="Number"> {self.vch}</ALTVCHID>'
                    f'<ALTMSTID TYPE="Number"> {self.mst}</ALTMSTID></E>')
        since = int(re.search(r"\$AlterID &gt; (\d+)", q).group(1)) if kind == "changed" else 0
        body = "".join(f"<VOUCHER><DATE>20260401</DATE><MASTERID> {m}</MASTERID><ALTERID> {a}</ALTERID><NARRATION>{t}</NARRATION></VOUCHER>"
                       for m, (a, t) in self.vouchers.items() if a > since)
        return f"<ENVELOPE><COLLECTION>{body}</COLLECTION></ENVELOPE>"


@pytest.fixture
def tally():
    voucher_copy.clear()
    t = FakeTally()
    for mid in (1, 2, 3):
        t.add(mid, f"v{mid}")
    yield t
    voucher_copy.clear()


def read(t):
    t.asked.clear()
    root = voucher_copy.vouchers_root("Test Co", t.send, QUERY, "h", 9000)
    return {int(v.findtext("MASTERID")): v.findtext("NARRATION") for v in root.iter("VOUCHER")}


def truth(t):
    return {m: text for m, (_, text) in t.vouchers.items()}


def test_unchanged_company_is_not_read_again(tally):
    assert read(tally) == truth(tally) and tally.asked == ["marker", "full"]
    assert read(tally) == truth(tally) and tally.asked == ["marker"]


def test_new_and_edited_entries_are_the_only_ones_read(tally):
    read(tally)
    tally.add(4, "new")
    tally.add(5, "new too")
    assert read(tally) == truth(tally) and tally.asked == ["marker", "changed"]
    tally.add(2, "edited")
    assert read(tally) == truth(tally) and tally.asked == ["marker", "changed"]


def test_a_deleted_entry_leaves_the_copy(tally):
    read(tally)
    tally.delete(2)
    assert read(tally) == truth(tally) and tally.asked == ["marker", "changed", "ids"]
    tally.add(4)
    tally.delete(4)
    tally.add(6)
    assert read(tally) == truth(tally)


@pytest.mark.parametrize("change", ["master", "company", "rewound"])
def test_anything_odd_reads_everything(tally, change):
    read(tally)
    if change == "master":
        tally.mst += 1
    elif change == "company":
        tally.guid = "g2"
    else:
        tally.vch -= 1
    assert read(tally) == truth(tally) and tally.asked == ["marker", "full"]


@pytest.mark.parametrize("step", ["changed", "ids"])
def test_a_failed_step_never_serves_the_old_copy(tally, step):
    read(tally)
    tally.delete(1)
    tally.add(9)
    tally.fail = step
    assert read(tally) == truth(tally) and tally.asked[-1] == "full"


def test_a_failed_full_read_is_not_remembered(tally):
    tally.fail = "full"
    assert read(tally) == {}
    tally.fail = None
    assert read(tally) == truth(tally)


def test_no_change_numbers_means_no_copy(tally):
    tally.fail = "marker"
    assert read(tally) == truth(tally)
    assert read(tally) == truth(tally) and tally.asked == ["marker", "full"]


def test_full_check_now_and_then(tally, monkeypatch):
    read(tally)
    monkeypatch.setattr(voucher_copy, "FULL_EVERY", 0)
    assert read(tally) == truth(tally) and tally.asked == ["marker", "full"]
