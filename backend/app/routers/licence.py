"""Whether TallyPrime's licence allows TallyFlow to be used."""

from __future__ import annotations

from fastapi import APIRouter

from backend.app.services import licence

router = APIRouter(prefix="/api/licence", tags=["Licence"])


@router.get("")
def get_licence() -> dict:
    """Public: `blocked` is true when TallyPrime is in Educational mode (always asked afresh)."""
    return {"blocked": licence.blocked(), "message": licence.MESSAGE}
