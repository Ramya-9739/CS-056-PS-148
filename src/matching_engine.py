"""Public Module 2 entry point re-exporting the matching engine."""

from src.matching.engine import MatchingEngine, reconcile, verify_match_uniqueness

__all__ = ["MatchingEngine", "reconcile", "verify_match_uniqueness"]
