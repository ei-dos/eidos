"""EIDOS-authored, nonpersonal two-file Native fixture for M5 code-only checks."""
from __future__ import annotations

import hashlib
import json

from e92_source import authored_control_export

FILENAMES = ("e101-authored-a.json", "e101-authored-b.json")
SOURCE_SHA256 = (
    "1738c9bd733558d66b96faac3d7898f76286b07674f7307a93c39e1a7111dfe5",
    "34fc92a062af6a322bed1fc93e301ff14adb7a7cacb30eacf6ecae50cf0b4ff5",
)
MANIFEST_SHA256 = "5b13f3133580d7a47c25cb0300e61e0b9b22a82c7ca4926a5d0b5bcdc38af889"


def authored_two_file_export() -> tuple[tuple[tuple[str, bytes], ...], bytes]:
    original, _ = authored_control_export()
    conversations = json.loads(original)
    files = tuple(
        (name, json.dumps(conversations[index:index + 2], ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8"))
        for index, name in zip((0, 2), FILENAMES)
    )
    assert tuple(hashlib.sha256(content).hexdigest() for _, content in files) == SOURCE_SHA256
    manifest = {
        "manifest_version": "eidos-native-span-rights-e101-v1",
        "source_owner": "EIDOS",
        "dataset_kind": "authored_synthetic_nonpersonal",
        "scope": "local_tests_only",
        "operations": ["local_read", "transform", "embed", "index", "query", "rebuild", "delete"],
        "sources": [
            {"path": name, "sha256": digest}
            for name, digest in zip(FILENAMES, SOURCE_SHA256)
        ],
    }
    rights = json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                        separators=(",", ":")).encode("utf-8")
    assert hashlib.sha256(rights).hexdigest() == MANIFEST_SHA256
    return files, rights
