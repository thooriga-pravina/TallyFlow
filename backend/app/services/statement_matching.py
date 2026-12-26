"""Which payment settled which bill, for one supplier (Supplier Statements and Reports).

Pass 1 uses Tally's bill-wise allocation (or, without one, the bill number in the
narration); pass 2 spreads payments with no target over the remaining bills, oldest first.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from backend.app.schemas import BillJourneyItem, PaymentDisbursementDetail


def _calculate_days_diff(start_date_str: str, end_date_str: str) -> Optional[int]:
    """Calculate day difference between two Tally date strings (YYYYMMDD or YYYY-MM-DD)."""
    try:
        clean_start = str(start_date_str).replace("-", "")[:8]
        clean_end = str(end_date_str).replace("-", "")[:8]
        if len(clean_start) == 8 and len(clean_end) == 8:
            d1 = datetime.strptime(clean_start, "%Y%m%d")
            d2 = datetime.strptime(clean_end, "%Y%m%d")
            return max(0, (d2 - d1).days)
    except Exception:
        pass
    return None


def match_bills_and_payments(
    bills_raw: List[Dict[str, Any]], payments_raw: List[Dict[str, Any]]
) -> Tuple[List[BillJourneyItem], List[PaymentDisbursementDetail]]:
    """(one item per bill with the payments that settled it, payments left over = advances)."""
    def _payment_explicitly_matches_bill(p: dict, b_vch: str, b_ref: str) -> bool:
        p_ref = str(p.get("ref", "")).strip().lower()
        p_narr = str(p.get("narration", "")).lower()
        p_allocs = [str(a.get("name", "")).strip().lower() for a in p.get("allocations", []) if isinstance(a, dict)]
        cand_keys = []
        if b_vch and b_vch != "N/A":
            cand_keys.append(b_vch.lower())
        if b_ref and b_ref != "N/A":
            cand_keys.append(b_ref.lower())
        cand_keys = [k for k in cand_keys if k]
        # Tally's own bill-wise allocation is the truth: when the payment names a bill there,
        # only that name counts (a narration "QV-33585" must never match bill "QV-3").
        named = [a for a in p_allocs if a and a not in ("on account", "advance", "n/a", "none")]
        if named:
            return any(k in named for k in cand_keys)
        for k in cand_keys:
            if p_ref == k:
                return True
            end = r"(?![\w/-])"  # the bill number must end here, not continue ("qv-3" vs "qv-33585")
            pat = rf"(?:against bill:\s*|#|inv:\s*){re.escape(k)}{end}"
            if re.search(pat, p_narr):
                return True
        return False

    def _payment_has_explicit_target_for_other(p: dict, b_vch: str, b_ref: str) -> bool:
        p_allocs = [str(a.get("name", "")).strip() for a in p.get("allocations", []) if isinstance(a, dict) and a.get("name")]
        target = p_allocs[0] if p_allocs else ""
        if not target:
            p_narr = str(p.get("narration", ""))
            if "[Against Bill: " in p_narr:
                target = p_narr.split("[Against Bill: ")[1].split("]")[0].strip()
        if not target:
            target = str(p.get("ref", "")).strip()
        if not target or target.lower() in ["n/a", "none", "", "general", "advance"]:
            return False
        curr_keys = [k.lower() for k in [b_vch, b_ref] if k and k != "N/A"]
        return target.lower() not in curr_keys

    payment_remaining = [float(p.get("paid_amount") or p.get("amount") or 0.0) for p in payments_raw]
    bill_matched_payments: Dict[int, List[PaymentDisbursementDetail]] = {idx: [] for idx in range(len(bills_raw))}
    bill_paid_amounts: Dict[int, float] = {idx: 0.0 for idx in range(len(bills_raw))}

    # Pass 1: Global Explicit Matching for ALL bills first (with exact allocation balance tracking)
    for b_idx, b in enumerate(bills_raw):
        b_vch = str(b.get("voucher_no", "N/A")).strip()
        b_ref = str(b.get("ref", "")).strip() or b_vch
        b_amt = float(b.get("bill_amount") or b.get("amount") or 0.0)
        needed = max(0.0, b_amt - bill_paid_amounts[b_idx])

        for p_idx, p in enumerate(payments_raw):
            if payment_remaining[p_idx] <= 0.001 or needed <= 0.001:
                continue
            if _payment_explicitly_matches_bill(p, b_vch, b_ref):
                take = min(needed, payment_remaining[p_idx])
                named = [a for a in p.get("allocations", []) if isinstance(a, dict) and a.get("name")]
                if len(named) > 1:   # one payment for several bills: this bill gets only what Tally marked against it
                    mine = {k.lower() for k in (b_vch, b_ref) if k and k != "N/A"}
                    share = sum(float(a.get("amount") or 0) for a in named if str(a["name"]).strip().lower() in mine)
                    if share > 0:
                        take = min(take, share)
                payment_remaining[p_idx] -= take
                bill_paid_amounts[b_idx] += take
                needed -= take
                p_ref_val = str(p.get("ref", "")).strip()
                p_narr_val = str(p.get("narration", ""))
                bill_matched_payments[b_idx].append(
                    PaymentDisbursementDetail(
                        voucher_no=str(p.get("voucher_no", "N/A")),
                        date=str(p.get("date", "N/A")),
                        amount=take,
                        instrument=str(p.get("instrument") or "Bank/Transfer"),
                        bank_account=str(p.get("item") or "Bank Ledger"),
                        reference=p_ref_val or None,
                        narration=p_narr_val or None,
                        voucher_type=str(p.get("type") or "Payment"),
                        is_note=bool(p.get("is_note")),
                        master_id=str(p.get("master_id") or ""),
                    )
                )
                if needed <= 0.001:
                    break

    # Pass 2: Sequential match for remaining balance (ONLY truly unallocated / general payments)
    for b_idx, b in enumerate(bills_raw):
        b_vch = str(b.get("voucher_no", "N/A")).strip()
        b_ref = str(b.get("ref", "")).strip() or b_vch
        b_amt = float(b.get("bill_amount") or b.get("amount") or 0.0)
        needed = max(0.0, b_amt - bill_paid_amounts[b_idx])

        if needed <= 0.001 or b.get("is_active_unpaid"):
            continue

        for p_idx, p in enumerate(payments_raw):
            if payment_remaining[p_idx] <= 0.001 or needed <= 0.001:
                continue
            # If payment is explicitly marked against another bill, do not steal it!
            if _payment_has_explicit_target_for_other(p, b_vch, b_ref):
                continue

            take = min(needed, payment_remaining[p_idx])
            payment_remaining[p_idx] -= take
            bill_paid_amounts[b_idx] += take
            needed -= take
            p_ref_val = str(p.get("ref", "")).strip()
            p_narr_val = str(p.get("narration", ""))
            bill_matched_payments[b_idx].append(
                PaymentDisbursementDetail(
                    voucher_no=str(p.get("voucher_no", "N/A")),
                    date=str(p.get("date", "N/A")),
                    amount=take,
                    instrument=str(p.get("instrument") or "Bank/Transfer"),
                    bank_account=str(p.get("item") or "Bank Ledger"),
                    reference=p_ref_val or None,
                    narration=p_narr_val or None,
                    voucher_type=str(p.get("type") or "Payment"),
                    is_note=bool(p.get("is_note")),
                    master_id=str(p.get("master_id") or ""),
                )
            )
            if needed <= 0.001:
                break

    invoices: List[BillJourneyItem] = []
    for b_idx, b in enumerate(bills_raw):
        b_vch = str(b.get("voucher_no", "N/A")).strip()
        b_ref = str(b.get("ref", "")).strip() or b_vch
        b_date = str(b.get("date", "N/A"))
        b_amt = float(b.get("bill_amount") or b.get("amount") or 0.0)
        b_item = str(b.get("item") or "Goods/Services")
        b_type = str(b.get("type") or "Journal")

        matched_payments = bill_matched_payments[b_idx]
        paid_for_bill = bill_paid_amounts[b_idx]

        bal = max(0.0, b_amt - paid_for_bill)
        if bal <= 0.01:
            status = "SETTLED"
        elif paid_for_bill > 0:
            status = "PARTIALLY_PAID"
        else:
            status = "UNPAID"

        settled_date = None
        settlement_days = None
        if status == "SETTLED" and matched_payments:
            settled_date = matched_payments[-1].date
            settlement_days = _calculate_days_diff(b_date, settled_date)

        invoices.append(
            BillJourneyItem(
                bill_id=f"bill-{b_vch}-{b_idx}",
                voucher_no=b_vch,
                voucher_type=b_type,
                bill_date=b_date,
                bill_ref=b_ref or b_vch,
                item_description=b_item,
                bill_amount=b_amt,
                paid_amount=paid_for_bill,
                balance_amount=bal,
                status=status,
                settled_date=settled_date,
                settlement_days=settlement_days,
                payments=matched_payments,
                is_opening=bool(b.get("is_opening")),
                master_id=str(b.get("master_id") or ""),
            )
        )

    # Any remaining payments that weren't linked to a bill are unlinked advance payments
    unlinked_payments: List[PaymentDisbursementDetail] = []
    for p_idx, p in enumerate(payments_raw):
        if payment_remaining[p_idx] > 0.01:
            p_amt = round(payment_remaining[p_idx], 2)
            unlinked_payments.append(
                PaymentDisbursementDetail(
                    voucher_no=str(p.get("voucher_no", "N/A")),
                    date=str(p.get("date", "N/A")),
                    amount=p_amt,
                    instrument=str(p.get("instrument") or "Bank/Transfer"),
                    bank_account=str(p.get("item") or "Bank Ledger"),
                    reference=str(p.get("ref", "")) or None,
                    narration=str(p.get("narration", "")) or None,
                    voucher_type=str(p.get("type") or "Payment"),
                    is_note=bool(p.get("is_note")),
                    master_id=str(p.get("master_id") or ""),
                )
            )

    return invoices, unlinked_payments
