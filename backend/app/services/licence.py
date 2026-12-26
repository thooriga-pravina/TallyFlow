"""TallyFlow works only with a licensed TallyPrime, never with its Educational mode.

Tally is asked directly ($$LicenseInfo:IsEducationalMode, which needs no open company). When it cannot answer (closed or
busy) the last answer is kept, so a busy Tally neither locks a licensed user out nor lets an Educational one in.
"""

from __future__ import annotations

import os
import re
import threading
import time
from typing import Optional

from src import tally_connection
from src.app_paths import is_frozen
from src.tally_service import check_tally_online, send_tally_xml

MESSAGE = ("Your TallyPrime is running in Educational mode. TallyFlow works only with a licensed TallyPrime. "
           "Activate your licence in TallyPrime, then click Check again.")
CODE = "tally_edu"

_QUERY = (b"<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Function</TYPE>"
          b"<ID>$$LicenseInfo</ID></HEADER><BODY><DESC><FUNCPARAMLIST><PARAM>IsEducationalMode</PARAM>"
          b"</FUNCPARAMLIST></DESC></BODY></ENVELOPE>")

_lock = threading.Lock()
_last: dict = {"at": 0.0, "where": None, "edu": None}


def check_is_off() -> bool:
    """A switch for developers testing against an Educational Tally. The installed app ignores it."""
    return os.environ.get("TALLYFLOW_ALLOW_EDU") == "1" and not is_frozen()


def _ask() -> Optional[bool]:
    """True = Educational, False = licensed, None = Tally did not say."""
    if not check_tally_online():
        return None
    found = re.search(r'<RESULT TYPE="Logical">\s*(Yes|No)\s*</RESULT>', send_tally_xml(_QUERY, timeout=10))
    return None if not found else found.group(1) == "Yes"


def is_educational(max_age: float = 0.0) -> Optional[bool]:
    """The chosen Tally's mode; an answer newer than `max_age` seconds is reused."""
    with _lock:
        where = tally_connection.get_active()
        if _last["where"] != where:
            _last.update(at=0.0, where=where, edu=None)
        if _last["edu"] is None or time.monotonic() - _last["at"] >= max_age:
            answer = _ask()
            if answer is not None:
                _last.update(at=time.monotonic(), edu=answer)
        return _last["edu"]


def blocked(max_age: float = 0.0) -> bool:
    return not check_is_off() and is_educational(max_age) is True
