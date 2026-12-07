
from datetime import date
from decimal import Decimal

from src.models import LedgerEntry, BankEntry


# Test 1: Create a ledger transaction
ledger = LedgerEntry(
    entry_id="L001",
    date=date(2026, 12, 1),
    amount=Decimal("5000.00"),
    direction="CREDIT",
    reference="INV001",
    counterparty="ABC Company"
)

# Test 2: Create a bank transaction
bank = BankEntry(
    entry_id="B001",
    value_date=date(2026, 12, 1),
    amount=Decimal("5000.00"),
    direction="CREDIT",
    narration="Payment from ABC Company",
    utr_cheque="UTR12345"
)

# Check the objects
assert ledger.amount == Decimal("5000.00")
assert bank.amount == Decimal("5000.00")
assert ledger.reference == "INV001"
assert bank.is_duplicate == False

print("Ledger Entry:", ledger)
print("Bank Entry:", bank)
print("\nAll model tests passed!")
