"""GST numbers (GSTIN) of vendors and customers. Tally's ledger is the only place they are stored."""

from __future__ import annotations

import re

_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
# state code, PAN (5 letters, 4 digits, 1 letter), registration number, 'Z' (or a letter / digit), check character
_SHAPE = re.compile(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]{3}")


def check_character(first14: str) -> str:
    total = 0
    for i, ch in enumerate(first14):
        product = _CHARS.index(ch) * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    return _CHARS[(36 - total % 36) % 36]


def clean(value: str | None) -> str:
    """The GSTIN without spaces, in capitals ('' for none). ValueError with a plain reason when it is mistyped."""
    text = "".join(str(value or "").split()).upper()
    if not text:
        return ""
    if len(text) != 15:
        raise ValueError(f"A GST number has 15 characters; this one has {len(text)}.")
    if not _SHAPE.fullmatch(text):
        raise ValueError("This is not the pattern of a GST number (for example 27AAPFU0939F1ZV). Check what you typed.")
    if check_character(text[:14]) != text[14]:
        raise ValueError("This GST number has a typing mistake: its last character does not match the rest.")
    return text


def save_after_posting(company: str, party: str, value: str | None) -> str:
    """Put the GST number typed for a NEW vendor / customer on the ledger the posting has just made.

    Never overwrites a number already in Tally and never fails the posting: returns a note to add to the message."""
    if not value:
        return ""
    try:
        from backend.app.services import tally_gateway
        ok, why = tally_gateway.set_party_gstin_transaction(company, party, value, only_if_missing=True)
    except Exception as exc:  # noqa: BLE001 - the voucher is already in Tally
        ok, why = False, str(getattr(exc, "detail", exc))
    return "" if ok else f" The GST number could not be saved ({why}); add it again from the same screen."
