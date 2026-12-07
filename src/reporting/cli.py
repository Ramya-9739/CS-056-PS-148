"""Command-line entry point running Module 1 -> Module 2 -> Module 3."""

import argparse
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Optional, Sequence

from src.data_loader import load_bank, load_ledger
from src.duplicate_detector import detect_duplicate_bank_entries
from src.matching_engine import MatchingEngine
from src.reporting.audit import AuditTrail
from src.reporting.manual_ops import ReconciliationManager
from src.reporting.models import ReportingConfig
from src.reporting.reports import (
    export_exceptions_csv,
    export_gl_postings_csv,
    export_report_json,
    format_brs_text,
    format_exception_report_text,
    generate_brs,
    generate_exception_report,
)
from src.validator import validate_bank_entries, validate_ledger_entries


def build_parser() -> argparse.ArgumentParser:
    """Construct the command-line argument parser."""
    parser = argparse.ArgumentParser(
        description="Run Bank Reconciliation Matching Engine & Reporting (CS-056-PS-148)."
    )
    parser.add_argument("--ledger", required=True, help="Path to ledger CSV file.")
    parser.add_argument("--bank", required=True, help="Path to bank statement CSV file.")
    parser.add_argument(
        "--as-of",
        default=date.today().isoformat(),
        help="As-of date (YYYY-MM-DD) for aging, stale cheques, and suspense.",
    )
    parser.add_argument(
        "--ledger-opening",
        default="0.00",
        help="Opening balance for books/ledger.",
    )
    parser.add_argument(
        "--bank-opening",
        default="0.00",
        help="Opening balance for bank statement.",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Optional directory to write JSON/CSV reports and audit trail.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Execute full reconciliation and reporting pipeline from CLI arguments."""
    args = build_parser().parse_args(argv)
    as_of = date.fromisoformat(args.as_of)
    ledger_opening = Decimal(args.ledger_opening)
    bank_opening = Decimal(args.bank_opening)

    ledger_entries = load_ledger(args.ledger)
    bank_entries = load_bank(args.bank)

    errors = validate_ledger_entries(ledger_entries) + validate_bank_entries(bank_entries)
    if errors:
        raise ValueError("Validation failed:\n" + "\n".join(errors))

    detect_duplicate_bank_entries(bank_entries)
    result = MatchingEngine().run(ledger_entries, bank_entries)

    config = ReportingConfig(as_of_date=as_of)
    audit_trail = AuditTrail()
    manager = ReconciliationManager(
        result=result,
        ledger_entries=ledger_entries,
        bank_entries=bank_entries,
        config=config,
        audit_trail=audit_trail,
    )
    manager.identify_open_suspense()

    brs = generate_brs(
        result=result,
        ledger_entries=ledger_entries,
        bank_entries=bank_entries,
        ledger_opening_balance=ledger_opening,
        bank_opening_balance=bank_opening,
        config=config,
    )
    exc_report = generate_exception_report(
        result=result,
        config=config,
        ledger_entries=ledger_entries,
        bank_entries=bank_entries,
        audit_trail=audit_trail,
        suspense_items=manager.suspense_items,
        gl_postings=manager.gl_postings,
        lock_state=manager.lock_state,
    )

    print(format_brs_text(brs))
    print()
    print(format_exception_report_text(exc_report))

    if args.output_dir:
        out_dir = Path(args.output_dir)
        export_report_json(brs, out_dir / "brs_report.json")
        export_report_json(exc_report, out_dir / "exception_report.json")
        export_gl_postings_csv(exc_report.gl_postings, out_dir / "gl_postings.csv")
        export_exceptions_csv(exc_report, out_dir / "exceptions.csv")
        audit_trail.export_json(out_dir / "audit_trail.json")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
