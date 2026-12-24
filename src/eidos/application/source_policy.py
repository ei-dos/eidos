"""Current explicit synthetic source authorization, separate from interpretation."""
from __future__ import annotations

import json
from hashlib import sha256

E92_RIGHTS_MANIFEST_SHA256 = "de6580d5e21e5ec4ace365f98a50b46f3b25a5c4db775b3ebeccd8694aefd703"

E92_SOURCE_SHA256 = "76b11d8b7d1c60ff60b754c504e0ad868febcbf0445a606cabe3f92b18cb1279"

E92_SOURCE_FILENAME = "e92-control-preference.json"

def _approved_synthetic_manifest(rights_manifest_bytes: bytes | None) -> dict:
    """Validate the current local-only authorization; never accept user input as a grant."""
    if not isinstance(rights_manifest_bytes, bytes) or (
        sha256(rights_manifest_bytes).hexdigest() != E92_RIGHTS_MANIFEST_SHA256
    ):
        raise LookupError("approved local synthetic rights are unavailable")
    try:
        manifest = json.loads(rights_manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise LookupError("approved local synthetic rights are unavailable") from error
    if (not isinstance(manifest, dict)
            or manifest.get("manifest_version") != "eidos-native-span-rights-e92-v1"
            or manifest.get("source_owner") != "EIDOS"
            or manifest.get("dataset_kind") != "authored_synthetic_nonpersonal"
            or manifest.get("scope") != "local_tests_only"
            or not isinstance(manifest.get("sources"), list)
            or manifest.get("operations") != [
                "local_read", "transform", "embed", "index", "query", "rebuild", "delete",
            ]):
        raise LookupError("approved local synthetic rights are unavailable")

    return manifest

def is_authorized_native_source(
    rights_manifest_bytes: bytes | None,
    provenance: object,
) -> bool:
    """Current source authorization shared by projection, selection and readback.

    Only the pinned synthetic source is authorized today. A future real-user
    authorization policy must be backed by server-side tenant/source rights;
    it must not introduce a second HLM/PDM/Moonphase execution path.
    """
    try:
        manifest = _approved_synthetic_manifest(rights_manifest_bytes)
    except LookupError:
        return False
    if (not isinstance(provenance, dict)
            or provenance.get("source_sha256") != E92_SOURCE_SHA256
            or not isinstance(provenance.get("source_locator"), str)
            or not provenance["source_locator"].startswith(E92_SOURCE_FILENAME + "#/")):
        return False
    return any(
        isinstance(row, dict)
        and row.get("path") == E92_SOURCE_FILENAME
        and row.get("sha256") == E92_SOURCE_SHA256
        for row in manifest["sources"]
    )
