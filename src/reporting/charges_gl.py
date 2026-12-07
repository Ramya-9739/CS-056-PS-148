"""Bank charge classification and GL posting logic for Module 3."""

import re
from decimal import Decimal
from typing import Dict, List, Optional, Sequence, Tuple

from src.models import BankEntry, LedgerEntry, MATCH_TYPE_TOLERANCE, MatchResult
from src.reporting.audit import AuditTrail
from src.reporting.models import GLPostingEntry, ReportingConfig


def _compile_pattern(pattern: str) -> re.Pattern[str]:
    escaped = re.escape(pattern.strip().upper())
    return re.compile(rf"(?:^|[^A-Z0-9]){escaped}(?:$|[^A-Z0-9])")


def classify_bank_charge(
    entry: BankEntry,
    config: Optional[ReportingConfig] = None,
) -> Optional[str]:
    """Return the matched bank charge narration pattern for DEBIT entries, else None."""
    if entry.direction != "DEBIT":
        return None

    cfg = config or ReportingConfig()
    narration = (entry.narration or "").upper()
    patterns = sorted(cfg.bank_charge_patterns, key=len, reverse=True)
    for pattern in patterns:
        if _compile_pattern(pattern).search(narration):
            return pattern
    return None


def process_bank_charges(
    unmatched_bank: Sequence[BankEntry],
    config: Optional[ReportingConfig] = None,
    audit_trail: Optional[AuditTrail] = None,
    posting_start_index: int = 1,
) -> Tuple[List[GLPostingEntry], List[BankEntry]]:
    """Auto-post bank charges <= Rs 5,000 to GL and route > Rs 5,000 to exceptions."""
    cfg = config or ReportingConfig()
    gl_postings: List[GLPostingEntry] = []
    high_value_charges: List[BankEntry] = []
    counter = posting_start_index - 1

    for entry in unmatched_bank:
        pattern = classify_bank_charge(entry, cfg)
        if pattern is None:
            continue

        if entry.amount <= cfg.bank_charge_auto_post_limit:
            counter += 1
            posting_id = f"GL-CHG-{counter:04d}"
            posting = GLPostingEntry(
                posting_id=posting_id,
                posting_date=entry.value_date,
                category="BANK_CHARGE",
                debit_account=cfg.bank_charges_gl_account,
                credit_account=cfg.bank_gl_account,
                amount=entry.amount,
                source_id=entry.entry_id,
                description=(
                    f"Auto-posted bank charge ({pattern}) for bank entry {entry.entry_id}: "
                    f"{entry.narration}"
                ),
            )
            gl_postings.append(posting)
            if audit_trail is not None:
                audit_trail.record(
                    action="BANK_CHARGE_AUTO_POST",
                    reason=f"Matched pattern '{pattern}' within limit {cfg.bank_charge_auto_post_limit}.",
                    bank_ids=[entry.entry_id],
                    amount=entry.amount,
                    details={"posting_id": posting_id, "pattern": pattern},
                )
        else:
            high_value_charges.append(entry)
            if audit_trail is not None:
                audit_trail.record(
                    action="BANK_CHARGE_EXCEPTION",
                    reason=(
                        f"Bank charge ({pattern}) amount {entry.amount} exceeds auto-post limit "
                        f"{cfg.bank_charge_auto_post_limit}."
                    ),
                    bank_ids=[entry.entry_id],
                    amount=entry.amount,
                    details={"pattern": pattern},
                )

    return gl_postings, high_value_charges


def _resolve_match_direction(
    match: MatchResult,
    ledger_map: Optional[Dict[str, LedgerEntry]],
    bank_map: Optional[Dict[str, BankEntry]],
) -> Optional[str]:
    if ledger_map:
        for lid in match.ledger_ids:
            if lid in ledger_map:
                return ledger_map[lid].direction
    if bank_map:
        for bid in match.bank_ids:
            if bid in bank_map:
                return bank_map[bid].direction
    return None


def _resolve_match_date(
    match: MatchResult,
    bank_map: Optional[Dict[str, BankEntry]],
    ledger_map: Optional[Dict[str, LedgerEntry]],
    cfg: ReportingConfig,
):
    if bank_map:
        for bid in match.bank_ids:
            if bid in bank_map:
                return bank_map[bid].value_date
    if ledger_map:
        for lid in match.ledger_ids:
            if lid in ledger_map:
                return ledger_map[lid].date
    return cfg.as_of_date


def generate_tolerance_gl_postings(
    matches: Sequence[MatchResult],
    ledger_map: Optional[Dict[str, LedgerEntry]] = None,
    bank_map: Optional[Dict[str, BankEntry]] = None,
    config: Optional[ReportingConfig] = None,
    audit_trail: Optional[AuditTrail] = None,
    posting_start_index: int = 1,
) -> List[GLPostingEntry]:
    """Generate rounding-difference GL postings for qualifying TOLERANCE matches."""
    cfg = config or ReportingConfig()
    postings: List[GLPostingEntry] = []
    counter = posting_start_index - 1

    for match in matches:
        if match.match_type != MATCH_TYPE_TOLERANCE:
            continue
        if match.amount_difference == Decimal("0.00"):
            continue

        direction = _resolve_match_direction(match, ledger_map, bank_map) or "CREDIT"
        diff = match.amount_difference
        abs_diff = abs(diff)

        # amount_difference = bank_total - ledger_total
        is_expense = (direction == "CREDIT" and diff < Decimal("0.00")) or (
            direction == "DEBIT" and diff > Decimal("0.00")
        )
        if is_expense:
            debit_account = cfg.rounding_expense_gl_account
            credit_account = cfg.bank_gl_account
        else:
            debit_account = cfg.bank_gl_account
            credit_account = cfg.rounding_income_gl_account

        counter += 1
        posting_id = f"GL-TOL-{counter:04d}"
        posting_date = _resolve_match_date(match, bank_map, ledger_map, cfg)
        posting = GLPostingEntry(
            posting_id=posting_id,
            posting_date=posting_date,
            category="TOLERANCE_ROUNDING",
            debit_account=debit_account,
            credit_account=credit_account,
            amount=abs_diff,
            source_id=match.match_id,
            description=(
                f"Tolerance rounding difference ({diff}) for {direction} match {match.match_id}."
            ),
        )
        postings.append(posting)

        if audit_trail is not None:
            audit_trail.record(
                action="TOLERANCE_GL_POSTING",
                reason=f"Rounding difference posting generated from match {match.match_id}.",
                match_id=match.match_id,
                ledger_ids=match.ledger_ids,
                bank_ids=match.bank_ids,
                amount=abs_diff,
                details={
                    "posting_id": posting_id,
                    "signed_difference": str(diff),
                    "debit_account": debit_account,
                    "credit_account": credit_account,
                },
            )

    return postings
