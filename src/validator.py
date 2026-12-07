
def validate_ledger_entries(entries):
    errors = []
    seen_ids = set()

    for entry in entries:

        # Check transaction ID
        if not entry.entry_id:
            errors.append("Ledger transaction has an empty ID.")
        elif entry.entry_id in seen_ids:
            errors.append(f"Duplicate ledger ID: {entry.entry_id}")
        else:
            seen_ids.add(entry.entry_id)

        # Check amount
        if entry.amount <= 0:
            errors.append(
                f"Invalid amount in ledger entry {entry.entry_id}"
            )

        # Check direction
        if entry.direction not in ("CREDIT", "DEBIT"):
            errors.append(
                f"Invalid direction in ledger entry {entry.entry_id}"
            )

        # Check reference and counterparty
        if not entry.reference:
            errors.append(
                f"Missing reference in ledger entry {entry.entry_id}"
            )

        if not entry.counterparty:
            errors.append(
                f"Missing counterparty in ledger entry {entry.entry_id}"
            )

    return errors


def validate_bank_entries(entries):
    errors = []
    seen_ids = set()

    for entry in entries:

        # Check transaction ID
        if not entry.entry_id:
            errors.append("Bank transaction has an empty ID.")
        elif entry.entry_id in seen_ids:
            errors.append(f"Duplicate bank ID: {entry.entry_id}")
        else:
            seen_ids.add(entry.entry_id)

        # Check amount
        if entry.amount <= 0:
            errors.append(
                f"Invalid amount in bank entry {entry.entry_id}"
            )

        # Check direction
        if entry.direction not in ("CREDIT", "DEBIT"):
            errors.append(
                f"Invalid direction in bank entry {entry.entry_id}"
            )

        # Check narration and UTR/cheque
        if not entry.narration:
            errors.append(
                f"Missing narration in bank entry {entry.entry_id}"
            )

        if not entry.utr_cheque:
            errors.append(
                f"Missing UTR/cheque in bank entry {entry.entry_id}"
            )

    return errors
