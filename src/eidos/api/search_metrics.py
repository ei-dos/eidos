"""Privacy-safe in-memory aggregates for the existing evidence search API."""

from __future__ import annotations

import logging
from threading import Lock
from time import perf_counter
from typing import Literal


SearchStatus = Literal["direct", "candidate", "abstain", "error"]
_ALLOWED_STATUSES = ("direct", "candidate", "abstain", "error")
_logger = logging.getLogger("eidos.api.search_metrics")


class SearchMetrics:
    """Retain only allowlisted status totals, elapsed time and call counts."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self._lock = Lock()
        self._totals = {
            status: {"duration_ms_total": 0.0, "call_count": 0}
            for status in _ALLOWED_STATUSES
        }

    @staticmethod
    def start() -> float:
        return perf_counter()

    def record(self, status: SearchStatus, started_at: float) -> dict[str, str]:
        if status not in _ALLOWED_STATUSES:
            status = "error"
        duration_ms = max(0.0, (perf_counter() - started_at) * 1000.0)
        with self._lock:
            total = self._totals[status]
            total["duration_ms_total"] += duration_ms
            total["call_count"] += 1
            duration_total = total["duration_ms_total"]
            call_count = total["call_count"]
        _logger.info(
            "search_metrics status=%s duration_ms_total=%.3f call_count=%d",
            status, duration_total, call_count,
        )
        return {
            "x-eidos-search-status": status,
            "x-eidos-search-duration-ms": f"{duration_ms:.3f}",
            "x-eidos-search-call-count": "1",
        }

    def snapshot(self) -> dict[str, dict[str, int | float]]:
        """Return aggregates without request-, tenant- or source-level details."""
        with self._lock:
            return {status: dict(total) for status, total in self._totals.items()}
