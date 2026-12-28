"""Current explicit synthetic source authorization, separate from interpretation."""
from __future__ import annotations

import json
from hashlib import sha256

E92_RIGHTS_MANIFEST_SHA256 = "de6580d5e21e5ec4ace365f98a50b46f3b25a5c4db775b3ebeccd8694aefd703"

E92_SOURCE_SHA256 = "76b11d8b7d1c60ff60b754c504e0ad868febcbf0445a606cabe3f92b18cb1279"

E92_SOURCE_FILENAME = "e92-control-preference.json"

# Separately pinned EIDOS-authored two-file fixture. This does not authorize
# owner files; the actual-source rights gate remains closed.
E101_RIGHTS_MANIFEST_SHA256 = "5b13f3133580d7a47c25cb0300e61e0b9b22a82c7ca4926a5d0b5bcdc38af889"
E101_SOURCES = {
    "e101-authored-a.json": "1738c9bd733558d66b96faac3d7898f76286b07674f7307a93c39e1a7111dfe5",
    "e101-authored-b.json": "34fc92a062af6a322bed1fc93e301ff14adb7a7cacb30eacf6ecae50cf0b4ff5",
}

_PINNED_SYNTHETIC_MANIFESTS = {
    E92_RIGHTS_MANIFEST_SHA256: (
        "eidos-native-span-rights-e92-v1", {E92_SOURCE_FILENAME: E92_SOURCE_SHA256},
    ),
    E101_RIGHTS_MANIFEST_SHA256: ("eidos-native-span-rights-e101-v1", E101_SOURCES),
}

def _approved_synthetic_manifest(rights_manifest_bytes: bytes | None) -> dict:
    """Validate the current local-only authorization; never accept user input as a grant."""
    if not isinstance(rights_manifest_bytes, bytes):
        raise LookupError("approved local synthetic rights are unavailable")
    pinned = _PINNED_SYNTHETIC_MANIFESTS.get(sha256(rights_manifest_bytes).hexdigest())
    if pinned is None:
        raise LookupError("approved local synthetic rights are unavailable")
    version, expected_sources = pinned
    try:
        manifest = json.loads(rights_manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise LookupError("approved local synthetic rights are unavailable") from error
    if (not isinstance(manifest, dict)
            or manifest.get("manifest_version") != version
            or manifest.get("source_owner") != "EIDOS"
            or manifest.get("dataset_kind") != "authored_synthetic_nonpersonal"
            or manifest.get("scope") != "local_tests_only"
            or not isinstance(manifest.get("sources"), list)
            or manifest.get("operations") != [
                "local_read", "transform", "embed", "index", "query", "rebuild", "delete",
            ] or manifest["sources"] != [
                {"path": name, "sha256": digest}
                for name, digest in expected_sources.items()
            ]):
        raise LookupError("approved local synthetic rights are unavailable")

    return manifest

def is_authorized_native_source(
    rights_manifest_bytes: bytes | None,
    provenance: object,
) -> bool:
    """Current source authorization shared by projection, selection and readback.

    Only pinned synthetic sources are authorized today. A future real-user
    authorization policy must be backed by server-side tenant/source rights;
    it must not introduce a second HLM/PDM/Moonphase execution path.
    """
    try:
        manifest = _approved_synthetic_manifest(rights_manifest_bytes)
    except LookupError:
        return False
    if (not isinstance(provenance, dict)
            or not isinstance(provenance.get("source_locator"), str)):
        return False
    locator = provenance["source_locator"]
    return any(
        isinstance(row, dict)
        and locator.startswith(row.get("path", "") + "#/")
        and row.get("sha256") == provenance.get("source_sha256")
        for row in manifest["sources"]
    )
