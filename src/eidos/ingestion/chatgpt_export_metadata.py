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


class _Scanner:
    """Small JSON scanner that decodes only object keys and selected strings."""

    def __init__(self, data: bytes, manifest: MetadataAuditManifest) -> None:
        self.data = data
        self.i = 0
        self.fields = {field.path: field for field in manifest.fields}
        self.opaque = set(manifest.opaque_paths)
        self.counts: dict[tuple[str, ...], dict[str, int]] = {
            field.path: {"occurrences": 0, "json_string": 0, "json_other": 0,
                         "format_valid": 0, "format_invalid": 0,
                         "timezone_present": 0, "timezone_absent": 0,
                         "fractional_precision_max": 0}
            for field in manifest.fields
        }
        self.structure = {"object_count": 0, "array_count": 0}
        self.root_type = "unknown"

    def _ws(self) -> None:
        while self.i < len(self.data) and self.data[self.i] in b" \t\r\n":
            self.i += 1

    def _string(self, decode: bool) -> str | None:
        start = self.i
        if self.i >= len(self.data) or self.data[self.i] != 34:
            raise MetadataAuditError("INVALID_JSON")
        self.i += 1
        escaped = False
        while self.i < len(self.data):
            byte = self.data[self.i]
            if byte < 0x20:
                raise MetadataAuditError("INVALID_JSON")
            if escaped:
                if byte == 117:
                    escape = self.data[self.i + 1:self.i + 5]
                    if len(escape) != 4 or any(c not in b"0123456789abcdefABCDEF" for c in escape):
                        raise MetadataAuditError("INVALID_JSON")
                    self.i += 4
                elif byte not in b'"\\/bfnrt':
                    raise MetadataAuditError("INVALID_JSON")
                escaped = False
            elif byte == 92:
                escaped = True
            elif byte == 34:
                self.i += 1
                if not decode:
                    return None
                try:
                    return json.loads(self.data[start:self.i])
                except (ValueError, json.JSONDecodeError):
                    raise MetadataAuditError("INVALID_JSON") from None
            self.i += 1
        raise MetadataAuditError("INVALID_JSON")

    def _record(self, path: tuple[str, ...], is_string: bool, value: str | None) -> None:
        field = self.fields.get(path)
        if field is None:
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

    def _value(self, path: tuple[str, ...], depth: int = 0) -> None:
        if depth > 256:
            raise MetadataAuditError("JSON_DEPTH_LIMIT")
        self._ws()
        if path in self.opaque:
            self._skip_value(depth)
            return
        if self.i >= len(self.data):
            raise MetadataAuditError("INVALID_JSON")
        ch = self.data[self.i]
        if ch == 123:
            self.structure["object_count"] += 1
            self.i += 1; self._ws()
            if self.i < len(self.data) and self.data[self.i] == 125:
                self.i += 1; return
            keys: set[str] = set()
            while True:
                self._ws(); key = self._string(True); self._ws()
                if key in keys:
                    raise MetadataAuditError("DUPLICATE_JSON_KEY")
                keys.add(key)
                if self.i >= len(self.data) or self.data[self.i] != 58:
                    raise MetadataAuditError("INVALID_JSON")
                self.i += 1
                self._value(path + (key,), depth + 1)
                self._ws()
                if self.i < len(self.data) and self.data[self.i] == 125:
                    self.i += 1; return
                if self.i >= len(self.data) or self.data[self.i] != 44:
                    raise MetadataAuditError("INVALID_JSON")
                self.i += 1
        elif ch == 91:
            self.structure["array_count"] += 1
            self.i += 1; index = 0; self._ws()
            if self.i < len(self.data) and self.data[self.i] == 93:
                self.i += 1; return
            while True:
                self._value(path + ("*",), depth + 1); index += 1; self._ws()
                if self.i < len(self.data) and self.data[self.i] == 93:
                    self.i += 1; return
                if self.i >= len(self.data) or self.data[self.i] != 44:
                    raise MetadataAuditError("INVALID_JSON")
                self.i += 1
        elif ch == 34:
            value = self._string(path in self.fields)
            self._record(path, True, value)
        else:
            start = self.i
            while self.i < len(self.data) and self.data[self.i] not in b",]} \t\r\n":
                self.i += 1
            token = self.data[start:self.i].decode("ascii", errors="ignore")
            if token not in {"true", "false", "null"} and not re.fullmatch(
                r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?", token
            ):
                raise MetadataAuditError("INVALID_JSON")
            self._record(path, False, None)

    def _skip_value(self, depth: int) -> None:
        """Validate JSON syntax while never decoding string values."""
        if depth > 256:
            raise MetadataAuditError("JSON_DEPTH_LIMIT")
        self._ws()
        if self.i >= len(self.data):
            raise MetadataAuditError("INVALID_JSON")
        if self.data[self.i] == 34:
            self._string(False); return
        if self.data[self.i] == 123:
            self.structure["object_count"] += 1
            self.i += 1; self._ws()
            if self.i < len(self.data) and self.data[self.i] == 125: self.i += 1; return
            keys: set[str] = set()
            while True:
                self._ws(); key = self._string(True); self._ws()
                if key in keys:
                    raise MetadataAuditError("DUPLICATE_JSON_KEY")
                keys.add(key)
                if self.i >= len(self.data) or self.data[self.i] != 58: raise MetadataAuditError("INVALID_JSON")
                self.i += 1; self._skip_value(depth + 1); self._ws()
                if self.i < len(self.data) and self.data[self.i] == 125: self.i += 1; return
                if self.i >= len(self.data) or self.data[self.i] != 44: raise MetadataAuditError("INVALID_JSON")
                self.i += 1
        elif self.data[self.i] == 91:
            self.structure["array_count"] += 1
            self.i += 1; self._ws()
            if self.i < len(self.data) and self.data[self.i] == 93: self.i += 1; return
            while True:
                self._skip_value(depth + 1); self._ws()
                if self.i < len(self.data) and self.data[self.i] == 93: self.i += 1; return
                if self.i >= len(self.data) or self.data[self.i] != 44: raise MetadataAuditError("INVALID_JSON")
                self.i += 1
        else:
            start = self.i
            while self.i < len(self.data) and self.data[self.i] not in b",]} \t\r\n": self.i += 1
            token = self.data[start:self.i].decode("ascii", errors="ignore")
            if token not in {"true", "false", "null"} and not re.fullmatch(
                r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?", token
            ):
                raise MetadataAuditError("INVALID_JSON")

    def scan(self) -> dict[tuple[str, ...], dict[str, int]]:
        self._ws()
        if self.i < len(self.data):
            self.root_type = {123: "object", 91: "array", 34: "string"}.get(
                self.data[self.i], "scalar"
            )
        self._value(())
        self._ws()
        if self.i != len(self.data):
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
                with archive.open(info) as member:
                    data = member.read(limits.max_member_bytes + 1)
                if len(data) > limits.max_member_bytes:
                    raise MetadataAuditError("ARCHIVE_EXPANSION_LIMIT")
                scanner = _Scanner(data, manifest)
                counts = scanner.scan()
                results.append({"member_name": info.filename, "root_type": scanner.root_type,
                    "structure_counts": scanner.structure, "fields": [
                    {"path": list(path), "json_type": "string_or_other", **stats}
                    for path, stats in sorted(counts.items())
                ]})
    except BadZipFile:
        raise MetadataAuditError("INVALID_ARCHIVE") from None
    return {"status": "implementation_ready_actual_export_verification_pending", "members": results}
