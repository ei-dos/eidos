"""Read source timestamp provenance without assigning provider semantics."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import re
from typing import Any, Literal

SourceTimeStatus = Literal["present", "missing", "unknown", "unparsed"]

_ISO_TIMESTAMP = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}"
    r"(?:\.(?P<fraction>\d+))?(?P<timezone>Z|z|[+-]\d{2}:?\d{2})?$"
)


@dataclass(frozen=True)
class SourceTimeProvenance:
    """A lossless view of one caller-selected source timestamp field.

    This helper records only the supplied path and raw value. It does not assert
    that a field belongs to a particular provider or represents message time.
    """

    source_field_path: tuple[str, ...]
    status: SourceTimeStatus
    source_value: Any
    timezone_present: bool | None
    fractional_precision: int | None


def inspect_source_time(
    source_record: Mapping[str, Any], source_field_path: Sequence[str]
) -> SourceTimeProvenance:
    """Inspect a timestamp at an explicit mapping path without normalization.

    An absent path is ``missing``; an explicit JSON null is ``unknown``. A
    recognizable ISO-like timestamp is ``present`` and its exact string is
    preserved. Other supplied values remain available as ``unparsed``. No
    conversation, event, observation, or recording time is used as a fallback.
    """
    if not isinstance(source_record, Mapping):
        raise ValueError("INVALID_SOURCE_RECORD")
    if (
        not isinstance(source_field_path, Sequence)
        or isinstance(source_field_path, (str, bytes))
        or not source_field_path
        or any(not isinstance(part, str) or not part for part in source_field_path)
    ):
        raise ValueError("INVALID_SOURCE_FIELD_PATH")

    path = tuple(source_field_path)
    current: Any = source_record
    for part in path:
        if not isinstance(current, Mapping) or part not in current:
            return SourceTimeProvenance(path, "missing", None, None, None)
        current = current[part]

    if current is None:
        return SourceTimeProvenance(path, "unknown", None, None, None)
    if not isinstance(current, str):
        return SourceTimeProvenance(path, "unparsed", current, None, None)

    match = _ISO_TIMESTAMP.fullmatch(current)
    if match is None:
        return SourceTimeProvenance(path, "unparsed", current, None, None)

    fraction = match.group("fraction")
    return SourceTimeProvenance(
        path,
        "present",
        current,
        match.group("timezone") is not None,
        len(fraction) if fraction is not None else 0,
    )
