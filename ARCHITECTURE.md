# Project Architecture & Team Alignment (CS-056-PS-148)

## 1. Common Language & Runtime
- **Language:** Python 3.x (tested on Python 3.14).
- **Core Dependencies:** Python Standard Library only (`dataclasses`, `datetime`, `decimal`, `csv`, `difflib`, `re`, `typing`, `unittest`) so all 3 modules run cleanly without external package conflicts.
- **Monetary Precision:** All currency amounts use `decimal.Decimal` (never `float`).

---

## 2. Module Allocation
| Member | Module | Scope | Files |
|---|---|---|---|
| **Prardhana** | Module 1: Data Management | CSV loading, transaction validation, bank duplicate detection, base models | `src/models.py`, `src/data_loader.py`, `src/validator.py`, `src/duplicate_detector.py` |
| **Prisha** | Module 2: Matching Engine | 5-pass matching (Exact, Fuzzy Ref, Tolerance, 1-to-Many, Many-to-1), priority & uniqueness enforcement | `src/models.py`, `src/matching_engine.py`, `src/matching/` |
| **Ramya R** | Module 3: Reporting & Exception Management | Bank charges & GL postings, aging buckets & stale cheques, suspense handling, manual match/unmatch, audit trail, BRS & exception reports, period locking | `src/reporting/` (planned) |

---

## 3. Common Transaction & Reconciliation Data Structures (`src/models.py`)

### Input Transaction Models (Module 1)
- `LedgerEntry(entry_id, date, amount, direction, reference, counterparty)`
- `BankEntry(entry_id, value_date, amount, direction, narration, utr_cheque, counterparty=None, is_duplicate=False)`

### Matching & Handoff Models (Module 2 -> Module 3)
- `MatchingConfig`: configurable thresholds (`fuzzy_threshold`, `fuzzy_date_window_days`, `amount_tolerance`, `date_tolerance_days`, `group_date_window_days`, `group_amount_tolerance`, `max_group_size`, `max_candidates_per_group`).
- `MatchResult`:
  - `match_id: str` (e.g., `"M0001"`)
  - `match_type: str` (`EXACT`, `FUZZY_REF`, `TOLERANCE`, `ONE_TO_MANY`, `MANY_TO_ONE`, `MANUAL`)
  - `pass_number: int` (`1..5` for automated passes; `0` or `6` for manual)
  - `ledger_ids: list[str]`
  - `bank_ids: list[str]`
  - `ledger_total: Decimal`
  - `bank_total: Decimal`
  - `amount_difference: Decimal` (`bank_total - ledger_total`)
  - `confidence: float` (`0.0` to `1.0`)
  - `reason: str` (audit-ready explanation)
  - `is_locked: bool` (used by Module 3 period locking)
- `ReconciliationResult`:
  - `matches: list[MatchResult]`
  - `unmatched_ledger: list[LedgerEntry]`
  - `unmatched_bank: list[BankEntry]`
  - `duplicate_bank: list[BankEntry]`
  - `summary: dict[str, Any]`

---

## 4. Architecture & Interfaces

```text
CSV Files (data/ledger.csv, data/bank_statement.csv)
   │
   ▼
Module 1 (Prardhana)
   ├─ load_ledger(), load_bank()            -> list[LedgerEntry], list[BankEntry]
   ├─ validate_ledger_entries(), validate_bank_entries() -> list[str]
   └─ detect_duplicate_bank_entries()       -> sets BankEntry.is_duplicate
   │
   ▼
Module 2 (Prisha) — MatchingEngine(config).run(ledger, bank)
   ├─ Excludes BankEntry.is_duplicate == True
   ├─ Pass 1: Exact matching        (amount, direction, date, normalized ref)
   ├─ Pass 2: Reference fuzzy match (amount, direction, date window, difflib >= threshold)
   ├─ Pass 3: Tolerance matching    (direction, amount/date within tolerance)
   ├─ Pass 4: One-to-many matching  (1 Ledger -> N Bank subset sum)
   ├─ Pass 5: Many-to-one matching  (N Ledger -> 1 Bank subset sum)
   └─ Enforces priority + uniqueness via verify_match_uniqueness()
   │
   ▼  ReconciliationResult
Module 3 (Ramya R)
   ├─ Consumes ReconciliationResult.unmatched_bank / unmatched_ledger / matches
   ├─ Manual match/unmatch updates ReconciliationResult + calls verify_match_uniqueness()
   ├─ Bank charges & GL postings use MatchResult.amount_difference & unmatched bank fees
   ├─ Aging buckets / stale cheques / suspense / BRS / audit trail / period locking
```
