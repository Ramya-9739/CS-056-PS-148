"""Aging classification, stale cheque detection, and suspense management."""

import re
from datetime import date
from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.models import BankEntry, LedgerEntry
from src.reporting.audit import AuditTrail
from src.reporting.models import (
    AGING_BUCKETS,
    AGING_BUCKET_0_7,
    AGING_BUCKET_31_90,
    AGING_BUCKET_8_30,
    AGING_BUCKET_FUTURE,
    AGING_BUCKET_GT_90,
    AgedExceptionItem,
    GLPostingEntry,
    ReportingConfig,
    SUSPENSE_STATUS_OPEN,
    SUSPENSE_STATUS_REVERSED,
    SuspenseItem,
)


def calculate_age_days(entry_date: date, as_of_date: date) -> int:
    """Return calendar days elapsed between entry_date and as_of_date."""
    return (as_of_date - entry_date).days


def assign_aging_bucket(age_days: int) -> str:
    """Assign PS-148 aging bucket: 0-7, 8-30, 31-90, or >90 days."""
    if age_days < 0:
        return AGING_BUCKET_FUTURE
    if age_days <= 7:
        return AGING_BUCKET_0_7
    if age_days <= 30:
        return AGING_BUCKET_8_30
    if age_days <= 90:
        return AGING_BUCKET_31_90
    return AGING_BUCKET_GT_90


def is_cheque_entry(
    entry: LedgerEntry,
    config: Optional[ReportingConfig] = None,
) -> bool:
    """Return True if a ledger entry reference identifies a cheque instrument."""
    cfg = config or ReportingConfig()
    ref = (entry.reference or "").strip().upper()
    if not ref:
        return False
    for keyword in cfg.cheque_keywords:
        kw = keyword.strip().upper()
        if re.search(rf"(?:^|[^A-Z]){re.escape(kw)}", ref):
            return True
    return False


def _is_stale_ledger_cheque(
    entry: LedgerEntry,
    age_days: int,
    cfg: ReportingConfig,
) -> bool:
    return (
        entry.direction == "DEBIT"
        and is_cheque_entry(entry, cfg)
        and age_days > cfg.stale_cheque_days
    )


def detect_stale_cheques(
    unmatched_ledger: Sequence[LedgerEntry],
    as_of_date: date,
    config: Optional[ReportingConfig] = None,
) -> List[AgedExceptionItem]:
    """Flag unmatched ledger DEBIT cheques older than 90 days (91+ days)."""
    cfg = config or ReportingConfig()
    stale_items: List[AgedExceptionItem] = []

    for entry in unmatched_ledger:
        age_days = calculate_age_days(entry.date, as_of_date)
        if _is_stale_ledger_cheque(entry, age_days, cfg):
            stale_items.append(
                AgedExceptionItem(
                    source="LEDGER",
                    entry_id=entry.entry_id,
                    entry_date=entry.date,
                    amount=entry.amount,
                    direction=entry.direction,
                    reference_or_utr=entry.reference,
                    counterparty_or_narration=entry.counterparty,
                    age_days=age_days,
                    aging_bucket=assign_aging_bucket(age_days),
                    is_stale_cheque=True,
                )
            )

    return stale_items


def classify_aging(
    unmatched_ledger: Sequence[LedgerEntry],
    unmatched_bank: Sequence[BankEntry],
    as_of_date: date,
    config: Optional[ReportingConfig] = None,
) -> Tuple[List[AgedExceptionItem], List[AgedExceptionItem], Dict[str, Dict[str, Any]]]:
    """Age all unmatched ledger and bank entries and aggregate bucket totals."""
    cfg = config or ReportingConfig()
    summary: Dict[str, Dict[str, Any]] = {
        bucket: {
            "ledger_count": 0,
            "ledger_total": Decimal("0.00"),
            "bank_count": 0,
            "bank_total": Decimal("0.00"),
            "total_count": 0,
            "total_amount": Decimal("0.00"),
        }
        for bucket in AGING_BUCKETS
    }

    def _add_to_summary(bucket: str, side: str, amount: Decimal) -> None:
        if bucket not in summary:
            summary[bucket] = {
                "ledger_count": 0,
                "ledger_total": Decimal("0.00"),
                "bank_count": 0,
                "bank_total": Decimal("0.00"),
                "total_count": 0,
                "total_amount": Decimal("0.00"),
            }
        summary[bucket][f"{side}_count"] += 1
        summary[bucket][f"{side}_total"] += amount
        summary[bucket]["total_count"] += 1
        summary[bucket]["total_amount"] += amount

    aged_ledger: List[AgedExceptionItem] = []
    for entry in unmatched_ledger:
        age_days = calculate_age_days(entry.date, as_of_date)
        bucket = assign_aging_bucket(age_days)
        stale = _is_stale_ledger_cheque(entry, age_days, cfg)
        aged_ledger.append(
            AgedExceptionItem(
                source="LEDGER",
                entry_id=entry.entry_id,
                entry_date=entry.date,
                amount=entry.amount,
                direction=entry.direction,
                reference_or_utr=entry.reference,
                counterparty_or_narration=entry.counterparty,
                age_days=age_days,
                aging_bucket=bucket,
                is_stale_cheque=stale,
            )
        )
        _add_to_summary(bucket, "ledger", entry.amount)

    aged_bank: List[AgedExceptionItem] = []
    for entry in unmatched_bank:
        age_days = calculate_age_days(entry.value_date, as_of_date)
        bucket = assign_aging_bucket(age_days)
        aged_bank.append(
            AgedExceptionItem(
                source="BANK",
                entry_id=entry.entry_id,
                entry_date=entry.value_date,
                amount=entry.amount,
                direction=entry.direction,
                reference_or_utr=entry.utr_cheque,
                counterparty_or_narration=entry.narration,
                age_days=age_days,
                aging_bucket=bucket,
                is_stale_cheque=False,
            )
        )
        _add_to_summary(bucket, "bank", entry.amount)

    return aged_ledger, aged_bank, summary


def identify_suspense_candidates(
    unmatched_bank: Sequence[BankEntry],
    as_of_date: date,
    config: Optional[ReportingConfig] = None,
    audit_trail: Optional[AuditTrail] = None,
    start_index: int = 1,
) -> Tuple[List[SuspenseItem], List[GLPostingEntry]]:
    """Create suspense items/postings only for unmatched bank CREDITs > 30 days old."""
    cfg = config or ReportingConfig()
    suspense_items: List[SuspenseItem] = []
    postings: List[GLPostingEntry] = []
    counter = start_index - 1

    for entry in unmatched_bank:
        if entry.is_duplicate or entry.direction != "CREDIT":
            continue
        age_days = calculate_age_days(entry.value_date, as_of_date)
        if age_days <= cfg.suspense_age_days:
            continue

        counter += 1
        suspense_id = f"SUSP-{counter:04d}"
        posting_id = f"GL-SUSP-{counter:04d}"
        posting = GLPostingEntry(
            posting_id=posting_id,
            posting_date=as_of_date,
            category="SUSPENSE_CREATE",
            debit_account=cfg.bank_gl_account,
            credit_account=cfg.suspense_gl_account,
            amount=entry.amount,
            source_id=entry.entry_id,
            description=(
                f"Suspense posting for unmatched bank CREDIT {entry.entry_id} "
                f"aged {age_days} days."
            ),
        )
        item = SuspenseItem(
            suspense_id=suspense_id,
            bank_entry_id=entry.entry_id,
            value_date=entry.value_date,
            amount=entry.amount,
            narration=entry.narration,
            utr_cheque=entry.utr_cheque,
            age_days=age_days,
            status=SUSPENSE_STATUS_OPEN,
            posting_id=posting_id,
        )
        suspense_items.append(item)
        postings.append(posting)

        if audit_trail is not None:
            audit_trail.record(
                action="SUSPENSE_CREATED",
                reason=(
                    f"Unmatched bank CREDIT {entry.entry_id} aged {age_days} days "
                    f"(> {cfg.suspense_age_days} days)."
                ),
                bank_ids=[entry.entry_id],
                amount=entry.amount,
                details={"suspense_id": suspense_id, "posting_id": posting_id},
            )

    return suspense_items, postings


def reverse_suspense_item(
    suspense_item: SuspenseItem,
    match_id: str,
    posting_date: Optional[date] = None,
    config: Optional[ReportingConfig] = None,
    audit_trail: Optional[AuditTrail] = None,
    posting_id: Optional[str] = None,
) -> GLPostingEntry:
    """Reverse an open suspense item and its GL posting once matched."""
    if suspense_item.status == SUSPENSE_STATUS_REVERSED:
        raise ValueError(f"Suspense item {suspense_item.suspense_id} is already reversed.")

    cfg = config or ReportingConfig()
    eff_date = posting_date or cfg.as_of_date
    rev_posting_id = posting_id or f"GL-REV-{suspense_item.suspense_id}"

    reversal = GLPostingEntry(
        posting_id=rev_posting_id,
        posting_date=eff_date,
        category="SUSPENSE_REVERSAL",
        debit_account=cfg.suspense_gl_account,
        credit_account=cfg.bank_gl_account,
        amount=suspense_item.amount,
        source_id=suspense_item.bank_entry_id,
        description=(
            f"Suspense reversal for {suspense_item.suspense_id} "
            f"(bank {suspense_item.bank_entry_id}) matched under {match_id}."
        ),
        is_reversal=True,
    )

    suspense_item.status = SUSPENSE_STATUS_REVERSED
    suspense_item.matched_match_id = match_id
    suspense_item.reversal_posting_id = rev_posting_id

    if audit_trail is not None:
        audit_trail.record(
            action="SUSPENSE_REVERSED",
            reason=f"Bank entry {suspense_item.bank_entry_id} matched under {match_id}.",
            match_id=match_id,
            bank_ids=[suspense_item.bank_entry_id],
            amount=suspense_item.amount,
            details={
                "suspense_id": suspense_item.suspense_id,
                "reversal_posting_id": rev_posting_id,
            },
        )

    return reversal
