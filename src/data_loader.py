import csv
from datetime import date
from decimal import Decimal, InvalidOperation

from src.models import LedgerEntry, BankEntry


def load_ledger(file_path):
    entries = []

    with open(file_path, "r", newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
       

        for row_number, row in enumerate(reader, start=2):
            try:
                entry = LedgerEntry(
                    entry_id=row["entry_id"].strip(),
                    date=date.fromisoformat(row["date"].strip()),
                    amount=Decimal(row["amount"].strip()),
                    direction=row["direction"].strip().upper(),
                    reference=row["reference"].strip(),
                    counterparty=row["counterparty"].strip()
                )

                entries.append(entry)

            except (KeyError, ValueError, InvalidOperation) as error:
                raise ValueError(
                    f"Invalid ledger data at row {row_number}: {error}"
                ) from error

    return entries


def load_bank(file_path):
    entries = []

    with open(file_path, "r", newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)

        for row_number, row in enumerate(reader, start=2):
            try:
                entry = BankEntry(
                    entry_id=row["entry_id"].strip(),
                    value_date=date.fromisoformat(row["value_date"].strip()),
                    amount=Decimal(row["amount"].strip()),
                    direction=row["direction"].strip().upper(),
                    narration=row["narration"].strip(),
                    utr_cheque=row["utr_cheque"].strip(),
                    counterparty=row["counterparty"].strip()
                )

                entries.append(entry)

            except (KeyError, ValueError, InvalidOperation) as error:
                raise ValueError(
                    f"Invalid bank data at row {row_number}: {error}"
                ) from error

    return entries
