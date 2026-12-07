import unittest
from datetime import date
from decimal import Decimal

from src.data_loader import load_bank, load_ledger
from src.duplicate_detector import detect_duplicate_bank_entries
from src.matching import MatchingEngine, reconcile, verify_match_uniqueness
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
from src.validator import validate_bank_entries, validate_ledger_entries


class TestMatchingEngine(unittest.TestCase):
    def test_pass_1_exact_match_via_narration_and_utr(self) -> None:
        ledgers = [
            LedgerEntry("L1", date(2026, 12, 1), Decimal("5000.00"), "CREDIT", "INV001", "ABC Company"),
            LedgerEntry("L2", date(2026, 12, 2), Decimal("2500.00"), "DEBIT", "UTR-900", "XYZ Traders"),
        ]
        banks = [
            BankEntry("B1", date(2026, 12, 1), Decimal("5000.00"), "CREDIT", "Payment INV001", "UTR001", "ABC Company"),
            BankEntry("B2", date(2026, 12, 2), Decimal("2500.00"), "DEBIT", "Transfer", "UTR900", "XYZ Traders"),
        ]

        result = reconcile(ledgers, banks)
        self.assertEqual(len(result.matches), 2)
        self.assertTrue(all(m.match_type == MATCH_TYPE_EXACT for m in result.matches))
        self.assertEqual(result.unmatched_ledger, [])
        self.assertEqual(result.unmatched_bank, [])

    def test_pass_2_fuzzy_reference_match(self) -> None:
        ledgers = [
            LedgerEntry("L1", date(2026, 12, 1), Decimal("1200.00"), "CREDIT", "INV202601", "Alpha Corp"),
        ]
        banks = [
            # Reference has minor OCR/typo difference (INV20260I vs INV202601) and +1 day clearing delay
            BankEntry("B1", date(2026, 12, 2), Decimal("1200.00"), "CREDIT", "NEFT INV20260I", "UTR77", "Alpha Corp"),
        ]

        result = reconcile(ledgers, banks)
        self.assertEqual(len(result.matches), 1)
        match = result.matches[0]
        self.assertEqual(match.match_type, MATCH_TYPE_FUZZY_REF)
        self.assertEqual(match.pass_number, 2)
        self.assertGreaterEqual(match.confidence, 0.80)

    def test_pass_3_tolerance_match(self) -> None:
        ledgers = [
            LedgerEntry("L1", date(2026, 12, 5), Decimal("3000.00"), "CREDIT", "INV555", "Beta Ltd"),
        ]
        banks = [
            # Rs 4.00 bank charge deducted, cleared 2 days later, different ref
            BankEntry("B1", date(2026, 12, 7), Decimal("2996.00"), "CREDIT", "RTGS Beta Ltd", "UTR888", "Beta Ltd"),
        ]

        result = reconcile(ledgers, banks)
        self.assertEqual(len(result.matches), 1)
        match = result.matches[0]
        self.assertEqual(match.match_type, MATCH_TYPE_TOLERANCE)
        self.assertEqual(match.pass_number, 3)
        self.assertEqual(match.amount_difference, Decimal("-4.00"))

    def test_pass_4_one_to_many_match(self) -> None:
        ledgers = [
            LedgerEntry("L1", date(2026, 12, 10), Decimal("10000.00"), "CREDIT", "INV900", "Gamma Inc"),
        ]
        banks = [
            BankEntry("B1", date(2026, 12, 10), Decimal("6000.00"), "CREDIT", "Part 1 INV900", "UTR101", "Gamma Inc"),
            BankEntry("B2", date(2026, 12, 11), Decimal("4000.00"), "CREDIT", "Part 2 INV900", "UTR102", "Gamma Inc"),
        ]

        result = reconcile(ledgers, banks)
        self.assertEqual(len(result.matches), 1)
        match = result.matches[0]
        self.assertEqual(match.match_type, MATCH_TYPE_ONE_TO_MANY)
        self.assertEqual(match.pass_number, 4)
        self.assertEqual(match.ledger_ids, ["L1"])
        self.assertEqual(set(match.bank_ids), {"B1", "B2"})
        self.assertEqual(match.bank_total, Decimal("10000.00"))

    def test_pass_5_many_to_one_match(self) -> None:
        ledgers = [
            LedgerEntry("L1", date(2026, 12, 10), Decimal("4500.00"), "DEBIT", "BILL10", "Delta Co"),
            LedgerEntry("L2", date(2026, 12, 11), Decimal("3500.00"), "DEBIT", "BILL11", "Delta Co"),
        ]
        banks = [
            BankEntry("B1", date(2026, 12, 12), Decimal("8000.00"), "DEBIT", "Batch Payout Delta Co", "UTR201", "Delta Co"),
        ]

        result = reconcile(ledgers, banks)
        self.assertEqual(len(result.matches), 1)
        match = result.matches[0]
        self.assertEqual(match.match_type, MATCH_TYPE_MANY_TO_ONE)
        self.assertEqual(match.pass_number, 5)
        self.assertEqual(set(match.ledger_ids), {"L1", "L2"})
        self.assertEqual(match.bank_ids, ["B1"])
        self.assertEqual(match.ledger_total, Decimal("8000.00"))

    def test_priority_and_uniqueness_and_duplicate_exclusion(self) -> None:
        ledgers = [
            LedgerEntry("L1", date(2026, 12, 1), Decimal("5000.00"), "CREDIT", "INV001", "ABC Company"),
            LedgerEntry("L2", date(2026, 12, 1), Decimal("5000.00"), "CREDIT", "INV999", "Other Co"),
        ]
        banks = [
            BankEntry("B1", date(2026, 12, 1), Decimal("5000.00"), "CREDIT", "Payment INV001", "UTR001", "ABC Company"),
            BankEntry("B1_DUP", date(2026, 12, 1), Decimal("5000.00"), "CREDIT", "Payment INV001", "UTR001", "ABC Company", is_duplicate=True),
        ]

        result = reconcile(ledgers, banks)
        # B1 must match L1 in Pass 1 (not L2 in Pass 3), and B1_DUP must never be matched
        self.assertEqual(len(result.matches), 1)
        self.assertEqual(result.matches[0].match_type, MATCH_TYPE_EXACT)
        self.assertEqual(result.matches[0].ledger_ids, ["L1"])
        self.assertEqual(result.matches[0].bank_ids, ["B1"])
        self.assertEqual([e.entry_id for e in result.unmatched_ledger], ["L2"])
        self.assertEqual([e.entry_id for e in result.duplicate_bank], ["B1_DUP"])

    def test_direction_mismatch_never_matches(self) -> None:
        ledgers = [
            LedgerEntry("L1", date(2026, 12, 1), Decimal("1000.00"), "CREDIT", "INV001", "ABC"),
        ]
        banks = [
            BankEntry("B1", date(2026, 12, 1), Decimal("1000.00"), "DEBIT", "Payment INV001", "UTR001", "ABC"),
        ]

        result = reconcile(ledgers, banks, config=MatchingConfig(amount_tolerance=Decimal("10.00")))
        self.assertEqual(result.matches, [])
        self.assertEqual(len(result.unmatched_ledger), 1)
        self.assertEqual(len(result.unmatched_bank), 1)

    def test_verify_match_uniqueness_rejects_overlap(self) -> None:
        overlapping = [
            MatchResult("M0001", MATCH_TYPE_EXACT, 1, ["L1"], ["B1"], Decimal("100"), Decimal("100"), Decimal("0"), 1.0),
            MatchResult("M0002", MATCH_TYPE_TOLERANCE, 3, ["L1"], ["B2"], Decimal("100"), Decimal("100"), Decimal("0"), 0.9),
        ]
        with self.assertRaises(ValueError):
            verify_match_uniqueness(overlapping)

    def test_end_to_end_sample_csv_pipeline(self) -> None:
        ledger = load_ledger("data/ledger.csv")
        bank = load_bank("data/bank_statement.csv")

        self.assertEqual(validate_ledger_entries(ledger), [])
        self.assertEqual(validate_bank_entries(bank), [])
        self.assertEqual(detect_duplicate_bank_entries(bank), [])

        result = MatchingEngine().run(ledger, bank)
        self.assertEqual(result.summary["total_matches"], 4)
        self.assertEqual(result.summary["matches_by_type"][MATCH_TYPE_EXACT], 4)
        self.assertEqual(result.unmatched_ledger, [])
        self.assertEqual(result.unmatched_bank, [])


if __name__ == "__main__":
    unittest.main()
