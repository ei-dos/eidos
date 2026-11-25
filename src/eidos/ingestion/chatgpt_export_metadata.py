"""Bounded metadata-only inspection for caller-described ZIP/JSON exports.

This module makes no assumptions about any provider's archive schema. Callers
must supply both allowed member names and exact JSON paths to inspect. Values
outside those paths are skipped without decoding their JSON strings.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
import json
import re
from typing import Any
from zipfile import BadZipFile, ZipFile


class MetadataAuditError(ValueError):
    """Content-free, stable failure code for metadata audit errors."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class MetadataField:
    path: tuple[str, ...]
    kind: str = "timestamp"


@dataclass(frozen=True)
class MetadataAuditManifest:
    allowed_members: tuple[str, ...]
    fields: tuple[MetadataField, ...]
    opaque_paths: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class MetadataAuditLimits:
    max_archive_bytes: int = 16_000_000
    max_members: int = 32
    max_member_bytes: int = 8_000_000
    max_total_uncompressed_bytes: int = 32_000_000


_ISO_CANDIDATE = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})?\Z"
)
_READ_CHUNK_SIZE = 4096
_MAX_RETAINED_STRING_BYTES = 4096


class _Scanner:
    """Incremental scanner retaining keys and allowlisted values only."""

    def __init__(self, stream: Any, manifest: MetadataAuditManifest, max_bytes: int) -> None:
        self.stream = stream
        self.max_bytes = max_bytes
        self.bytes_read = 0
        self.buffer = b""
        self.buffer_index = 0
        self.eof = False
        self.fields = {field.path: field for field in manifest.fields}
        self.opaque = set(manifest.opaque_paths)
        self.counts = {field.path: {
            "occurrences": 0, "json_string": 0, "json_other": 0,
            "format_valid": 0, "format_invalid": 0,
            "timezone_present": 0, "timezone_absent": 0,
            "fractional_precision_max": 0,
        } for field in manifest.fields}
        self.structure = {"object_count": 0, "array_count": 0}
        self.root_type = "unknown"

    def _peek(self) -> int | None:
        if self.buffer_index >= len(self.buffer) and not self.eof:
            remaining = self.max_bytes - self.bytes_read
            chunk = self.stream.read(min(_READ_CHUNK_SIZE, remaining + 1))
            if chunk:
                self.bytes_read += len(chunk)
                if self.bytes_read > self.max_bytes:
                    raise MetadataAuditError("ARCHIVE_EXPANSION_LIMIT")
                self.buffer = chunk
                self.buffer_index = 0
            else:
                self.eof = True
        return self.buffer[self.buffer_index] if self.buffer_index < len(self.buffer) else None

    def _take(self) -> int | None:
        byte = self._peek()
        if byte is not None:
            self.buffer_index += 1
        return byte

    def _expect(self, expected: int) -> None:
        if self._take() != expected:
            raise MetadataAuditError("INVALID_JSON")

    def _ws(self) -> None:
        while self._peek() in (9, 10, 13, 32):
            self._take()

    def _string(self, retain: bool) -> str | None:
        self._expect(34)
        raw = bytearray() if retain else None

        def append_retained(value: bytes | int) -> None:
            if raw is None:
                return
            raw.extend(value if isinstance(value, bytes) else (value,))
            if len(raw) > _MAX_RETAINED_STRING_BYTES:
                raise MetadataAuditError("JSON_TOKEN_LIMIT")

        escaped = False
        while True:
            byte = self._take()
            if byte is None or byte < 0x20:
                raise MetadataAuditError("INVALID_JSON")
            if escaped:
                if byte == 117:
                    digits = bytes(self._take() or 0 for _ in range(4))
                    if any(char not in b"0123456789abcdefABCDEF" for char in digits):
                        raise MetadataAuditError("INVALID_JSON")
                    append_retained(b"\\u" + digits)
                elif byte in b'"\\/bfnrt':
                    append_retained(bytes((92, byte)))
                else:
                    raise MetadataAuditError("INVALID_JSON")
                escaped = False
            elif byte == 92:
                escaped = True
            elif byte == 34:
                if raw is None:
                    return None
                try:
                    return json.loads(b'"' + raw + b'"')
                except (ValueError, json.JSONDecodeError):
                    raise MetadataAuditError("INVALID_JSON") from None
            elif raw is not None:
                append_retained(byte)

    def _record(self, path: tuple[str, ...], is_string: bool, value: str | None) -> None:
        if path not in self.fields:
            return
        stats = self.counts[path]
        stats["occurrences"] += 1
        if not is_string:
            stats["json_other"] += 1
            return
        stats["json_string"] += 1
        match = _ISO_CANDIDATE.fullmatch(value or "")
        valid = False
        if match:
            try:
                datetime.fromisoformat((value or "").replace("Z", "+00:00"))
                valid = True
            except ValueError:
                pass
        stats["format_valid" if valid else "format_invalid"] += 1
        if valid:
            stats["timezone_present" if match.group(2) else "timezone_absent"] += 1
            stats["fractional_precision_max"] = max(
                stats["fractional_precision_max"], len(match.group(1) or "")
            )

    def _scalar(self, path: tuple[str, ...]) -> None:
        token = bytearray()
        while self._peek() is not None and self._peek() not in b",]} \t\r\n":
            token.append(self._take())
            if len(token) > 128:
                raise MetadataAuditError("INVALID_JSON")
        try:
            value = token.decode("ascii")
        except UnicodeDecodeError:
            raise MetadataAuditError("INVALID_JSON") from None
        if value not in {"true", "false", "null"} and not re.fullmatch(
            r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?", value
        ):
            raise MetadataAuditError("INVALID_JSON")
        self._record(path, False, None)

    def _value(self, path: tuple[str, ...], depth: int = 0) -> None:
        if depth > 256:
            raise MetadataAuditError("JSON_DEPTH_LIMIT")
        self._ws()
        if path in self.opaque:
            self._skip(depth)
            return
        ch = self._peek()
        if ch is None:
            raise MetadataAuditError("INVALID_JSON")
        if ch == 123:
            self.structure["object_count"] += 1
            self._take(); self._ws()
            if self._peek() == 125:
                self._take(); return
            keys: set[str] = set()
            while True:
                self._ws(); key = self._string(True); self._ws()
                if key in keys:
                    raise MetadataAuditError("DUPLICATE_JSON_KEY")
                keys.add(key); self._expect(58)
                self._value(path + (key,), depth + 1); self._ws()
                if self._peek() == 125:
                    self._take(); return
                self._expect(44)
        elif ch == 91:
            self.structure["array_count"] += 1
            self._take(); self._ws()
            if self._peek() == 93:
                self._take(); return
            while True:
                self._value(path + ("*",), depth + 1); self._ws()
                if self._peek() == 93:
                    self._take(); return
                self._expect(44)
        elif ch == 34:
            value = self._string(path in self.fields)
            self._record(path, True, value)
        else:
            self._scalar(path)

    def _skip(self, depth: int) -> None:
        """Validate opaque JSON incrementally without assembling value strings."""
        if depth > 256:
            raise MetadataAuditError("JSON_DEPTH_LIMIT")
        self._ws(); ch = self._peek()
        if ch is None:
            raise MetadataAuditError("INVALID_JSON")
        if ch == 34:
            self._string(False)
        elif ch == 123:
            self.structure["object_count"] += 1
            self._take(); self._ws()
            if self._peek() == 125:
                self._take(); return
            keys: set[str] = set()
            while True:
                self._ws(); key = self._string(True); self._ws()
                if key in keys:
                    raise MetadataAuditError("DUPLICATE_JSON_KEY")
                keys.add(key); self._expect(58); self._skip(depth + 1); self._ws()
                if self._peek() == 125:
                    self._take(); return
                self._expect(44)
        elif ch == 91:
            self.structure["array_count"] += 1
            self._take(); self._ws()
            if self._peek() == 93:
                self._take(); return
            while True:
                self._skip(depth + 1); self._ws()
                if self._peek() == 93:
                    self._take(); return
                self._expect(44)
        else:
            self._scalar(())

    def scan(self) -> dict[tuple[str, ...], dict[str, int]]:
        self._ws()
        first = self._peek()
        if first is not None:
            self.root_type = {123: "object", 91: "array", 34: "string"}.get(first, "scalar")
        self._value(())
        self._ws()
        if self._peek() is not None:
            raise MetadataAuditError("INVALID_JSON")
        return self.counts


def audit_chatgpt_export_metadata(
    archive_bytes: bytes,
    *,
    manifest: MetadataAuditManifest,
    limits: MetadataAuditLimits = MetadataAuditLimits(),
) -> dict[str, Any]:
    """Audit only explicitly listed archive members and JSON paths."""
    if not isinstance(archive_bytes, bytes) or len(archive_bytes) > limits.max_archive_bytes:
        raise MetadataAuditError("ARCHIVE_SIZE_LIMIT")
    if not isinstance(manifest, MetadataAuditManifest) or not manifest.allowed_members:
        raise MetadataAuditError("INVALID_AUDIT_MANIFEST")
    if any(field.kind != "timestamp" or not field.path for field in manifest.fields):
        raise MetadataAuditError("INVALID_AUDIT_MANIFEST")
    if any(not path for path in manifest.opaque_paths) or any(
        len(field.path) >= len(opaque) and field.path[:len(opaque)] == opaque
        for field in manifest.fields for opaque in manifest.opaque_paths
    ):
        raise MetadataAuditError("INVALID_AUDIT_MANIFEST")
    if len(set(manifest.allowed_members)) != len(manifest.allowed_members):
        raise MetadataAuditError("INVALID_AUDIT_MANIFEST")
    try:
        with ZipFile(BytesIO(archive_bytes)) as archive:
            infos = archive.infolist()
            if len(infos) > limits.max_members:
                raise MetadataAuditError("ARCHIVE_MEMBER_LIMIT")
            allowed = set(manifest.allowed_members)
            seen_allowed: set[str] = set()
            for info in infos:
                if info.filename in allowed:
                    if info.filename in seen_allowed:
                        raise MetadataAuditError("DUPLICATE_ARCHIVE_MEMBER")
                    seen_allowed.add(info.filename)
            total = 0
            results = []
            for info in infos:
                total += info.file_size
                if info.file_size > limits.max_member_bytes or total > limits.max_total_uncompressed_bytes:
                    raise MetadataAuditError("ARCHIVE_EXPANSION_LIMIT")
                if info.filename not in allowed:
                    continue
                if info.file_size > limits.max_member_bytes:
                    raise MetadataAuditError("ARCHIVE_EXPANSION_LIMIT")
                with archive.open(info) as member:
                    scanner = _Scanner(member, manifest, limits.max_member_bytes)
                    counts = scanner.scan()
                results.append({"member_name": info.filename, "root_type": scanner.root_type,
                    "structure_counts": scanner.structure, "fields": [
                    {"path": list(path), "json_type": "string_or_other", **stats}
                    for path, stats in sorted(counts.items())
                ]})
    except BadZipFile:
        raise MetadataAuditError("INVALID_ARCHIVE") from None
    return {"status": "implementation_ready_actual_export_verification_pending", "members": results}
