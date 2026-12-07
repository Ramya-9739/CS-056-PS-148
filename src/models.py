
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, List, Optional


MATCH_TYPE_EXACT = "EXACT"
MATCH_TYPE_FUZZY_REF = "FUZZY_REF"
MATCH_TYPE_TOLERANCE = "TOLERANCE"
MATCH_TYPE_ONE_TO_MANY = "ONE_TO_MANY"
MATCH_TYPE_MANY_TO_ONE = "MANY_TO_ONE"
MATCH_TYPE_MANUAL = "MANUAL"


@dataclass
class LedgerEntry:
    entry_id: str
    date: date
    amount: Decimal
    direction: str
    reference: str
    counterparty: str


@dataclass
class BankEntry:
    entry_id: str
    value_date: date
    amount: Decimal
    direction: str
    narration: str
    utr_cheque: str
    counterparty: Optional[str] = None
    is_duplicate: bool = False


@dataclass
class MatchingConfig:
    """Configuration thresholds for the five-pass matching engine."""

    fuzzy_threshold: float = 0.80
    fuzzy_date_window_days: int = 3
    amount_tolerance: Decimal = Decimal("5.00")
    date_tolerance_days: int = 3
    group_date_window_days: int = 5
    group_amount_tolerance: Decimal = Decimal("0.00")
    max_group_size: int = 5
    max_candidates_per_group: int = 20


@dataclass
class MatchResult:
    """Represents a single reconciliation match across one or more entries."""

    match_id: str
    match_type: str
    pass_number: int
    ledger_ids: List[str]
    bank_ids: List[str]
    ledger_total: Decimal
    bank_total: Decimal
    amount_difference: Decimal
    confidence: float
    reason: str = ""
    is_locked: bool = False


@dataclass
class ReconciliationResult:
    """Output contract produced by Module 2 and consumed by Module 3."""

    matches: List[MatchResult] = field(default_factory=list)
    unmatched_ledger: List[LedgerEntry] = field(default_factory=list)
    unmatched_bank: List[BankEntry] = field(default_factory=list)
    duplicate_bank: List[BankEntry] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
