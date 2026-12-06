
from src.data_loader import load_ledger, load_bank

ledger = load_ledger("data/ledger.csv")
bank = load_bank("data/bank_statement.csv")

print("LEDGER TRANSACTIONS")
for entry in ledger:
    print(entry.entry_id, entry.amount, entry.reference)

print("\nBANK TRANSACTIONS")
for entry in bank:
    print(entry.entry_id, entry.amount, entry.utr_cheque)

print("\nCSV loading successful!")
