"""BRS generation, consolidated exception reporting, and text/JSON/CSV exporters."""

import csv
import dataclasses
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

from src.models import BankEntry, LedgerEntry, ReconciliationResult
from src.reporting.audit import AuditTrail
from src.reporting.charges_gl import (
    classify_bank_charge,
    generate_tolerance_gl_postings,
    process_bank_charges,
)
from src.reporting.exceptions import (
    classify_aging,
    detect_stale_cheques,
    identify_suspense_candidates,
)
from src.reporting.models import (
    AGING_BUCKETS,
    BRSReport,
    BRS_STATUS_BALANCED,
    BRS_STATUS_UNBALANCED,
    ExceptionReport,
    GLPostingEntry,
    PeriodLockState,
    ReportingConfig,
    SuspenseItem,
)


def _to_json_compatible(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {k: _to_json_compatible(v) for k, v in dataclasses.asdict(obj).items()}
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, set):
        return sorted(_to_json_compatible(item) for item in obj)
    if isinstance(obj, dict):
        return {str(k): _to_json_compatible(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_json_compatible(item) for item in obj]
    return obj


def generate_brs(
    result: ReconciliationResult,
    ledger_entries: Sequence[LedgerEntry],
    bank_entries: Sequence[BankEntry],
    ledger_opening_balance: Decimal = Decimal("0.00"),
    bank_opening_balance: Decimal = Decimal("0.00"),
    bank_closing_balance: Optional[Decimal] = None,
    config: Optional[ReportingConfig] = None,
) -> BRSReport:
    """Compute the Bank Reconciliation Statement using the PS-148 formula."""
    cfg = config or ReportingConfig()
    eligible_bank = [e for e in bank_entries if not e.is_duplicate]

    ledger_credits = sum(
        (e.amount for e in ledger_entries if e.direction == "CREDIT"), Decimal("0.00")
    )
    ledger_debits = sum(
        (e.amount for e in ledger_entries if e.direction == "DEBIT"), Decimal("0.00")
    )
    balance_per_books = ledger_opening_balance + ledger_credits - ledger_debits

    if bank_closing_balance is not None:
        actual_balance_per_bank = bank_closing_balance
    else:
        bank_credits = sum(
            (e.amount for e in eligible_bank if e.direction == "CREDIT"), Decimal("0.00")
        )
        bank_debits = sum(
            (e.amount for e in eligible_bank if e.direction == "DEBIT"), Decimal("0.00")
        )
        actual_balance_per_bank = bank_opening_balance + bank_credits - bank_debits

    cheques_issued_not_presented = sum(
        (e.amount for e in result.unmatched_ledger if e.direction == "DEBIT"),
        Decimal("0.00"),
    )
    cheques_deposited_not_credited = sum(
        (e.amount for e in result.unmatched_ledger if e.direction == "CREDIT"),
        Decimal("0.00"),
    )
    bank_credits_not_in_books = sum(
        (e.amount for e in result.unmatched_bank if e.direction == "CREDIT"),
        Decimal("0.00"),
    )
    bank_debits_not_in_books = sum(
        (e.amount for e in result.unmatched_bank if e.direction == "DEBIT"),
        Decimal("0.00"),
    )

    computed_balance_per_bank = (
        balance_per_books
        + cheques_issued_not_presented
        - cheques_deposited_not_credited
        + bank_credits_not_in_books
        - bank_debits_not_in_books
    )

    difference = actual_balance_per_bank - computed_balance_per_bank
    is_balanced = difference == Decimal("0.00")
    status = BRS_STATUS_BALANCED if is_balanced else BRS_STATUS_UNBALANCED

    notes: List[str] = []
    if not is_balanced:
        notes.append(f"UNBALANCED: BRS difference of {difference} detected.")
        if bank_opening_balance != ledger_opening_balance:
            notes.append(
                f"Opening balance difference: bank ({bank_opening_balance}) vs "
                f"ledger ({ledger_opening_balance})."
            )
        nonzero_match_diffs = [
            m for m in result.matches if m.amount_difference != Decimal("0.00")
        ]
        if nonzero_match_diffs:
            notes.append(
                f"{len(nonzero_match_diffs)} matched item(s) carry non-zero amount_difference."
            )

    return BRSReport(
        as_of_date=cfg.as_of_date,
        ledger_opening_balance=ledger_opening_balance,
        bank_opening_balance=bank_opening_balance,
        balance_per_books=balance_per_books,
        cheques_issued_not_presented=cheques_issued_not_presented,
        cheques_deposited_not_credited=cheques_deposited_not_credited,
        bank_credits_not_in_books=bank_credits_not_in_books,
        bank_debits_not_in_books=bank_debits_not_in_books,
        computed_balance_per_bank=computed_balance_per_bank,
        actual_balance_per_bank=actual_balance_per_bank,
        difference=difference,
        status=status,
        is_balanced=is_balanced,
        notes=notes,
    )


def generate_exception_report(
    result: ReconciliationResult,
    config: Optional[ReportingConfig] = None,
    ledger_entries: Optional[Sequence[LedgerEntry]] = None,
    bank_entries: Optional[Sequence[BankEntry]] = None,
    audit_trail: Optional[AuditTrail] = None,
    suspense_items: Optional[Sequence[SuspenseItem]] = None,
    gl_postings: Optional[Sequence[GLPostingEntry]] = None,
    lock_state: Optional[PeriodLockState] = None,
) -> ExceptionReport:
    """Build consolidated ExceptionReport from ReconciliationResult and Module 3 rules."""
    cfg = config or ReportingConfig()
    ledger_map = {e.entry_id: e for e in ledger_entries} if ledger_entries else None
    bank_map = {e.entry_id: e for e in bank_entries} if bank_entries else None

    aged_ledger, aged_bank, aging_summary = classify_aging(
        result.unmatched_ledger,
        result.unmatched_bank,
        cfg.as_of_date,
        cfg,
    )
    stale_cheques = detect_stale_cheques(result.unmatched_ledger, cfg.as_of_date, cfg)

    charge_gl_postings, high_value_charges = process_bank_charges(
        result.unmatched_bank,
        cfg,
        audit_trail=audit_trail,
    )
    auto_posted_charges = [
        entry
        for entry in result.unmatched_bank
        if classify_bank_charge(entry, cfg) is not None
        and entry.amount <= cfg.bank_charge_auto_post_limit
    ]

    tolerance_gl_postings = generate_tolerance_gl_postings(
        result.matches,
        ledger_map=ledger_map,
        bank_map=bank_map,
        config=cfg,
        audit_trail=audit_trail,
    )

    if suspense_items is None:
        resolved_suspense, suspense_gl_postings = identify_suspense_candidates(
            result.unmatched_bank,
            cfg.as_of_date,
            cfg,
            audit_trail=audit_trail,
        )
    else:
        resolved_suspense = list(suspense_items)
        suspense_gl_postings = []

    combined_postings: List[GLPostingEntry] = []
    if gl_postings is not None:
        combined_postings.extend(gl_postings)
    combined_postings.extend(charge_gl_postings)
    combined_postings.extend(tolerance_gl_postings)
    combined_postings.extend(suspense_gl_postings)

    matching_differences = [
        match for match in result.matches if match.amount_difference != Decimal("0.00")
    ]

    return ExceptionReport(
        as_of_date=cfg.as_of_date,
        unmatched_ledger=aged_ledger,
        unmatched_bank=aged_bank,
        duplicate_bank=list(result.duplicate_bank),
        stale_cheques=stale_cheques,
        high_value_bank_charges=high_value_charges,
        auto_posted_bank_charges=auto_posted_charges,
        suspense_items=resolved_suspense,
        matching_differences=matching_differences,
        gl_postings=combined_postings,
        aging_summary=aging_summary,
        period_lock=lock_state,
    )


def format_brs_text(report: BRSReport) -> str:
    """Format a BRSReport as a human-readable statement."""
    lines = [
        f"BANK RECONCILIATION STATEMENT (As of {report.as_of_date.isoformat()})",
        "=" * 64,
        f"Ledger Opening Balance                : {report.ledger_opening_balance:>14}",
        f"Bank Opening Balance                  : {report.bank_opening_balance:>14}",
        f"Balance per Books                     : {report.balance_per_books:>14}",
        f"+ Cheques Issued Not Presented        : {report.cheques_issued_not_presented:>14}",
        f"- Cheques Deposited Not Credited      : {report.cheques_deposited_not_credited:>14}",
        f"+ Bank Credits Not in Books           : {report.bank_credits_not_in_books:>14}",
        f"- Bank Debits Not in Books            : {report.bank_debits_not_in_books:>14}",
        "-" * 64,
        f"Computed Balance per Bank             : {report.computed_balance_per_bank:>14}",
        f"Actual Balance per Bank               : {report.actual_balance_per_bank:>14}",
        f"Difference                            : {report.difference:>14}",
        f"Status                                : {report.status}",
    ]
    if report.notes:
        lines.append("-" * 64)
        for note in report.notes:
            lines.append(f"Note: {note}")
    return "\n".join(lines)


def format_exception_report_text(report: ExceptionReport) -> str:
    """Format an ExceptionReport as a human-readable summary."""
    lines = [
        f"EXCEPTION REPORT (As of {report.as_of_date.isoformat()})",
        "=" * 64,
        f"Unmatched Ledger Entries      : {len(report.unmatched_ledger)}",
        f"Unmatched Bank Entries        : {len(report.unmatched_bank)}",
        f"Duplicate Bank Entries        : {len(report.duplicate_bank)}",
        f"Stale Cheques (>90 days)      : {len(report.stale_cheques)}",
        f"High-Value Bank Charges (>5k) : {len(report.high_value_bank_charges)}",
        f"Auto-Posted Bank Charges      : {len(report.auto_posted_bank_charges)}",
        f"Suspense Items (>30d CREDIT)  : {len(report.suspense_items)}",
        f"Matching Differences          : {len(report.matching_differences)}",
        f"GL Postings Generated         : {len(report.gl_postings)}",
        "-" * 64,
        "Aging Summary:",
    ]
    for bucket in AGING_BUCKETS:
        b = report.aging_summary.get(bucket, {})
        lines.append(
            f"  {bucket:>5} days | Ledger: {b.get('ledger_count', 0):>3} ({b.get('ledger_total', Decimal('0.00'))}) | "
            f"Bank: {b.get('bank_count', 0):>3} ({b.get('bank_total', Decimal('0.00'))})"
        )
    return "\n".join(lines)


def export_report_json(
    report: Union[BRSReport, ExceptionReport],
    file_path: Union[str, Path],
) -> None:
    """Serialize a BRSReport or ExceptionReport to a JSON file."""
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(_to_json_compatible(report), handle, indent=2)


def export_gl_postings_csv(
    postings: Sequence[GLPostingEntry],
    file_path: Union[str, Path],
) -> None:
    """Export GLPostingEntry records to CSV."""
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "posting_id",
        "posting_date",
        "category",
        "debit_account",
        "credit_account",
        "amount",
        "source_id",
        "is_reversal",
        "description",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for posting in postings:
            writer.writerow(
                {
                    "posting_id": posting.posting_id,
                    "posting_date": posting.posting_date.isoformat(),
                    "category": posting.category,
                    "debit_account": posting.debit_account,
                    "credit_account": posting.credit_account,
                    "amount": str(posting.amount),
                    "source_id": posting.source_id,
                    "is_reversal": str(posting.is_reversal),
                    "description": posting.description,
                }
            )


def export_exceptions_csv(
    report: ExceptionReport,
    file_path: Union[str, Path],
) -> None:
    """Export aged unmatched ledger and bank exceptions to CSV."""
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "source",
        "entry_id",
        "entry_date",
        "amount",
        "direction",
        "reference_or_utr",
        "counterparty_or_narration",
        "age_days",
        "aging_bucket",
        "is_stale_cheque",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for item in [*report.unmatched_ledger, *report.unmatched_bank]:
            writer.writerow(
                {
                    "source": item.source,
                    "entry_id": item.entry_id,
                    "entry_date": item.entry_date.isoformat(),
                    "amount": str(item.amount),
                    "direction": item.direction,
                    "reference_or_utr": item.reference_or_utr,
                    "counterparty_or_narration": item.counterparty_or_narration,
                    "age_days": item.age_days,
                    "aging_bucket": item.aging_bucket,
                    "is_stale_cheque": str(item.is_stale_cheque),
                }
            )
