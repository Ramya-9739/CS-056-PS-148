
def detect_duplicate_bank_entries(entries):
    seen = {}
    duplicate_ids = []

    for entry in entries:
        key = (
            entry.amount,
            entry.value_date,
            entry.utr_cheque.strip().upper()
        )

        if key in seen:
            entry.is_duplicate = True
            seen[key].is_duplicate = True

            if seen[key].entry_id not in duplicate_ids:
                duplicate_ids.append(seen[key].entry_id)

            duplicate_ids.append(entry.entry_id)

        else:
            seen[key] = entry

    return duplicate_ids
