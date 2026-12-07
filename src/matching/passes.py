from decimal import Decimal
from typing import Callable, List, Optional, Sequence, Set, Tuple

from src.matching.utils import (
    counterparty_match_score,
    days_apart,
    find_best_subset,
    reference_exact_match,
    reference_fuzzy_score,
)
from src.models import (
    BankEntry,
    LedgerEntry,
    MATCH_TYPE_EXACT,
    MATCH_TYPE_FUZZY_REF,
    MATCH_TYPE_MANY_TO_ONE,
    MATCH_TYPE_ONE_TO_MANY,
    MATCH_TYPE_TOLERANCE,
    MatchResult,
    MatchingConfig,
)


def _resolve_one_to_one_candidates(
    candidates: List[Tuple[Tuple, LedgerEntry, BankEntry, float, str]],
    match_type: str,
    pass_number: int,
    matched_ledger_ids: Set[str],
    matched_bank_ids: Set[str],
    next_match_id: Callable[[], str],
) -> List[MatchResult]:
    """Select mutually disjoint 1-to-1 matches ordered by candidate rank."""
    candidates.sort(key=lambda item: item[0])
    results: List[MatchResult] = []

    for _, ledger, bank, confidence, reason in candidates:
        if ledger.entry_id in matched_ledger_ids or bank.entry_id in matched_bank_ids:
            continue
        matched_ledger_ids.add(ledger.entry_id)
        matched_bank_ids.add(bank.entry_id)
        results.append(
            MatchResult(
                match_id=next_match_id(),
                match_type=match_type,
                pass_number=pass_number,
                ledger_ids=[ledger.entry_id],
                bank_ids=[bank.entry_id],
                ledger_total=ledger.amount,
                bank_total=bank.amount,
                amount_difference=bank.amount - ledger.amount,
                confidence=round(confidence, 4),
                reason=reason,
            )
        )

    return results


def run_pass_1_exact(
    ledger_entries: Sequence[LedgerEntry],
    bank_entries: Sequence[BankEntry],
    matched_ledger_ids: Set[str],
    matched_bank_ids: Set[str],
    next_match_id: Callable[[], str],
) -> List[MatchResult]:
    """Pass 1: Exact amount, direction, date, and normalized reference match."""
    candidates: List[Tuple[Tuple, LedgerEntry, BankEntry, float, str]] = []

    for ledger in ledger_entries:
        if ledger.entry_id in matched_ledger_ids:
            continue
        for bank in bank_entries:
            if bank.is_duplicate or bank.entry_id in matched_bank_ids:
                continue
            if ledger.direction != bank.direction:
                continue
            if ledger.amount != bank.amount or ledger.date != bank.value_date:
                continue
            if not reference_exact_match(ledger, bank):
                continue

            cp_score = counterparty_match_score(ledger, bank)
            rank = (-cp_score, ledger.entry_id, bank.entry_id)
            reason = (
                f"Exact match on amount ({ledger.amount}), date ({ledger.date}), "
                f"direction ({ledger.direction}), and reference ({ledger.reference})."
            )
            candidates.append((rank, ledger, bank, 1.0, reason))

    return _resolve_one_to_one_candidates(
        candidates,
        MATCH_TYPE_EXACT,
        1,
        matched_ledger_ids,
        matched_bank_ids,
        next_match_id,
    )


def run_pass_2_fuzzy_reference(
    ledger_entries: Sequence[LedgerEntry],
    bank_entries: Sequence[BankEntry],
    matched_ledger_ids: Set[str],
    matched_bank_ids: Set[str],
    config: MatchingConfig,
    next_match_id: Callable[[], str],
) -> List[MatchResult]:
    """Pass 2: Exact amount and direction with fuzzy reference within date window."""
    candidates: List[Tuple[Tuple, LedgerEntry, BankEntry, float, str]] = []

    for ledger in ledger_entries:
        if ledger.entry_id in matched_ledger_ids:
            continue
        for bank in bank_entries:
            if bank.is_duplicate or bank.entry_id in matched_bank_ids:
                continue
            if ledger.direction != bank.direction:
                continue
            if ledger.amount != bank.amount:
                continue

            date_gap = days_apart(ledger.date, bank.value_date)
            if date_gap > config.fuzzy_date_window_days:
                continue

            ref_score = reference_fuzzy_score(ledger, bank)
            if ref_score < config.fuzzy_threshold:
                continue

            cp_score = counterparty_match_score(ledger, bank)
            rank = (-ref_score, date_gap, -cp_score, ledger.entry_id, bank.entry_id)
            reason = (
                f"Fuzzy reference match (score={ref_score:.2f}) on amount ({ledger.amount}), "
                f"date_gap={date_gap}d."
            )
            candidates.append((rank, ledger, bank, ref_score, reason))

    return _resolve_one_to_one_candidates(
        candidates,
        MATCH_TYPE_FUZZY_REF,
        2,
        matched_ledger_ids,
        matched_bank_ids,
        next_match_id,
    )


def run_pass_3_tolerance(
    ledger_entries: Sequence[LedgerEntry],
    bank_entries: Sequence[BankEntry],
    matched_ledger_ids: Set[str],
    matched_bank_ids: Set[str],
    config: MatchingConfig,
    next_match_id: Callable[[], str],
) -> List[MatchResult]:
    """Pass 3: Amount and date within configured tolerance windows."""
    candidates: List[Tuple[Tuple, LedgerEntry, BankEntry, float, str]] = []

    for ledger in ledger_entries:
        if ledger.entry_id in matched_ledger_ids:
            continue
        for bank in bank_entries:
            if bank.is_duplicate or bank.entry_id in matched_bank_ids:
                continue
            if ledger.direction != bank.direction:
                continue

            amount_gap = abs(ledger.amount - bank.amount)
            if amount_gap > config.amount_tolerance:
                continue

            date_gap = days_apart(ledger.date, bank.value_date)
            if date_gap > config.date_tolerance_days:
                continue

            cp_score = counterparty_match_score(ledger, bank)
            amt_penalty = (
                float(amount_gap / config.amount_tolerance) * 0.25
                if config.amount_tolerance > Decimal("0")
                else 0.0
            )
            date_penalty = (
                (date_gap / config.date_tolerance_days) * 0.15
                if config.date_tolerance_days > 0
                else 0.0
            )
            confidence = max(0.5, min(0.95, 0.90 - amt_penalty - date_penalty + 0.05 * cp_score))
            rank = (amount_gap, date_gap, -cp_score, ledger.entry_id, bank.entry_id)
            reason = (
                f"Tolerance match within amount_gap={amount_gap} (max {config.amount_tolerance}) "
                f"and date_gap={date_gap}d (max {config.date_tolerance_days}d)."
            )
            candidates.append((rank, ledger, bank, confidence, reason))

    return _resolve_one_to_one_candidates(
        candidates,
        MATCH_TYPE_TOLERANCE,
        3,
        matched_ledger_ids,
        matched_bank_ids,
        next_match_id,
    )


def run_pass_4_one_to_many(
    ledger_entries: Sequence[LedgerEntry],
    bank_entries: Sequence[BankEntry],
    matched_ledger_ids: Set[str],
    matched_bank_ids: Set[str],
    config: MatchingConfig,
    next_match_id: Callable[[], str],
) -> List[MatchResult]:
    """Pass 4: Match 1 ledger entry to multiple bank entries (split payments)."""
    results: List[MatchResult] = []
    ordered_ledgers = sorted(
        (l for l in ledger_entries if l.entry_id not in matched_ledger_ids),
        key=lambda l: (l.date, l.entry_id),
    )

    for ledger in ordered_ledgers:
        if ledger.entry_id in matched_ledger_ids:
            continue

        pool = [
            bank
            for bank in bank_entries
            if not bank.is_duplicate
            and bank.entry_id not in matched_bank_ids
            and bank.direction == ledger.direction
            and days_apart(ledger.date, bank.value_date) <= config.group_date_window_days
        ]

        match = find_best_subset(
            target_amount=ledger.amount,
            candidates=pool,
            amount_fn=lambda b: b.amount,
            score_fn=lambda b: (
                max(
                    1.0 if reference_exact_match(ledger, b) else reference_fuzzy_score(ledger, b),
                    counterparty_match_score(ledger, b),
                ),
                days_apart(ledger.date, b.value_date),
            ),
            max_size=config.max_group_size,
            tolerance=config.group_amount_tolerance,
            max_candidates=config.max_candidates_per_group,
        )
        if match is None:
            continue

        selected_banks, bank_total, avg_aff = match
        matched_ledger_ids.add(ledger.entry_id)
        for bank in selected_banks:
            matched_bank_ids.add(bank.entry_id)

        confidence = max(0.6, min(0.95, 0.78 + 0.17 * avg_aff))
        results.append(
            MatchResult(
                match_id=next_match_id(),
                match_type=MATCH_TYPE_ONE_TO_MANY,
                pass_number=4,
                ledger_ids=[ledger.entry_id],
                bank_ids=[b.entry_id for b in selected_banks],
                ledger_total=ledger.amount,
                bank_total=bank_total,
                amount_difference=bank_total - ledger.amount,
                confidence=round(confidence, 4),
                reason=(
                    f"One-to-many match: ledger {ledger.entry_id} ({ledger.amount}) matched to "
                    f"{len(selected_banks)} bank entries summing to {bank_total}."
                ),
            )
        )

    return results


def run_pass_5_many_to_one(
    ledger_entries: Sequence[LedgerEntry],
    bank_entries: Sequence[BankEntry],
    matched_ledger_ids: Set[str],
    matched_bank_ids: Set[str],
    config: MatchingConfig,
    next_match_id: Callable[[], str],
) -> List[MatchResult]:
    """Pass 5: Match multiple ledger entries to 1 bank entry (consolidated batch)."""
    results: List[MatchResult] = []
    ordered_banks = sorted(
        (b for b in bank_entries if not b.is_duplicate and b.entry_id not in matched_bank_ids),
        key=lambda b: (b.value_date, b.entry_id),
    )

    for bank in ordered_banks:
        if bank.entry_id in matched_bank_ids:
            continue

        pool = [
            ledger
            for ledger in ledger_entries
            if ledger.entry_id not in matched_ledger_ids
            and ledger.direction == bank.direction
            and days_apart(ledger.date, bank.value_date) <= config.group_date_window_days
        ]

        match = find_best_subset(
            target_amount=bank.amount,
            candidates=pool,
            amount_fn=lambda l: l.amount,
            score_fn=lambda l: (
                max(
                    1.0 if reference_exact_match(l, bank) else reference_fuzzy_score(l, bank),
                    counterparty_match_score(l, bank),
                ),
                days_apart(l.date, bank.value_date),
            ),
            max_size=config.max_group_size,
            tolerance=config.group_amount_tolerance,
            max_candidates=config.max_candidates_per_group,
        )
        if match is None:
            continue

        selected_ledgers, ledger_total, avg_aff = match
        matched_bank_ids.add(bank.entry_id)
        for ledger in selected_ledgers:
            matched_ledger_ids.add(ledger.entry_id)

        confidence = max(0.6, min(0.95, 0.78 + 0.17 * avg_aff))
        results.append(
            MatchResult(
                match_id=next_match_id(),
                match_type=MATCH_TYPE_MANY_TO_ONE,
                pass_number=5,
                ledger_ids=[l.entry_id for l in selected_ledgers],
                bank_ids=[bank.entry_id],
                ledger_total=ledger_total,
                bank_total=bank.amount,
                amount_difference=bank.amount - ledger_total,
                confidence=round(confidence, 4),
                reason=(
                    f"Many-to-one match: {len(selected_ledgers)} ledger entries summing to "
                    f"{ledger_total} matched to bank {bank.entry_id} ({bank.amount})."
                ),
            )
        )

    return results
