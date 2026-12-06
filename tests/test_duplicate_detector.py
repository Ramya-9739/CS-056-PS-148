
from src.data_loader import load_bank
from src.duplicate_detector import detect_duplicate_bank_entries

bank = load_bank("data/bank_statement.csv")

# Add a duplicate transaction for testing
bank.append(
    type(bank[0])(
        entry_id="B005",
        value_date=bank[0].value_date,
        amount=bank[0].amount,
        direction=bank[0].direction,
        narration=bank[0].narration,
        utr_cheque=bank[0].utr_cheque,
        counterparty=bank[0].counterparty
    )
)

duplicates = detect_duplicate_bank_entries(bank)

print("DUPLICATE TRANSACTION TEST")

if duplicates:
    print("Duplicate IDs:", duplicates)
else:
    print("No duplicates found.")

print("\nDuplicate status:")
for entry in bank:
    print(entry.entry_id, entry.is_duplicate)
