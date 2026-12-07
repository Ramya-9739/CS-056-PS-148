"""Manual match/unmatch operations, period locking, and summary synchronization."""

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from src.matching_engine import verify_match_uniqueness
from src.models import (
    BankEntry,
    LedgerEntry,
    MATCH_TYPE_EXACT,
    MATCH_TYPE_FUZZY_REF,
    MATCH_TYPE_MANUAL,
    MATCH_TYPE_MANY_TO_ONE,
    MATCH_TYPE_ONE_TO_MANY,
    MATCH_TYPE_TOLERANCE,
    MatchResult,
    ReconciliationResult,
)
from src.reporting.audit import AuditTrail
from src.reporting.exceptions import identify_suspense_candidates, reverse_suspense_item
from src.reporting.models import (
    GLPostingEntry,
    PeriodLockState,
    PeriodLockedError,
    ReportingConfig,
    SUSPENSE_STATUS_OPEN,
    SuspenseItem,
)


def _extract_max_match_number(matches: Sequence[MatchResult]) -> int:
    highest = 0
    for match in matches:
        if match.match_id.startswith("M") and match.match_id[1:].isdigit():
            highest = max(highest, int(match.match_id[1:]))
    return highest


class ReconciliationManager:
    """Manages manual reconciliation updates, suspense reversals, and period locks."""

    def __init__(
        self,
        result: ReconciliationResult,
        ledger_entries: Sequence[LedgerEntry],
        bank_entries: Sequence[BankEntry],
        config: Optional[ReportingConfig] = None,
        audit_trail: Optional[AuditTrail] = None,
    ) -> None:
        self.result = result
        self.config = config or ReportingConfig()
        self.audit_trail = audit_trail or AuditTrail()
        self.lock_state = PeriodLockState()

        self._ledger_by_id: Dict[str, LedgerEntry] = {e.entry_id: e for e in ledger_entries}
        self._bank_by_id: Dict[str, BankEntry] = {e.entry_id: e for e in bank_entries}
        self._ledger_order: Dict[str, int] = {
            e.entry_id: idx for idx, e in enumerate(ledger_entries)
        }
        self._bank_order: Dict[str, int] = {
            e.entry_id: idx for idx, e in enumerate(bank_entries)
        }

        self._eligible_bank_count = sum(1 for e in bank_entries if not e.is_duplicate)
        self._duplicate_bank_ids: Set[str] = {
            e.entry_id for e in result.duplicate_bank
        } | {e.entry_id for e in bank_entries if e.is_duplicate}

        self._match_counter = _extract_max_match_number(result.matches)
        self._suspense_by_bank_id: Dict[str, SuspenseItem] = {}
        self._gl_postings: List[GLPostingEntry] = []

        for match in self.result.matches:
            if match.is_locked:
                self.lock_state.locked_match_ids.add(match.match_id)

        self.recalculate_summary()

    @property
    def suspense_items(self) -> List[SuspenseItem]:
        """Return all tracked suspense items (open and reversed)."""
        return list(self._suspense_by_bank_id.values())

    @property
    def gl_postings(self) -> List[GLPostingEntry]:
        """Return GL postings generated during manager operations."""
        return list(self._gl_postings)

    def _next_match_id(self) -> str:
        self._match_counter += 1
        return f"M{self._match_counter:04d}"

    def _is_date_locked(self, entry_date: date) -> bool:
        return (
            self.lock_state.locked_through_date is not None
            and entry_date <= self.lock_state.locked_through_date
        )

    def _match_touches_locked_period(self, match: MatchResult) -> bool:
        if match.is_locked or match.match_id in self.lock_state.locked_match_ids:
            return True
        for lid in match.ledger_ids:
            entry = self._ledger_by_id.get(lid)
            if entry is not None and self._is_date_locked(entry.date):
                return True
        for bid in match.bank_ids:
            entry = self._bank_by_id.get(bid)
            if entry is not None and self._is_date_locked(entry.value_date):
                return True
        return False

    def identify_open_suspense(self) -> Tuple[List[SuspenseItem], List[GLPostingEntry]]:
        """Identify new >30-day unmatched bank CREDIT entries and create suspense postings."""
        candidates = [
            b
            for b in self.result.unmatched_bank
            if b.entry_id not in self._suspense_by_bank_id
        ]
        items, postings = identify_suspense_candidates(
            candidates,
            self.config.as_of_date,
            self.config,
            audit_trail=self.audit_trail,
            start_index=len(self._suspense_by_bank_id) + 1,
        )
        for item in items:
            self._suspense_by_bank_id[item.bank_entry_id] = item
        self._gl_postings.extend(postings)
        return items, postings

    def lock_period(
        self,
        period_end_date: date,
        reason: str = "Period close",
        actor: str = "operator",
    ) -> int:
        """Lock all matches touching dates <= period_end_date and block future edits."""
        if (
            self.lock_state.locked_through_date is None
            or period_end_date > self.lock_state.locked_through_date
        ):
            self.lock_state.locked_through_date = period_end_date

        newly_locked = 0
        for match in self.result.matches:
            touches_period = any(
                (self._ledger_by_id[lid].date <= period_end_date)
                for lid in match.ledger_ids
                if lid in self._ledger_by_id
            ) or any(
                (self._bank_by_id[bid].value_date <= period_end_date)
                for bid in match.bank_ids
                if bid in self._bank_by_id
            )
            if touches_period and not match.is_locked:
                match.is_locked = True
                self.lock_state.locked_match_ids.add(match.match_id)
                newly_locked += 1

        self.lock_state.locked_by = actor
        self.lock_state.locked_at = datetime.now(timezone.utc).isoformat()

        self.audit_trail.record(
            action="PERIOD_LOCK",
            actor=actor,
            status="SUCCESS",
            reason=reason,
            details={
                "locked_through_date": period_end_date.isoformat(),
                "newly_locked_matches": newly_locked,
            },
        )
        return newly_locked

    def manual_match(
        self,
        ledger_ids: Sequence[str],
        bank_ids: Sequence[str],
        reason: str,
        actor: str = "operator",
        allow_cross_direction: bool = False,
    ) -> MatchResult:
        """Manually match unmatched ledger and bank entries with uniqueness enforcement."""
        if not ledger_ids or not bank_ids:
            raise ValueError("Manual match requires at least one ledger ID and one bank ID.")
        if len(set(ledger_ids)) != len(ledger_ids) or len(set(bank_ids)) != len(bank_ids):
            raise ValueError("Duplicate entry IDs provided within manual match request.")

        unmatched_ledger_map = {e.entry_id: e for e in self.result.unmatched_ledger}
        unmatched_bank_map = {e.entry_id: e for e in self.result.unmatched_bank}

        selected_ledgers: List[LedgerEntry] = []
        for lid in ledger_ids:
            if lid not in unmatched_ledger_map:
                raise ValueError(f"Ledger entry {lid} is not available in unmatched_ledger.")
            selected_ledgers.append(unmatched_ledger_map[lid])

        selected_banks: List[BankEntry] = []
        for bid in bank_ids:
            if bid in self._duplicate_bank_ids:
                raise ValueError(f"Duplicate bank entry {bid} cannot be manually matched.")
            if bid not in unmatched_bank_map:
                raise ValueError(f"Bank entry {bid} is not available in unmatched_bank.")
            selected_banks.append(unmatched_bank_map[bid])

        if not allow_cross_direction:
            directions = {e.direction for e in selected_ledgers} | {
                e.direction for e in selected_banks
            }
            if len(directions) > 1:
                raise ValueError(
                    "Manual match rejected: mixed CREDIT/DEBIT directions without override."
                )

        # Enforce period lock before mutating any state.
        for entry in selected_ledgers:
            if self._is_date_locked(entry.date):
                self.audit_trail.record(
                    action="PROHIBITED_MANUAL_MATCH",
                    actor=actor,
                    status="BLOCKED",
                    reason=f"Ledger entry {entry.entry_id} ({entry.date}) is in locked period.",
                    ledger_ids=ledger_ids,
                    bank_ids=bank_ids,
                )
                raise PeriodLockedError(
                    f"Cannot manually match ledger {entry.entry_id} in locked period "
                    f"(<= {self.lock_state.locked_through_date})."
                )
        for entry in selected_banks:
            if self._is_date_locked(entry.value_date):
                self.audit_trail.record(
                    action="PROHIBITED_MANUAL_MATCH",
                    actor=actor,
                    status="BLOCKED",
                    reason=f"Bank entry {entry.entry_id} ({entry.value_date}) is in locked period.",
                    ledger_ids=ledger_ids,
                    bank_ids=bank_ids,
                )
                raise PeriodLockedError(
                    f"Cannot manually match bank {entry.entry_id} in locked period "
                    f"(<= {self.lock_state.locked_through_date})."
                )

        ledger_total = sum((e.amount for e in selected_ledgers), Decimal("0.00"))
        bank_total = sum((e.amount for e in selected_banks), Decimal("0.00"))
        amount_diff = bank_total - ledger_total

        new_match = MatchResult(
            match_id=self._next_match_id(),
            match_type=MATCH_TYPE_MANUAL,
            pass_number=self.config.manual_match_pass_number,
            ledger_ids=list(ledger_ids),
            bank_ids=list(bank_ids),
            ledger_total=ledger_total,
            bank_total=bank_total,
            amount_difference=amount_diff,
            confidence=1.0,
            reason=reason,
            is_locked=False,
        )

        candidate_matches = [*self.result.matches, new_match]
        verify_match_uniqueness(candidate_matches, self._duplicate_bank_ids)

        ledger_id_set = set(ledger_ids)
        bank_id_set = set(bank_ids)
        self.result.matches = candidate_matches
        self.result.unmatched_ledger = [
            e for e in self.result.unmatched_ledger if e.entry_id not in ledger_id_set
        ]
        self.result.unmatched_bank = [
            e for e in self.result.unmatched_bank if e.entry_id not in bank_id_set
        ]
        self.recalculate_summary()

        # Automatically reverse any open suspense entry for newly matched bank items.
        for bid in bank_ids:
            suspense_item = self._suspense_by_bank_id.get(bid)
            if suspense_item is not None and suspense_item.status == SUSPENSE_STATUS_OPEN:
                reversal = reverse_suspense_item(
                    suspense_item=suspense_item,
                    match_id=new_match.match_id,
                    posting_date=self.config.as_of_date,
                    config=self.config,
                    audit_trail=self.audit_trail,
                )
                self._gl_postings.append(reversal)

        self.audit_trail.record(
            action="MANUAL_MATCH",
            actor=actor,
            status="SUCCESS",
            reason=reason,
            match_id=new_match.match_id,
            ledger_ids=new_match.ledger_ids,
            bank_ids=new_match.bank_ids,
            amount=bank_total,
            details={"amount_difference": str(amount_diff)},
        )
        return new_match

    def manual_unmatch(
        self,
        match_id: str,
        reason: str,
        actor: str = "operator",
    ) -> Tuple[List[LedgerEntry], List[BankEntry]]:
        """Unmatch an unlocked MatchResult and restore original entries to unmatched lists."""
        target = next((m for m in self.result.matches if m.match_id == match_id), None)
        if target is None:
            raise ValueError(f"Match {match_id} not found.")

        if self._match_touches_locked_period(target):
            self.audit_trail.record(
                action="PROHIBITED_MANUAL_UNMATCH",
                actor=actor,
                status="BLOCKED",
                reason=f"Match {match_id} is locked; unmatch refused. Requested reason: {reason}",
                match_id=match_id,
                ledger_ids=target.ledger_ids,
                bank_ids=target.bank_ids,
            )
            raise PeriodLockedError(f"Cannot unmatch {match_id}: match or period is locked.")

        restored_ledgers: List[LedgerEntry] = []
        for lid in target.ledger_ids:
            if lid not in self._ledger_by_id:
                raise ValueError(f"Cannot restore ledger {lid}: original entry not indexed.")
            restored_ledgers.append(self._ledger_by_id[lid])

        restored_banks: List[BankEntry] = []
        for bid in target.bank_ids:
            if bid not in self._bank_by_id:
                raise ValueError(f"Cannot restore bank {bid}: original entry not indexed.")
            restored_banks.append(self._bank_by_id[bid])

        remaining_matches = [m for m in self.result.matches if m.match_id != match_id]
        verify_match_uniqueness(remaining_matches, self._duplicate_bank_ids)

        existing_unmatched_lids = {e.entry_id for e in self.result.unmatched_ledger}
        existing_unmatched_bids = {e.entry_id for e in self.result.unmatched_bank}

        new_unmatched_ledger = list(self.result.unmatched_ledger) + [
            e for e in restored_ledgers if e.entry_id not in existing_unmatched_lids
        ]
        new_unmatched_bank = list(self.result.unmatched_bank) + [
            e for e in restored_banks if e.entry_id not in existing_unmatched_bids
        ]
        new_unmatched_ledger.sort(key=lambda e: self._ledger_order.get(e.entry_id, 0))
        new_unmatched_bank.sort(key=lambda e: self._bank_order.get(e.entry_id, 0))

        self.result.matches = remaining_matches
        self.result.unmatched_ledger = new_unmatched_ledger
        self.result.unmatched_bank = new_unmatched_bank
        self.recalculate_summary()

        self.audit_trail.record(
            action="MANUAL_UNMATCH",
            actor=actor,
            status="SUCCESS",
            reason=reason,
            match_id=match_id,
            ledger_ids=target.ledger_ids,
            bank_ids=target.bank_ids,
            amount=target.bank_total,
        )
        return restored_ledgers, restored_banks

    def recalculate_summary(self) -> Dict[str, Any]:
        """Recalculate ReconciliationResult.summary including MANUAL matches."""
        by_type: Dict[str, int] = {
            MATCH_TYPE_EXACT: 0,
            MATCH_TYPE_FUZZY_REF: 0,
            MATCH_TYPE_TOLERANCE: 0,
            MATCH_TYPE_ONE_TO_MANY: 0,
            MATCH_TYPE_MANY_TO_ONE: 0,
            MATCH_TYPE_MANUAL: 0,
        }
        for match in self.result.matches:
            by_type[match.match_type] = by_type.get(match.match_type, 0) + 1

        matched_ledger_count = sum(len(m.ledger_ids) for m in self.result.matches)
        matched_bank_count = sum(len(m.bank_ids) for m in self.result.matches)
        matched_ledger_total = sum((m.ledger_total for m in self.result.matches), Decimal("0.00"))
        matched_bank_total = sum((m.bank_total for m in self.result.matches), Decimal("0.00"))

        self.result.summary = {
            "total_ledger_entries": len(self._ledger_by_id),
            "total_eligible_bank_entries": self._eligible_bank_count,
            "duplicate_bank_entries": len(self.result.duplicate_bank),
            "total_matches": len(self.result.matches),
            "matched_ledger_entries": matched_ledger_count,
            "matched_bank_entries": matched_bank_count,
            "unmatched_ledger_entries": len(self.result.unmatched_ledger),
            "unmatched_bank_entries": len(self.result.unmatched_bank),
            "matched_ledger_total": matched_ledger_total,
            "matched_bank_total": matched_bank_total,
            "matches_by_type": by_type,
        }
        return self.result.summary
