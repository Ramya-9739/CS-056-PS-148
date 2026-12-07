"""Audit trail logging and export utilities for Module 3."""

import csv
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

from src.reporting.models import AuditLogEntry


def _serialize_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: _serialize_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_serialize_value(v) for v in value]
    return value


class AuditTrail:
    """Append-only audit trail for reconciliation, GL posting, and lock actions."""

    def __init__(self) -> None:
        self._entries: List[AuditLogEntry] = []

    @property
    def entries(self) -> List[AuditLogEntry]:
        """Return a shallow copy of recorded audit log entries."""
        return list(self._entries)

    def record(
        self,
        action: str,
        reason: str,
        actor: str = "system",
        status: str = "SUCCESS",
        match_id: Optional[str] = None,
        ledger_ids: Optional[Sequence[str]] = None,
        bank_ids: Optional[Sequence[str]] = None,
        amount: Optional[Decimal] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> AuditLogEntry:
        """Append a timestamped audit log entry and return it."""
        entry = AuditLogEntry(
            timestamp=datetime.now(timezone.utc).isoformat(),
            action=action,
            actor=actor,
            status=status,
            reason=reason,
            match_id=match_id,
            ledger_ids=list(ledger_ids) if ledger_ids else [],
            bank_ids=list(bank_ids) if bank_ids else [],
            amount=amount,
            details=dict(details) if details else {},
        )
        self._entries.append(entry)
        return entry

    def filter_by_action(self, action: str) -> List[AuditLogEntry]:
        """Return all audit entries matching the given action name."""
        return [entry for entry in self._entries if entry.action == action]

    def to_dicts(self) -> List[Dict[str, Any]]:
        """Serialize audit entries into JSON-safe dictionaries."""
        rows: List[Dict[str, Any]] = []
        for entry in self._entries:
            rows.append(
                {
                    "timestamp": entry.timestamp,
                    "action": entry.action,
                    "actor": entry.actor,
                    "status": entry.status,
                    "reason": entry.reason,
                    "match_id": entry.match_id,
                    "ledger_ids": list(entry.ledger_ids),
                    "bank_ids": list(entry.bank_ids),
                    "amount": str(entry.amount) if entry.amount is not None else None,
                    "details": _serialize_value(entry.details),
                }
            )
        return rows

    def export_json(self, file_path: Union[str, Path]) -> None:
        """Write audit trail entries to a JSON file."""
        path = Path(file_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as handle:
            json.dump(self.to_dicts(), handle, indent=2)

    def export_csv(self, file_path: Union[str, Path]) -> None:
        """Write audit trail entries to a CSV file."""
        path = Path(file_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fieldnames = [
            "timestamp",
            "action",
            "actor",
            "status",
            "match_id",
            "ledger_ids",
            "bank_ids",
            "amount",
            "reason",
            "details",
        ]
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            for row in self.to_dicts():
                writer.writerow(
                    {
                        "timestamp": row["timestamp"],
                        "action": row["action"],
                        "actor": row["actor"],
                        "status": row["status"],
                        "match_id": row["match_id"] or "",
                        "ledger_ids": ";".join(row["ledger_ids"]),
                        "bank_ids": ";".join(row["bank_ids"]),
                        "amount": row["amount"] or "",
                        "reason": row["reason"],
                        "details": json.dumps(row["details"]),
                    }
                )
