
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Optional


@dataclass
class LedgerEntry:
    entry_id: str
    date: date
    amount: Decimal
    direction: str
    reference: str
    counterparty: str


@dataclass
class BankEntry:
    entry_id: str
    value_date: date
    amount: Decimal
    direction: str
    narration: str
    utr_cheque: str
    counterparty: Optional[str] = None
    is_duplicate: bool = False
