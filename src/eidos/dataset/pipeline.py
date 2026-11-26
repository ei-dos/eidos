"""Compose release validation with checksum-gated source normalization."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from eidos.dataset.releases import DatasetRelease, load_dataset_release
from eidos.dataset.rights import SYNTHETIC_PURPOSE
from eidos.dataset.sources import SourceRecord, SourceValidationError, parse_synthetic_source_record


@dataclass(frozen=True, slots=True)
class LoadedDatasetSource:
    """Validated release identity and its checksum-matched source record."""

    release: DatasetRelease
    source_record: SourceRecord


def load_released_source_record(
    manifest_path: Path,
    repository_root: Path,
    *,
    requested_purpose: str = SYNTHETIC_PURPOSE,
) -> LoadedDatasetSource:
    """Load release metadata, then decode only bytes matching its source hash."""
    release = load_dataset_release(
        manifest_path,
        repository_root,
        requested_purpose=requested_purpose,
    )
    try:
        source_bytes = release.source_path.read_bytes()
    except OSError:
        raise SourceValidationError("SOURCE_READ_FAILED") from None
    source_record = parse_synthetic_source_record(
        source_bytes,
        expected_sha256=release.source_sha256,
    )
    return LoadedDatasetSource(release=release, source_record=source_record)
