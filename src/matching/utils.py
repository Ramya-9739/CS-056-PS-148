import re
from datetime import date
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Callable, Iterable, List, Optional, Sequence, Tuple, TypeVar

from src.models import BankEntry, LedgerEntry

T = TypeVar("T")

_TOKEN_SPLIT_RE = re.compile(r"[\s,;:|/()]+")
_REF_STRIP_RE = re.compile(r"[^A-Z0-9]")


def normalize_text(value: Optional[str]) -> str:
    """Normalize free text for deterministic comparison."""
    if not value:
        return ""
    return " ".join(value.strip().upper().split())


def normalize_reference(value: Optional[str]) -> str:
    """Normalize a reference code by keeping only uppercase alphanumerics."""
    if not value:
        return ""
    return _REF_STRIP_RE.sub("", value.strip().upper())


def extract_bank_reference_candidates(bank: BankEntry) -> List[str]:
    """Extract normalized reference candidates from bank UTR/cheque and narration."""
    candidates: List[str] = []
    seen = set()

    def _add(raw: Optional[str]) -> None:
        norm = normalize_reference(raw)
        if norm and norm not in seen:
            seen.add(norm)
            candidates.append(norm)

    _add(bank.utr_cheque)

    raw_tokens = [tok for tok in _TOKEN_SPLIT_RE.split(bank.narration or "") if tok]
    for tok in raw_tokens:
        _add(tok)

    # Also combine adjacent tokens (e.g., "INV 001" -> "INV001").
    for idx in range(len(raw_tokens) - 1):
        _add(f"{raw_tokens[idx]}{raw_tokens[idx + 1]}")

    return candidates


def reference_exact_match(ledger: LedgerEntry, bank: BankEntry) -> bool:
    """Return True if the normalized ledger reference matches a bank reference token."""
    ledger_ref = normalize_reference(ledger.reference)
    if not ledger_ref:
        return False
    return ledger_ref in extract_bank_reference_candidates(bank)


def reference_fuzzy_score(ledger: LedgerEntry, bank: BankEntry) -> float:
    """Return highest SequenceMatcher ratio between ledger reference and bank tokens."""
    ledger_ref = normalize_reference(ledger.reference)
    if not ledger_ref:
        return 0.0

    candidates = extract_bank_reference_candidates(bank)
    if not candidates:
        return 0.0

    return max(SequenceMatcher(None, ledger_ref, cand).ratio() for cand in candidates)


def counterparty_match_score(ledger: LedgerEntry, bank: BankEntry) -> float:
    """Estimate counterparty similarity in [0.0, 1.0] using counterparty or narration."""
    ledger_cp = normalize_text(ledger.counterparty)
    if not ledger_cp:
        return 0.0

    bank_cp = normalize_text(bank.counterparty)
    if bank_cp:
        return SequenceMatcher(None, ledger_cp, bank_cp).ratio()

    narration = normalize_text(bank.narration)
    if ledger_cp in narration:
        return 0.9
    return 0.0


def days_apart(first: date, second: date) -> int:
    """Return absolute calendar day difference between two dates."""
    return abs((first - second).days)


def find_best_subset(
    target_amount: Decimal,
    candidates: Sequence[T],
    amount_fn: Callable[[T], Decimal],
    score_fn: Callable[[T], Tuple[float, int]],
    max_size: int,
    tolerance: Decimal,
    max_candidates: int,
) -> Optional[Tuple[List[T], Decimal, float]]:
    """Find the highest-priority subset of size >= 2 summing within tolerance of target.

    Returns (selected_items, total_amount, avg_affinity) or None.
    """
    if max_size < 2 or len(candidates) < 2:
        return None

    # Sort deterministically by affinity desc, date_gap asc, then amount desc.
    ranked = sorted(
        (c for c in candidates if Decimal("0") < amount_fn(c) <= target_amount + tolerance),
        key=lambda item: (-score_fn(item)[0], score_fn(item)[1], -amount_fn(item)),
    )[:max_candidates]

    if len(ranked) < 2:
        return None

    amounts = [amount_fn(item) for item in ranked]
    scores = [score_fn(item) for item in ranked]

    # Suffix sums enable tight lower-bound pruning when remaining sum cannot reach target.
    n = len(ranked)
    suffix_sum: List[Decimal] = [Decimal("0")] * (n + 1)
    for idx in range(n - 1, -1, -1):
        suffix_sum[idx] = suffix_sum[idx + 1] + amounts[idx]

    best_indices: Optional[List[int]] = None
    best_rank: Optional[Tuple[Decimal, int, float, int]] = None
    best_total = Decimal("0")
    best_avg_affinity = 0.0

    chosen: List[int] = []

    def _search(start: int, running_sum: Decimal) -> None:
        nonlocal best_indices, best_rank, best_total, best_avg_affinity

        if len(chosen) >= 2:
            diff = abs(running_sum - target_amount)
            if diff <= tolerance:
                avg_aff = sum(scores[i][0] for i in chosen) / len(chosen)
                total_date_gap = sum(scores[i][1] for i in chosen)
                rank = (diff, len(chosen), -avg_aff, total_date_gap)
                if best_rank is None or rank < best_rank:
                    best_rank = rank
                    best_indices = list(chosen)
                    best_total = running_sum
                    best_avg_affinity = avg_aff

        if len(chosen) == max_size or start >= n:
            return

        if running_sum + suffix_sum[start] < target_amount - tolerance:
            return

        for idx in range(start, n):
            new_sum = running_sum + amounts[idx]
            if new_sum > target_amount + tolerance:
                continue
            chosen.append(idx)
            _search(idx + 1, new_sum)
            chosen.pop()

    _search(0, Decimal("0"))

    if best_indices is None:
        return None

    return [ranked[i] for i in best_indices], best_total, best_avg_affinity
