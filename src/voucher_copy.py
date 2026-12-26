"""A copy of each company's vouchers, so Tally is not read in full again and again.

Before every use Tally is asked for the company's "last change" numbers (a few milliseconds):

* nothing changed           -> the copy is used as it is;
* entries added or edited   -> only those are read (``$AlterID`` above the last one seen);
* numbers are missing       -> something may have been deleted: the list of ids is compared;
* a master (ledger, ...) changed, or anything looks odd -> everything is read again.

Everything is also read again every ``FULL_EVERY`` seconds. The copy lives in memory only.
"""

from __future__ import annotations

import re
import threading
import time
import xml.etree.ElementTree as ET
from typing import Callable, Dict, Optional, Tuple

FULL_EVERY = 600.0

Send = Callable[..., str]

_copies: Dict[Tuple, dict] = {}
_locks: Dict[Tuple, threading.Lock] = {}
_guard = threading.Lock()


def clear() -> None:
    """Forget every copy: the next read asks Tally for everything."""
    _copies.clear()


def _marker_query(full_query: bytes) -> bytes:
    head = full_query[:full_query.index(b"<TDL>")].replace(b"<ID>VendorVouchers</ID>", b"<ID>TFMarker</ID>")
    return head + (b'<TDL><TDLMESSAGE><COLLECTION NAME="TFMarker"><TYPE>Company</TYPE><FETCH>Name,GUID,AltVchId,AltMstId</FETCH>'
                   b'<FILTERS>TFThisCompany</FILTERS></COLLECTION><SYSTEM TYPE="Formulae" NAME="TFThisCompany">$Name = ##SVCURRENTCOMPANY</SYSTEM>'
                   b"</TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>")


def _marker(reply: str) -> Optional[Tuple[str, int, int]]:
    """(company GUID, last voucher change, last master change), or None when Tally did not say."""
    found = [re.search(rf"<{tag}[^>]*>\s*([^<]*?)\s*</{tag}>", reply) for tag in ("GUID", "ALTVCHID", "ALTMSTID")]
    if not all(found):
        return None
    guid, vch, mst = (m.group(1) for m in found)
    return (guid, int(vch), int(mst)) if vch.isdigit() and mst.isdigit() else None


def _vouchers(reply: str) -> Optional[Dict[str, ET.Element]]:
    """{MasterID: voucher} of a good reply; None when the reply is a failure or cannot be read."""
    if "<LINEERROR>" in reply or "<COLLECTION" not in reply:
        return None
    try:
        root = ET.fromstring(reply)
    except ET.ParseError:
        return None
    out = {}
    for v in root.iter("VOUCHER"):
        mid = (v.findtext("MASTERID") or "").strip()
        if mid:
            out[mid] = v
    return out


def _as_root(items: Dict[str, ET.Element]) -> ET.Element:
    root = ET.Element("ENVELOPE")
    root.extend(sorted(items.values(), key=lambda v: ((v.findtext("DATE") or "").strip(), int((v.findtext("MASTERID") or "0").strip() or 0))))
    return root


def _update(copy: dict, newest: int, send: Send, full_query: bytes, host, port, timeout: int) -> bool:
    """Bring the copy up to change number `newest`. False = read everything instead."""
    since = copy["vch"]
    changed_query = (full_query.replace(b"</FETCH>", b"</FETCH><FILTERS>TFNewer</FILTERS>")
                     .replace(b"</COLLECTION>", b'</COLLECTION><SYSTEM TYPE="Formulae" NAME="TFNewer">$AlterID &gt; %d</SYSTEM>' % since))
    changed = _vouchers(send(changed_query, host, port, timeout=timeout))
    if changed is None:
        return False
    items = dict(copy["items"])
    items.update(changed)
    seen = {int(a) for v in changed.values() if (a := (v.findtext("ALTERID") or "").strip()).isdigit()}
    if not seen.issuperset(range(since + 1, newest + 1)):       # a change number without a voucher: perhaps a deletion
        ids_query = re.sub(rb"<FETCH>.*?</FETCH>", b"<FETCH>MasterID,AlterID</FETCH>", full_query, flags=re.S)
        ids = _vouchers(send(ids_query, host, port, timeout=timeout))
        if ids is None or any(mid not in items for mid in ids):
            return False
        items = {mid: v for mid, v in items.items() if mid in ids}
    copy.update(items=items, vch=newest)
    return True


def vouchers_root(company: str, send: Send, full_query: bytes, host: str | None, port: int | None, timeout: int = 60) -> ET.Element:
    """All vouchers of `company` as `full_query` would return them, reading as little from Tally as possible."""
    key = (host, port, company.strip().lower())
    with _guard:
        lock = _locks.setdefault(key, threading.Lock())
    with lock:
        mark = _marker(send(_marker_query(full_query), host, port, timeout=timeout))
        copy = _copies.get(key)
        if (mark and copy and copy["guid"] == mark[0] and copy["mst"] == mark[2] and mark[1] >= copy["vch"]
                and time.monotonic() - copy["full_at"] < FULL_EVERY):
            if mark[1] == copy["vch"] or _update(copy, mark[1], send, full_query, host, port, timeout):
                return _as_root(copy["items"])
        _copies.pop(key, None)
        reply = send(full_query, host, port, timeout=timeout)
        items = _vouchers(reply) if mark else None
        if items is None:                      # Tally cannot give change numbers, or the read failed: keep nothing
            return ET.fromstring(reply)
        # The numbers were read before the vouchers, so a change made in between is read again next time.
        _copies[key] = {"guid": mark[0], "vch": mark[1], "mst": mark[2], "items": items, "full_at": time.monotonic()}
        return _as_root(items)
