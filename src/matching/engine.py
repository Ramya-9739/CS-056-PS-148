from decimal import Decimal
from typing import Dict, List, Optional, Sequence, Set

from src.matching.passes import (
    run_pass_1_exact,
    run_pass_2_fuzzy_reference,
    run_pass_3_tolerance,
    run_pass_4_one_to_many,
    run_pass_5_many_to_one,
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
    ReconciliationResult,
)


def verify_match_uniqueness(
    matches: Sequence[MatchResult],
    duplicate_bank_ids: Optional[Set[str]] = None,
) -> None:
    """Raise ValueError if any entry ID appears in multiple matches or is a duplicate."""
    seen_ledger: Set[str] = set()
    seen_bank: Set[str] = set()
    dup_bank = duplicate_bank_ids or set()

    for match in matches:
        if not match.ledger_ids or not match.bank_ids:
            raise ValueError(f"Match {match.match_id} must reference at least one ledger and bank ID.")

        for ledger_id in match.ledger_ids:
            if ledger_id in seen_ledger:
                raise ValueError(f"Duplicate ledger match detected for {ledger_id}.")
            seen_ledger.add(ledger_id)

        for bank_id in match.bank_ids:
            if bank_id in dup_bank:
                raise ValueError(f"Duplicate bank entry {bank_id} must not be matched.")
            if bank_id in seen_bank:
                raise ValueError(f"Duplicate bank match detected for {bank_id}.")
            seen_bank.add(bank_id)


class MatchingEngine:
    """Five-pass automated bank reconciliation matching engine (Module 2)."""

    def __init__(self, config: Optional[MatchingConfig] = None) -> None:
        self.config = config or MatchingConfig()

    def run(
        self,
        ledger_entries: Sequence[LedgerEntry],
        bank_entries: Sequence[BankEntry],
    ) -> ReconciliationResult:
        """Execute Passes 1-5 in strict priority order while enforcing uniqueness."""
        duplicate_bank = [entry for entry in bank_entries if entry.is_duplicate]
        eligible_bank = [entry for entry in bank_entries if not entry.is_duplicate]
        duplicate_bank_ids = {entry.entry_id for entry in duplicate_bank}

        matched_ledger_ids: Set[str] = set()
        matched_bank_ids: Set[str] = set()
        all_matches: List[MatchResult] = []
        counter = 0

        def _next_match_id() -> str:
            nonlocal counter
            counter += 1
            return f"M{counter:04d}"

        pass_runners = [
            lambda: run_pass_1_exact(
                ledger_entries, eligible_bank, matched_ledger_ids, matched_bank_ids, _next_match_id
            ),
            lambda: run_pass_2_fuzzy_reference(
                ledger_entries,
                eligible_bank,
                matched_ledger_ids,
                matched_bank_ids,
                self.config,
                _next_match_id,
            ),
            lambda: run_pass_3_tolerance(
                ledger_entries,
                eligible_bank,
                matched_ledger_ids,
                matched_bank_ids,
                self.config,
                _next_match_id,
            ),
            lambda: run_pass_4_one_to_many(
                ledger_entries,
                eligible_bank,
                matched_ledger_ids,
                matched_bank_ids,
                self.config,
                _next_match_id,
            ),
            lambda: run_pass_5_many_to_one(
                ledger_entries,
                eligible_bank,
                matched_ledger_ids,
                matched_bank_ids,
                self.config,
                _next_match_id,
            ),
        ]

        for runner in pass_runners:
            pass_matches = runner()
            all_matches.extend(pass_matches)
            verify_match_uniqueness(all_matches, duplicate_bank_ids)

        unmatched_ledger = [
            entry for entry in ledger_entries if entry.entry_id not in matched_ledger_ids
        ]
        unmatched_bank = [
            entry for entry in eligible_bank if entry.entry_id not in matched_bank_ids
        ]

        summary = self._build_summary(
            all_matches,
            ledger_entries,
            eligible_bank,
            unmatched_ledger,
            unmatched_bank,
            duplicate_bank,
        )

        return ReconciliationResult(
            matches=all_matches,
            unmatched_ledger=unmatched_ledger,
            unmatched_bank=unmatched_bank,
            duplicate_bank=duplicate_bank,
            summary=summary,
        )

    @staticmethod
    def _build_summary(
        matches: Sequence[MatchResult],
        ledger_entries: Sequence[LedgerEntry],
        eligible_bank: Sequence[BankEntry],
        unmatched_ledger: Sequence[LedgerEntry],
        unmatched_bank: Sequence[BankEntry],
        duplicate_bank: Sequence[BankEntry],
    ) -> Dict[str, object]:
        by_type = {
            MATCH_TYPE_EXACT: 0,
            MATCH_TYPE_FUZZY_REF: 0,
            MATCH_TYPE_TOLERANCE: 0,
            MATCH_TYPE_ONE_TO_MANY: 0,
            MATCH_TYPE_MANY_TO_ONE: 0,
        }
        for match in matches:
            by_type[match.match_type] = by_type.get(match.match_type, 0) + 1

        matched_ledger_count = sum(len(m.ledger_ids) for m in matches)
        matched_bank_count = sum(len(m.bank_ids) for m in matches)
        matched_ledger_total = sum((m.ledger_total for m in matches), Decimal("0.00"))
        matched_bank_total = sum((m.bank_total for m in matches), Decimal("0.00"))

        return {
            "total_ledger_entries": len(ledger_entries),
            "total_eligible_bank_entries": len(eligible_bank),
            "duplicate_bank_entries": len(duplicate_bank),
            "total_matches": len(matches),
            "matched_ledger_entries": matched_ledger_count,
            "matched_bank_entries": matched_bank_count,
            "unmatched_ledger_entries": len(unmatched_ledger),
            "unmatched_bank_entries": len(unmatched_bank),
            "matched_ledger_total": matched_ledger_total,
            "matched_bank_total": matched_bank_total,
            "matches_by_type": by_type,
        }


def reconcile(
    ledger_entries: Sequence[LedgerEntry],
    bank_entries: Sequence[BankEntry],
    config: Optional[MatchingConfig] = None,
) -> ReconciliationResult:
    """Convenience function to run the five-pass matching engine."""
    return MatchingEngine(config=config).run(ledger_entries, bank_entries)
