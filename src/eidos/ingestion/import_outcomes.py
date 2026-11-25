"""Content-free import outcome contract for upload coordinators."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


SAFE_ERROR_CATEGORIES = frozenset(
    {
        "principal_required",
        "consent_required",
        "invalid_upload",
        "archive_rejected",
        "unsupported_format",
        "invalid_json",
        "unsupported_shape",
        "adapter_rejected",
        "unsupported_content_part",
        "source_time_unknown",
        "source_time_mapping_failed",
        "persistence_failed",
        "idempotency_conflict",
    }
)


@dataclass(frozen=True)
class ImportOutcome:
    """Safe status summary; deliberately has no source IDs or payload fields."""

    status: str
    accepted_count: int
    rejected_count: int
    unsupported_count: int
    partial_success: bool
    error_categories: tuple[str, ...]
    warning_categories: tuple[str, ...]


def summarize_import_outcome(
    *,
    accepted_count: int,
    rejected_count: int,
    unsupported_count: int,
    error_categories: Iterable[str] = (),
    warning_categories: Iterable[str] = (),
) -> ImportOutcome:
    counts = (accepted_count, rejected_count, unsupported_count)
    if any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in counts):
        raise ValueError("INVALID_OUTCOME_COUNTS")
    categories = tuple(sorted(set(error_categories)))
    warnings = tuple(sorted(set(warning_categories)))
    if any(category not in SAFE_ERROR_CATEGORIES for category in categories + warnings):
        raise ValueError("INVALID_ERROR_CATEGORY")

    if accepted_count and (rejected_count or unsupported_count):
        status = "partial_success"
    elif accepted_count:
        status = "succeeded"
    elif unsupported_count:
        status = "unsupported"
    else:
        status = "rejected"
    return ImportOutcome(
        status=status,
        accepted_count=accepted_count,
        rejected_count=rejected_count,
        unsupported_count=unsupported_count,
        partial_success=status == "partial_success",
        error_categories=categories,
        warning_categories=warnings,
    )
