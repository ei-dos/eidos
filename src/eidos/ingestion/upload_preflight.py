"""Content-blind security preflight for untrusted ZIP upload envelopes."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import math
import stat
from pathlib import PurePosixPath, PureWindowsPath
import unicodedata
from zipfile import BadZipFile, ZipFile


PREFLIGHT_ERROR_CODES = frozenset({
    "ABSOLUTE_ARCHIVE_MEMBER_PATH",
    "ARCHIVE_MEMBER_COUNT_LIMIT_EXCEEDED",
    "ARCHIVE_MEMBER_PATH_TRAVERSAL",
    "ARCHIVE_MEMBER_SIZE_LIMIT_EXCEEDED",
    "ARCHIVE_SIZE_LIMIT_EXCEEDED",
    "ARCHIVE_TOTAL_SIZE_LIMIT_EXCEEDED",
    "DUPLICATE_ARCHIVE_MEMBER_NAME",
    "ENCRYPTED_ARCHIVE_MEMBER",
    "INVALID_ARCHIVE_MEMBER_PATH",
    "INVALID_ARCHIVE_MEMBER_SIZE",
    "INVALID_PREFLIGHT_LIMITS",
    "INVALID_UPLOAD_BYTES",
    "INVALID_ZIP_ARCHIVE",
    "SUSPICIOUS_COMPRESSION_RATIO",
    "SYMLINK_ARCHIVE_MEMBER",
    "UNSUPPORTED_ARCHIVE_MEMBER_TYPE",
})


class UploadPreflightRejected(Exception):
    """Content-free typed rejection carrying only stable preflight codes."""

    def __init__(self, error_codes: tuple[str, ...]) -> None:
        if (
            not isinstance(error_codes, tuple)
            or not error_codes
            or any(not isinstance(code, str) or code not in PREFLIGHT_ERROR_CODES for code in error_codes)
        ):
            raise ValueError("INVALID_PREFLIGHT_REJECTION")
        self.error_codes = tuple(sorted(set(error_codes)))
        super().__init__("UPLOAD_PREFLIGHT_REJECTED")


@dataclass(frozen=True)
class UploadPreflightLimits:
    """Caller-selected bounds for inspecting ZIP metadata."""

    max_archive_bytes: int
    max_member_count: int
    max_member_uncompressed_bytes: int
    max_total_uncompressed_bytes: int
    max_compression_ratio: float

    def __post_init__(self) -> None:
        integer_limits = (
            self.max_archive_bytes,
            self.max_member_count,
            self.max_member_uncompressed_bytes,
            self.max_total_uncompressed_bytes,
        )
        if any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in integer_limits):
            raise ValueError("INVALID_PREFLIGHT_LIMITS")
        if (
            isinstance(self.max_compression_ratio, bool)
            or not isinstance(self.max_compression_ratio, (int, float))
            or not math.isfinite(self.max_compression_ratio)
            or self.max_compression_ratio <= 0
        ):
            raise ValueError("INVALID_PREFLIGHT_LIMITS")


@dataclass(frozen=True)
class UploadPreflightReport:
    """Safe summary containing only codes, counts, and aggregate byte sizes."""

    accepted: bool
    error_codes: tuple[str, ...]
    archive_bytes: int
    member_count: int
    total_compressed_bytes: int
    total_uncompressed_bytes: int


def _member_path_error(name: str) -> str | None:
    if not name or "\x00" in name:
        return "INVALID_ARCHIVE_MEMBER_PATH"

    normalized = name.replace("\\", "/")
    windows_path = PureWindowsPath(name)
    if (
        normalized.startswith("/")
        or PurePosixPath(normalized).is_absolute()
        or windows_path.is_absolute()
        or bool(windows_path.drive)
    ):
        return "ABSOLUTE_ARCHIVE_MEMBER_PATH"

    components = normalized.rstrip("/").split("/")
    if any(component == ".." for component in components):
        return "ARCHIVE_MEMBER_PATH_TRAVERSAL"
    if any(component in {"", "."} for component in components):
        return "INVALID_ARCHIVE_MEMBER_PATH"
    return None


def _canonical_member_name(name: str) -> str:
    normalized = name.replace("\\", "/").rstrip("/")
    return unicodedata.normalize("NFC", normalized).casefold()


def _report(
    source_bytes: bytes | bytearray | memoryview,
    member_count: int,
    compressed_bytes: int,
    uncompressed_bytes: int,
    error_codes: set[str],
) -> UploadPreflightReport:
    codes = tuple(sorted(error_codes))
    return UploadPreflightReport(
        accepted=not codes,
        error_codes=codes,
        archive_bytes=len(source_bytes),
        member_count=member_count,
        total_compressed_bytes=compressed_bytes,
        total_uncompressed_bytes=uncompressed_bytes,
    )


def preflight_zip_upload(
    source_bytes: bytes,
    limits: UploadPreflightLimits,
) -> UploadPreflightReport:
    """Check ZIP metadata without extracting or reading any member content."""
    if not isinstance(source_bytes, bytes):
        return UploadPreflightReport(False, ("INVALID_UPLOAD_BYTES",), 0, 0, 0, 0)
    if not isinstance(limits, UploadPreflightLimits):
        return _report(source_bytes, 0, 0, 0, {"INVALID_PREFLIGHT_LIMITS"})
    if len(source_bytes) > limits.max_archive_bytes:
        return _report(source_bytes, 0, 0, 0, {"ARCHIVE_SIZE_LIMIT_EXCEEDED"})

    try:
        with ZipFile(BytesIO(source_bytes)) as archive:
            members = archive.infolist()
    except (BadZipFile, EOFError, OSError, ValueError, RuntimeError):
        return _report(source_bytes, 0, 0, 0, {"INVALID_ZIP_ARCHIVE"})

    member_count = len(members)
    if member_count > limits.max_member_count:
        return _report(source_bytes, member_count, 0, 0, {"ARCHIVE_MEMBER_COUNT_LIMIT_EXCEEDED"})

    errors: set[str] = set()
    seen_names: set[str] = set()
    total_compressed_bytes = 0
    total_uncompressed_bytes = 0

    for member in members:
        original_name = getattr(member, "orig_filename", member.filename)
        if not isinstance(original_name, str) or original_name != member.filename:
            errors.add("INVALID_ARCHIVE_MEMBER_PATH")
            continue

        path_error = _member_path_error(original_name)
        if path_error is not None:
            errors.add(path_error)
        else:
            canonical_name = _canonical_member_name(original_name)
            if canonical_name in seen_names:
                errors.add("DUPLICATE_ARCHIVE_MEMBER_NAME")
            seen_names.add(canonical_name)

        if member.flag_bits & 0x1:
            errors.add("ENCRYPTED_ARCHIVE_MEMBER")

        mode = member.external_attr >> 16
        member_type = stat.S_IFMT(mode)
        if member_type == stat.S_IFLNK:
            errors.add("SYMLINK_ARCHIVE_MEMBER")
        elif member_type not in (0, stat.S_IFREG, stat.S_IFDIR):
            errors.add("UNSUPPORTED_ARCHIVE_MEMBER_TYPE")

        compressed_size = member.compress_size
        uncompressed_size = member.file_size
        if compressed_size < 0 or uncompressed_size < 0:
            errors.add("INVALID_ARCHIVE_MEMBER_SIZE")
            continue

        total_compressed_bytes += compressed_size
        total_uncompressed_bytes += uncompressed_size
        if uncompressed_size > limits.max_member_uncompressed_bytes:
            errors.add("ARCHIVE_MEMBER_SIZE_LIMIT_EXCEEDED")
        if total_uncompressed_bytes > limits.max_total_uncompressed_bytes:
            errors.add("ARCHIVE_TOTAL_SIZE_LIMIT_EXCEEDED")
        if uncompressed_size:
            ratio = uncompressed_size / max(compressed_size, 1)
            if ratio > limits.max_compression_ratio:
                errors.add("SUSPICIOUS_COMPRESSION_RATIO")

    return _report(
        source_bytes,
        member_count,
        total_compressed_bytes,
        total_uncompressed_bytes,
        errors,
    )
