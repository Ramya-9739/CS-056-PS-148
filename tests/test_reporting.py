"""Comprehensive unit tests for Module 3: Reporting and Exception Management."""

import json
import tempfile
import unittest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from src.data_loader import load_bank, load_ledger
from src.duplicate_detector import detect_duplicate_bank_entries
from src.matching_engine import MatchingEngine, reconcile
from src.models import (
    BankEntry,
    LedgerEntry,
    MATCH_TYPE_EXACT,
    MATCH_TYPE_MANUAL,
    MATCH_TYPE_TOLERANCE,
)
from src.reporting import (
    AGING_BUCKET_0_7,
    AGING_BUCKET_31_90,
    AGING_BUCKET_8_30,
    AGING_BUCKET_GT_90,
    AuditTrail,
    BRS_STATUS_BALANCED,
    BRS_STATUS_UNBALANCED,
    PeriodLockedError,
    ReconciliationManager,
    ReportingConfig,
    SUSPENSE_STATUS_OPEN,
    SUSPENSE_STATUS_REVERSED,
    assign_aging_bucket,
    classify_aging,
    classify_bank_charge,
    detect_stale_cheques,
    export_exceptions_csv,
    export_gl_postings_csv,
    export_report_json,
    format_brs_text,
    format_exception_report_text,
    generate_brs,
    generate_exception_report,
    generate_tolerance_gl_postings,
    identify_suspense_candidates,
    process_bank_charges,
)
from src.reporting.cli import main as cli_main


class TestAgingAndStaleCheques(unittest.TestCase):
    def setUp(self) -> None:
        self.as_of = date(2026, 12, 31)
        self.config = ReportingConfig(as_of_date=self.as_of)

    def test_aging_bucket_exact_boundaries(self) -> None:
        self.assertEqual(assign_aging_bucket(0), AGING_BUCKET_0_7)
        self.assertEqual(assign_aging_bucket(7), AGING_BUCKET_0_7)
        self.assertEqual(assign_aging_bucket(8), AGING_BUCKET_8_30)
        self.assertEqual(assign_aging_bucket(30), AGING_BUCKET_8_30)
        self.assertEqual(assign_aging_bucket(31), AGING_BUCKET_31_90)
        self.assertEqual(assign_aging_bucket(90), AGING_BUCKET_31_90)
        self.assertEqual(assign_aging_bucket(91), AGING_BUCKET_GT_90)

    def test_classify_aging_aggregates_counts_and_decimal_totals(self) -> None:
        ledgers = [
            LedgerEntry("L0", self.as_of, Decimal("100.00"), "DEBIT", "INV0", "A"),
            LedgerEntry("L7", self.as_of - timedelta(days=7), Decimal("200.00"), "DEBIT", "INV7", "A"),
            LedgerEntry("L8", self.as_of - timedelta(days=8), Decimal("300.00"), "CREDIT", "INV8", "A"),
            LedgerEntry("L30", self.as_of - timedelta(days=30), Decimal("400.00"), "CREDIT", "INV30", "A"),
        ]
        banks = [
            BankEntry("B31", self.as_of - timedelta(days=31), Decimal("500.00"), "CREDIT", "NEFT", "U1"),
            BankEntry("B90", self.as_of - timedelta(days=90), Decimal("600.00"), "DEBIT", "RTGS", "U2"),
            BankEntry("B91", self.as_of - timedelta(days=91), Decimal("700.00"), "CREDIT", "IMPS", "U3"),
        ]

        aged_l, aged_b, summary = classify_aging(ledgers, banks, self.as_of, self.config)
        self.assertEqual(len(aged_l), 4)
        self.assertEqual(len(aged_b), 3)
        self.assertEqual(summary[AGING_BUCKET_0_7]["ledger_count"], 2)
        self.assertEqual(summary[AGING_BUCKET_0_7]["ledger_total"], Decimal("300.00"))
        self.assertEqual(summary[AGING_BUCKET_8_30]["ledger_count"], 2)
        self.assertEqual(summary[AGING_BUCKET_8_30]["ledger_total"], Decimal("700.00"))
        self.assertEqual(summary[AGING_BUCKET_31_90]["bank_count"], 2)
        self.assertEqual(summary[AGING_BUCKET_31_90]["bank_total"], Decimal("1100.00"))
        self.assertEqual(summary[AGING_BUCKET_GT_90]["bank_count"], 1)
        self.assertEqual(summary[AGING_BUCKET_GT_90]["bank_total"], Decimal("700.00"))

    def test_stale_cheque_boundary_90_vs_91_days(self) -> None:
        chq_90 = LedgerEntry(
            "L_90",
            self.as_of - timedelta(days=90),
            Decimal("1500.00"),
            "DEBIT",
            "CHQ1001",
            "Vendor A",
        )
        chq_91 = LedgerEntry(
            "L_91",
            self.as_of - timedelta(days=91),
            Decimal("2500.00"),
            "DEBIT",
            "CHEQUE-1002",
            "Vendor B",
        )
        chq_credit_91 = LedgerEntry(
            "L_CR_91",
            self.as_of - timedelta(days=91),
            Decimal("3500.00"),
            "CREDIT",
            "CHQ1003",
            "Customer C",
        )

        stale = detect_stale_cheques([chq_90, chq_91, chq_credit_91], self.as_of, self.config)
        self.assertEqual([item.entry_id for item in stale], ["L_91"])
        self.assertTrue(stale[0].is_stale_cheque)
        self.assertEqual(stale[0].age_days, 91)


class TestBankChargesAndToleranceGL(unittest.TestCase):
    def setUp(self) -> None:
        self.as_of = date(2026, 12, 31)
        self.config = ReportingConfig(as_of_date=self.as_of)

    def test_bank_charge_patterns_and_5000_boundary(self) -> None:
        audit = AuditTrail()
        b_exact_5000 = BankEntry(
            "B1",
            date(2026, 12, 10),
            Decimal("5000.00"),
            "DEBIT",
            "NEFT CHG DEC",
            "UTR1",
        )
        b_over_5000 = BankEntry(
            "B2",
            date(2026, 12, 11),
            Decimal("5000.01"),
            "DEBIT",
            "GST ON CHG DEC",
            "UTR2",
        )
        b_sms = BankEntry(
            "B3",
            date(2026, 12, 12),
            Decimal("29.50"),
            "DEBIT",
            "QTRLY SMS CHG",
            "UTR3",
        )
        b_credit_chg = BankEntry(
            "B4",
            date(2026, 12, 12),
            Decimal("100.00"),
            "CREDIT",
            "REVERSAL CHG",
            "UTR4",
        )

        self.assertEqual(classify_bank_charge(b_exact_5000, self.config), "CHG")
        self.assertEqual(classify_bank_charge(b_over_5000, self.config), "GST ON CHG")
        self.assertEqual(classify_bank_charge(b_sms, self.config), "SMS CHG")
        self.assertIsNone(classify_bank_charge(b_credit_chg, self.config))

        postings, high_value = process_bank_charges(
            [b_exact_5000, b_over_5000, b_sms, b_credit_chg],
            self.config,
            audit_trail=audit,
        )

        self.assertEqual([p.source_id for p in postings], ["B1", "B3"])
        self.assertEqual(postings[0].amount, Decimal("5000.00"))
        self.assertEqual(postings[0].debit_account, self.config.bank_charges_gl_account)
        self.assertEqual(postings[0].credit_account, self.config.bank_gl_account)
        self.assertEqual([b.entry_id for b in high_value], ["B2"])
        self.assertEqual(len(audit.filter_by_action("BANK_CHARGE_AUTO_POST")), 2)
        self.assertEqual(len(audit.filter_by_action("BANK_CHARGE_EXCEPTION")), 1)

    def test_tolerance_rounding_gl_posting(self) -> None:
        ledgers = [
            LedgerEntry("L1", date(2026, 12, 5), Decimal("3000.00"), "CREDIT", "INV555", "Beta"),
        ]
        banks = [
            BankEntry("B1", date(2026, 12, 6), Decimal("2996.00"), "CREDIT", "RTGS Beta", "UTR8", "Beta"),
        ]
        result = reconcile(ledgers, banks)
        self.assertEqual(result.matches[0].match_type, MATCH_TYPE_TOLERANCE)
        self.assertEqual(result.matches[0].amount_difference, Decimal("-4.00"))

        audit = AuditTrail()
        postings = generate_tolerance_gl_postings(
            result.matches,
            ledger_map={"L1": ledgers[0]},
            bank_map={"B1": banks[0]},
            config=self.config,
            audit_trail=audit,
        )
        self.assertEqual(len(postings), 1)
        self.assertEqual(postings[0].amount, Decimal("4.00"))
        self.assertEqual(postings[0].debit_account, self.config.rounding_expense_gl_account)
        self.assertEqual(postings[0].credit_account, self.config.bank_gl_account)
        self.assertEqual(len(audit.filter_by_action("TOLERANCE_GL_POSTING")), 1)


class TestSuspenseAndManualOperations(unittest.TestCase):
    def setUp(self) -> None:
        self.as_of = date(2026, 12, 31)
        self.config = ReportingConfig(as_of_date=self.as_of)

    def test_suspense_boundary_30_vs_31_and_duplicate_exclusion(self) -> None:
        b_cr_30 = BankEntry(
            "B30",
            self.as_of - timedelta(days=30),
            Decimal("1000.00"),
            "CREDIT",
            "NEFT UNKNOWN",
            "U30",
        )
        b_cr_31 = BankEntry(
            "B31",
            self.as_of - timedelta(days=31),
            Decimal("2000.00"),
            "CREDIT",
            "NEFT UNIDENTIFIED",
            "U31",
        )
        b_dr_35 = BankEntry(
            "B35_DR",
            self.as_of - timedelta(days=35),
            Decimal("500.00"),
            "DEBIT",
            "UNKNOWN DEBIT",
            "U35",
        )
        b_dup_35 = BankEntry(
            "B35_DUP",
            self.as_of - timedelta(days=35),
            Decimal("900.00"),
            "CREDIT",
            "DUP CREDIT",
            "UDUP",
            is_duplicate=True,
        )

        audit = AuditTrail()
        items, postings = identify_suspense_candidates(
            [b_cr_30, b_cr_31, b_dr_35, b_dup_35],
            self.as_of,
            self.config,
            audit_trail=audit,
        )

        self.assertEqual([i.bank_entry_id for i in items], ["B31"])
        self.assertEqual(items[0].status, SUSPENSE_STATUS_OPEN)
        self.assertEqual(len(postings), 1)
        self.assertEqual(postings[0].debit_account, self.config.bank_gl_account)
        self.assertEqual(postings[0].credit_account, self.config.suspense_gl_account)
        self.assertEqual(postings[0].amount, Decimal("2000.00"))

    def test_manual_match_reverses_suspense_and_updates_summary(self) -> None:
        l1 = LedgerEntry(
            "L1",
            self.as_of - timedelta(days=35),
            Decimal("2000.00"),
            "CREDIT",
            "MANUAL-REF",
            "Customer X",
        )
        b1 = BankEntry(
            "B1",
            self.as_of - timedelta(days=31),
            Decimal("2000.00"),
            "CREDIT",
            "Unidentified wire",
            "UTR999",
        )
        result = reconcile([l1], [b1])
        self.assertEqual(result.matches, [])

        manager = ReconciliationManager(result, [l1], [b1], config=self.config)
        suspense_items, _ = manager.identify_open_suspense()
        self.assertEqual(len(suspense_items), 1)
        self.assertEqual(suspense_items[0].status, SUSPENSE_STATUS_OPEN)

        match = manager.manual_match(["L1"], ["B1"], reason="Confirmed with Customer X")
        self.assertEqual(match.match_type, MATCH_TYPE_MANUAL)
        self.assertEqual(match.amount_difference, Decimal("0.00"))
        self.assertEqual(result.unmatched_ledger, [])
        self.assertEqual(result.unmatched_bank, [])
        self.assertEqual(result.summary["total_matches"], 1)
        self.assertEqual(result.summary["matches_by_type"][MATCH_TYPE_MANUAL], 1)

        self.assertEqual(manager.suspense_items[0].status, SUSPENSE_STATUS_REVERSED)
        self.assertEqual(manager.suspense_items[0].matched_match_id, match.match_id)
        reversals = [p for p in manager.gl_postings if p.is_reversal]
        self.assertEqual(len(reversals), 1)
        self.assertEqual(reversals[0].debit_account, self.config.suspense_gl_account)
        self.assertEqual(reversals[0].credit_account, self.config.bank_gl_account)

    def test_manual_unmatch_restores_entries_and_period_lock_blocks_prohibited_ops(self) -> None:
        l1 = LedgerEntry("L1", date(2026, 11, 15), Decimal("1000.00"), "CREDIT", "INV1", "ABC")
        b1 = BankEntry("B1", date(2026, 11, 15), Decimal("1000.00"), "CREDIT", "Payment INV1", "U1", "ABC")
        l2 = LedgerEntry("L2", date(2026, 11, 20), Decimal("500.00"), "DEBIT", "BILL2", "XYZ")
        b2 = BankEntry("B2", date(2026, 11, 28), Decimal("550.00"), "DEBIT", "Unlinked", "U2", "XYZ")

        result = reconcile([l1, l2], [b1, b2])
        self.assertEqual(len(result.matches), 1)

        manager = ReconciliationManager(result, [l1, l2], [b1, b2], config=self.config)
        # First verify unmatch works before locking
        restored_l, restored_b = manager.manual_unmatch("M0001", reason="Re-checking")
        self.assertEqual([e.entry_id for e in restored_l], ["L1"])
        self.assertEqual([e.entry_id for e in restored_b], ["B1"])
        self.assertEqual(len(result.unmatched_ledger), 2)
        self.assertEqual(len(result.unmatched_bank), 2)

        # Rematch manually, then lock November 2026
        locked_match = manager.manual_match(["L1"], ["B1"], reason="Verified")
        locked_count = manager.lock_period(date(2026, 11, 30), reason="Nov close", actor="ramya")
        self.assertEqual(locked_count, 1)
        self.assertTrue(locked_match.is_locked)

        with self.assertRaises(PeriodLockedError):
            manager.manual_unmatch(locked_match.match_id, reason="Attempt unmatch", actor="ramya")

        with self.assertRaises(PeriodLockedError):
            manager.manual_match(["L2"], ["B2"], reason="Attempt late match", actor="ramya")

        blocked_unmatches = manager.audit_trail.filter_by_action("PROHIBITED_MANUAL_UNMATCH")
        blocked_matches = manager.audit_trail.filter_by_action("PROHIBITED_MANUAL_MATCH")
        self.assertEqual(len(blocked_unmatches), 1)
        self.assertEqual(blocked_unmatches[0].status, "BLOCKED")
        self.assertEqual(len(blocked_matches), 1)
        self.assertEqual(blocked_matches[0].status, "BLOCKED")


class TestBRSAndExceptionReports(unittest.TestCase):
    def setUp(self) -> None:
        self.as_of = date(2026, 12, 31)
        self.config = ReportingConfig(as_of_date=self.as_of)

    def test_brs_balanced_with_all_formula_components(self) -> None:
        ledgers = [
            # Matched exact
            LedgerEntry("L1", date(2026, 12, 1), Decimal("5000.00"), "CREDIT", "INV1", "A"),
            # Cheques issued not presented (unmatched ledger DEBIT)
            LedgerEntry("L2", date(2026, 12, 2), Decimal("1200.00"), "DEBIT", "CHQ201", "V1"),
            # Cheques deposited not credited (unmatched ledger CREDIT)
            LedgerEntry("L3", date(2026, 12, 3), Decimal("800.00"), "CREDIT", "CHQ301", "C1"),
        ]
        banks = [
            BankEntry("B1", date(2026, 12, 1), Decimal("5000.00"), "CREDIT", "Payment INV1", "U1", "A"),
            # Bank credit not in books
            BankEntry("B2", date(2026, 12, 4), Decimal("300.00"), "CREDIT", "INTEREST", "U2"),
            # Bank debit not in books
            BankEntry("B3", date(2026, 12, 5), Decimal("150.00"), "DEBIT", "SMS CHG", "U3"),
        ]

        result = reconcile(ledgers, banks)
        brs = generate_brs(
            result,
            ledgers,
            banks,
            ledger_opening_balance=Decimal("10000.00"),
            bank_opening_balance=Decimal("10000.00"),
            config=self.config,
        )

        # Books = 10000 + 5000 - 1200 + 800 = 14600
        # Computed Bank = 14600 + 1200 - 800 + 300 - 150 = 15150
        # Actual Bank = 10000 + 5000 + 300 - 150 = 15150
        self.assertEqual(brs.balance_per_books, Decimal("14600.00"))
        self.assertEqual(brs.cheques_issued_not_presented, Decimal("1200.00"))
        self.assertEqual(brs.cheques_deposited_not_credited, Decimal("800.00"))
        self.assertEqual(brs.bank_credits_not_in_books, Decimal("300.00"))
        self.assertEqual(brs.bank_debits_not_in_books, Decimal("150.00"))
        self.assertEqual(brs.computed_balance_per_bank, Decimal("15150.00"))
        self.assertEqual(brs.actual_balance_per_bank, Decimal("15150.00"))
        self.assertEqual(brs.difference, Decimal("0.00"))
        self.assertEqual(brs.status, BRS_STATUS_BALANCED)
        self.assertTrue(brs.is_balanced)

    def test_brs_unbalanced_flagged(self) -> None:
        ledgers = [
            LedgerEntry("L1", date(2026, 12, 5), Decimal("3000.00"), "CREDIT", "INV555", "Beta"),
        ]
        banks = [
            BankEntry("B1", date(2026, 12, 6), Decimal("2996.00"), "CREDIT", "RTGS Beta", "U8", "Beta"),
        ]
        result = reconcile(ledgers, banks)
        brs = generate_brs(
            result,
            ledgers,
            banks,
            ledger_opening_balance=Decimal("1000.00"),
            bank_opening_balance=Decimal("1000.00"),
            config=self.config,
        )

        self.assertEqual(brs.difference, Decimal("-4.00"))
        self.assertEqual(brs.status, BRS_STATUS_UNBALANCED)
        self.assertFalse(brs.is_balanced)
        self.assertIn("UNBALANCED", format_brs_text(brs))

    def test_exception_report_exports_and_end_to_end_cli(self) -> None:
        ledgers = [
            LedgerEntry("L1", date(2026, 9, 1), Decimal("1000.00"), "DEBIT", "CHQ99", "Supplier"),
            LedgerEntry("L2", date(2026, 12, 1), Decimal("500.00"), "CREDIT", "INV2", "Cust"),
        ]
        banks = [
            BankEntry("B1", date(2026, 12, 2), Decimal("498.00"), "CREDIT", "NEFT Cust", "U1", "Cust"),
            BankEntry("B2", date(2026, 12, 10), Decimal("5500.00"), "DEBIT", "CHG WIRE", "U2"),
            BankEntry("B3", date(2026, 11, 1), Decimal("2200.00"), "CREDIT", "UNMATCHED CR", "U3"),
            BankEntry("B4", date(2026, 12, 5), Decimal("100.00"), "DEBIT", "DUP", "UDUP"),
            BankEntry("B5", date(2026, 12, 5), Decimal("100.00"), "DEBIT", "DUP", "UDUP"),
        ]
        detect_duplicate_bank_entries(banks)
        result = MatchingEngine().run(ledgers, banks)
        audit = AuditTrail()
        report = generate_exception_report(
            result,
            config=self.config,
            ledger_entries=ledgers,
            bank_entries=banks,
            audit_trail=audit,
        )

        self.assertEqual(len(report.stale_cheques), 1)
        self.assertEqual([b.entry_id for b in report.high_value_bank_charges], ["B2"])
        self.assertEqual([s.bank_entry_id for s in report.suspense_items], ["B3"])
        self.assertEqual(len(report.duplicate_bank), 2)
        self.assertEqual(len(report.matching_differences), 1)
        self.assertIn("EXCEPTION REPORT", format_exception_report_text(report))

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            export_report_json(report, tmp / "exc.json")
            export_exceptions_csv(report, tmp / "exc.csv")
            export_gl_postings_csv(report.gl_postings, tmp / "gl.csv")
            audit.export_json(tmp / "audit.json")
            audit.export_csv(tmp / "audit.csv")

            payload = json.loads((tmp / "exc.json").read_text(encoding="utf-8"))
            self.assertEqual(len(payload["stale_cheques"]), 1)
            self.assertTrue((tmp / "exc.csv").exists())
            self.assertTrue((tmp / "gl.csv").exists())

            exit_code = cli_main(
                [
                    "--ledger",
                    "data/ledger.csv",
                    "--bank",
                    "data/bank_statement.csv",
                    "--as-of",
                    "2026-12-31",
                    "--output-dir",
                    str(tmp / "cli_out"),
                ]
            )
            self.assertEqual(exit_code, 0)
            self.assertTrue((tmp / "cli_out" / "brs_report.json").exists())
            self.assertTrue((tmp / "cli_out" / "exception_report.json").exists())


if __name__ == "__main__":
    unittest.main()
