"""Time-window conversion for Moonphase's half-open intervals."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = timezone.utc


def _canonical_utc(value: datetime, label: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} must be a timezone-aware datetime")
    normalized = value.astimezone(UTC)
    if value.utcoffset() != timedelta(0):
        raise ValueError(f"{label} must be supplied in UTC")
    return normalized


def _local_midnight_utc(day: date, zone: ZoneInfo) -> datetime:
    local = datetime.combine(day, time.min)
    candidates: list[datetime] = []
    for fold in (0, 1):
        aware = local.replace(tzinfo=zone, fold=fold)
        round_trip = aware.astimezone(UTC).astimezone(zone)
        if round_trip.replace(tzinfo=None) == local:
            candidates.append(aware.astimezone(UTC))
    distinct = set(candidates)
    if not distinct:
        raise ValueError(f"local midnight does not exist in {zone.key} on {day.isoformat()}")
    if len(distinct) > 1:
        raise ValueError(f"local midnight is ambiguous in {zone.key} on {day.isoformat()}")
    return next(iter(distinct))


def utc_bounds_for_local_dates(
    start_date: date, end_date: date, timezone_name: str
) -> tuple[datetime, datetime]:
    """Convert inclusive local calendar dates to UTC half-open bounds.

    Ambiguous or nonexistent local midnight boundaries are rejected instead of
    silently choosing a fold or inventing an offset.
    """
    if not isinstance(start_date, date) or isinstance(start_date, datetime):
        raise TypeError("start_date must be a date")
    if not isinstance(end_date, date) or isinstance(end_date, datetime):
        raise TypeError("end_date must be a date")
    if start_date > end_date:
        raise ValueError("start_date must not be after end_date")
    if not isinstance(timezone_name, str) or not timezone_name:
        raise ValueError("timezone_name must be a non-empty IANA zone name")
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as error:
        raise ValueError(f"unknown IANA timezone: {timezone_name}") from error
    try:
        exclusive_end_date = end_date + timedelta(days=1)
    except OverflowError as error:
        raise ValueError("end_date cannot be advanced to an exclusive boundary") from error
    start = _local_midnight_utc(start_date, zone)
    end = _local_midnight_utc(exclusive_end_date, zone)
    if start >= end:
        raise ValueError("local date selection must produce a non-empty UTC interval")
    return start, end
