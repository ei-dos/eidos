from __future__ import annotations

import json
from pathlib import Path

import pytest

from eidos.batch.release import ReleaseError, freeze_release
from eidos.batch.runner import BatchError, run_batch


def _release(tmp_path: Path) -> tuple[Path, Path]:
    payload = tmp_path / "input.json"
    payload.write_text(json.dumps({"batch_contract": "eidos-batch-v1", "batch_id": "synthetic:test",
        "schema_version": "batch-record-v1", "records": [
            {"record_id": "invented-1", "category": "sample", "value": "fixture"}]}))
    manifest = tmp_path / "release.json"
    freeze_release(payload, manifest, release_id="rel-1", source_id="synthetic:test",
                   revision="r1", kind="synthetic_fixture", rights_basis="local_synthetic",
                   rights_reference="fixture-license-v1", frozen_at="2026-12-11T00:00:00Z")
    return payload, manifest


def test_release_freezes_exact_bytes_and_is_create_only(tmp_path: Path) -> None:
    payload, manifest = _release(tmp_path)
    with pytest.raises(FileExistsError):
        freeze_release(payload, manifest, release_id="rel-1", source_id="synthetic:test",
                       revision="r1", kind="synthetic_fixture", rights_basis="local_synthetic",
                       rights_reference="fixture-license-v1", frozen_at="2026-12-11T00:00:00Z")
    payload.write_text(payload.read_text() + " ")
    with pytest.raises(ReleaseError, match="differs"):
        run_batch(payload_path=payload, manifest_path=manifest, output_root=tmp_path / "out",
                  run_id="intent-1", attempt=1, code_version="abc", schema_version="v1",
                  config_sha256="cfg")
    assert not (tmp_path / "out/current.json").exists()


def test_retry_and_backfill_same_intent_reuse_artifact_and_preserve_last_success(tmp_path: Path) -> None:
    payload, manifest = _release(tmp_path)
    root = tmp_path / "out"
    first = run_batch(payload_path=payload, manifest_path=manifest, output_root=root,
                      run_id="intent-1", attempt=1, code_version="abc", schema_version="v1",
                      config_sha256="cfg")
    second = run_batch(payload_path=payload, manifest_path=manifest, output_root=root,
                       run_id="intent-1", attempt=2, code_version="abc", schema_version="v1",
                       config_sha256="cfg")
    assert first["artifact_sha256"] == second["artifact_sha256"]
    previous = (root / "current.json").read_bytes()
    def fail(_doc):
        raise RuntimeError("transform failed")
    with pytest.raises(RuntimeError):
        run_batch(payload_path=payload, manifest_path=manifest, output_root=root,
                  run_id="intent-2", attempt=1, code_version="abc", schema_version="v1",
                  config_sha256="cfg", transform_fn=fail)
    assert (root / "current.json").read_bytes() == previous

