
from src.data_loader import load_ledger, load_bank
from src.validator import validate_ledger_entries, validate_bank_entries

ledger = load_ledger("data/ledger.csv")
bank = load_bank("data/bank_statement.csv")

ledger_errors = validate_ledger_entries(ledger)
bank_errors = validate_bank_entries(bank)

print("LEDGER VALIDATION")

if ledger_errors:
    for error in ledger_errors:
        print(error)
else:
    print("All ledger transactions are valid!")

print("\nBANK VALIDATION")

if bank_errors:
    for error in bank_errors:
        print(error)
else:
    print("All bank transactions are valid!")
