"""Privacy-limited operational metrics for synthetic batch tasks."""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Mapping
from typing import Any

_ALLOWED_STATUSES = frozenset({"success", "failure", "skipped"})
_ERROR_CLASS = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_LOGGER = logging.getLogger(__name__)


def sanitize_batch_metric(metric: Mapping[str, Any]) -> dict[str, Any]:
    """Return only approved scalar fields, rejecting malformed status/count/time."""
    status = metric.get("status")
    count = metric.get("count")
    duration = metric.get("duration_seconds")
    error_class = metric.get("error_class")

    if status not in _ALLOWED_STATUSES:
        raise ValueError("batch metric status is unsupported")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ValueError("batch metric count must be a non-negative integer")
    if (isinstance(duration, bool) or not isinstance(duration, (int, float))
            or not math.isfinite(duration) or duration < 0):
        raise ValueError("batch metric duration must be finite and non-negative")

    if status != "failure":
        error_class = None
    elif not isinstance(error_class, str) or not _ERROR_CLASS.fullmatch(error_class):
        error_class = "OtherError" if error_class is not None else "UnknownError"

    return {
        "status": status,
        "count": count,
        "duration_seconds": float(duration),
        "error_class": error_class,
    }


def emit_batch_metric(*, status: str, count: int, duration_seconds: float,
                      error: BaseException | None = None) -> dict[str, Any]:
    """Log a sanitized metric; exception messages and arbitrary values are omitted."""
    error_class = type(error).__name__ if error is not None else None
    metric = sanitize_batch_metric({
        "status": status,
        "count": count,
        "duration_seconds": duration_seconds,
        "error_class": error_class,
    })
    _LOGGER.info("eidos_batch_metric=%s", json.dumps(metric, sort_keys=True, separators=(",", ":")))
    return metric
