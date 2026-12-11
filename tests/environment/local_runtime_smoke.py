"""Run the guarded local M7 replay, API, browser-checkpoint, and reset path."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from sqlalchemy import create_engine, text

from db import local_docker_environment
from db_guard import read_env_file, validate_config, validate_volume_labels
from eidos.storage import PostgresRepository


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/fixtures/m1_synthetic.json"
REQUEST_ID = "m7-local-smoke-synthetic"
TENANT_ID = "m7-local-smoke-tenant"
TENANT_ID_V02 = "m7-v02-local-smoke-tenant"
REQUEST_ID_V02 = "m7-v02-local-smoke-synthetic"
M2_REQUEST_ID_V02 = "m7-v02-mixed-m2-request"
PORT = 8000


def _run(command: list[str], *, env: dict[str, str] | None = None, capture: bool = True) -> str:
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=capture,
        text=True,
    )
    if result.returncode:
        detail = result.stderr.strip() if capture else ""
        raise RuntimeError(f"command failed ({result.returncode}): {' '.join(command)} {detail}")
    return result.stdout if capture else ""


def _guard(action: str, uv: str, env: dict[str, str]) -> None:
    _run([uv, "run", "--locked", "--no-sync", "python", "tests/environment/db.py", action], env=env, capture=False)


def _request(url: str, *, token: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = Request(
        url,
        data=data,
        method=method,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json",
                 **({"Content-Type": "application/json"} if body is not None else {})},
    )
    try:
        with urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


def _wait_for_api(url: str, process: subprocess.Popen, token: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"API server exited early with status {process.returncode}")
        try:
            status, _ = _request(f"{url}/openapi.json", token=token)
            if status == 200:
                return
        except (OSError, URLError):
            pass
        time.sleep(0.25)
    raise RuntimeError("API server did not become ready on loopback")


def _json_output(command: list[str], env: dict[str, str]) -> dict:
    output = _run(command, env=env)
    return json.loads(output)


def _assert_reset(values: dict[str, str]) -> None:
    env = local_docker_environment(values)
    compose_project = subprocess.run(
        ["docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=eidos_m1"],
        cwd=ROOT, env=env, check=True, capture_output=True, text=True,
    ).stdout.strip()
    volume = subprocess.run(
        ["docker", "volume", "inspect", "eidos_m1_pgdata"],
        cwd=ROOT, env=env, check=False, capture_output=True, text=True,
    )
    if compose_project:
        raise RuntimeError("guarded reset left an EIDOS M1 container behind")
    if volume.returncode == 0:
        raise RuntimeError("guarded reset left the owned EIDOS M1 volume behind")
    if "no such volume" not in f"{volume.stdout}\n{volume.stderr}".lower():
        raise RuntimeError("could not verify removal of the guarded EIDOS M1 volume")


def _require_empty_target(values: dict[str, str]) -> None:
    env = local_docker_environment(values)
    containers = subprocess.run(
        ["docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=eidos_m1"],
        cwd=ROOT, env=env, check=True, capture_output=True, text=True,
    ).stdout.strip()
    volume = subprocess.run(
        ["docker", "volume", "inspect", "--format", "{{json .Labels}}", "eidos_m1_pgdata"],
        cwd=ROOT, env=env, check=False, capture_output=True, text=True,
    )
    if containers:
        raise RuntimeError("an EIDOS M1 container already exists; smoke refuses to reset a live target")
    if volume.returncode == 0:
        labels = json.loads(volume.stdout)
        validate_volume_labels(labels if isinstance(labels, dict) else {})
        raise RuntimeError("the owned EIDOS M1 volume already exists; smoke requires an empty target")
    if "no such volume" not in f"{volume.stdout}\n{volume.stderr}".lower():
        raise RuntimeError("could not verify that the EIDOS M1 volume is absent")


def _make_m2_inputs(directory: Path) -> tuple[Path, Path, str]:
    canonical = json.loads(FIXTURE.read_text(encoding="utf-8"))
    valid = dict(canonical)
    valid["contract_version"] = "m2"
    valid["source"] = {**canonical["source"], "source_id": "synthetic:m7-m2-valid", "revision": "m2-valid-1"}
    invalid = json.loads(json.dumps(canonical))
    invalid["contract_version"] = "m2"
    invalid_source_id = "synthetic:m7-m2-invalid"
    invalid["source"] = {**canonical["source"], "source_id": invalid_source_id, "revision": "m2-invalid-1"}
    del invalid["messages"][3]["source_time"]
    valid_path, invalid_path = directory / "valid-m2.json", directory / "missing-time-m2.json"
    valid_path.write_text(json.dumps(valid, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    invalid_path.write_text(json.dumps(invalid, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return valid_path, invalid_path, invalid_source_id


def _set_one_active_alias(database_url: str, tenant_id: str, request_id: str) -> tuple[int, str]:
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        repository = PostgresRepository(engine)
        selection = repository.set_active_import_selection(tenant_id, [(request_id, 0)])
        item = repository.get_request_import(tenant_id, request_id, 0)
        if selection.generation != 1 or selection.replayed or item is None:
            raise RuntimeError("v0.2 selection did not initialize generation 1 for the canonical import")
        if selection.aliases != ((request_id, 0, item["import"]["import_id"]),):
            raise RuntimeError("v0.2 selection alias did not bind the canonical import")
        return selection.generation, str(item["import"]["import_id"])
    finally:
        engine.dispose()


def _assert_m2_mixed_state(database_url: str, tenant_id: str, request_id: str,
                           invalid_source_id: str, selected_request_id: str) -> dict:
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        repository = PostgresRepository(engine)
        summary = repository.get_request(tenant_id, request_id)
        if summary is None or summary["request"]["status"] != "completed_with_errors":
            raise RuntimeError("mixed M2 request did not preserve completed_with_errors status")
        items = summary["items"]
        if (len(items) != 2 or items[0]["item_status"] != "accepted"
                or items[1]["item_status"] != "quarantined"
                or items[1]["import_id"] is not None or items[1]["quarantine_record_id"] is None):
            raise RuntimeError("mixed M2 item outcomes or pinned versions are inconsistent")
        if repository.get_request_import(tenant_id, request_id, 1) is not None:
            raise RuntimeError("quarantined M2 item was exposed as an accepted import")
        if repository.get_request_evidence(tenant_id, request_id, 1) is not None:
            raise RuntimeError("quarantined M2 evidence was exposed to the eligible evidence path")
        selection = repository.get_active_import_selection(tenant_id)
        if (selection is None or selection.aliases != ((selected_request_id, 0,
                repository.get_request_import(tenant_id, selected_request_id, 0)["import"]["import_id"]),)):
            raise RuntimeError("malformed M2 input changed or entered the active selection")
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant_id})
            accepted_version = connection.execute(text(
                "SELECT ri.contract_version,ri.parser_version,i.contract_version,i.parser_version "
                "FROM eidos_import_request_items ri JOIN eidos_imports i "
                "ON i.tenant_id=ri.tenant_id AND i.import_id=ri.import_id "
                "WHERE ri.tenant_id=:tenant AND ri.request_id=:request AND ri.item_order=0 "
                "AND i.status='accepted'"
            ), {"tenant": tenant_id, "request": request_id}).one_or_none()
            if accepted_version is None or tuple(accepted_version) != ("m2", "m2.0", "m2", "m2.0"):
                raise RuntimeError("accepted M2 item/import did not retain m2/m2.0 versions")
            invalid_imports = connection.execute(text(
                "SELECT count(*) FROM eidos_imports WHERE tenant_id=:tenant AND source_id=:source"
            ), {"tenant": tenant_id, "source": invalid_source_id}).scalar_one()
            invalid_observations = connection.execute(text(
                "SELECT count(*) FROM eidos_pdm_observations WHERE tenant_id=:tenant AND source_id=:source"
            ), {"tenant": tenant_id, "source": invalid_source_id}).scalar_one()
            if invalid_imports or invalid_observations:
                raise RuntimeError("malformed M2 source entered imports or PDM observations")
        return {
            "items": [
                {
                    "item_order": item["item_order"],
                    "item_status": item["item_status"],
                    "source_id": item["source_id"],
                    "import_id": str(item["import_id"]) if item["import_id"] is not None else None,
                    "quarantine_record_id": (
                        str(item["quarantine_record_id"])
                        if item["quarantine_record_id"] is not None else None
                    ),
                }
                for item in items
            ],
            "selection_generation": selection.generation,
        }
    finally:
        engine.dispose()


def _assert_deleted_source_rows(database_url: str, tenant_id: str, request_id: str,
                                source_id: str, source_revision: str, import_id: str,
                                stored_snapshot_id: str) -> None:
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant_id})
            request = connection.execute(text(
                "SELECT status FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).scalar_one_or_none()
            if request != "deleted":
                raise RuntimeError("deleted canonical request tombstone is missing")
            if connection.execute(text(
                "SELECT count(*) FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).scalar_one():
                raise RuntimeError("deleted canonical request retained item handles")
            if connection.execute(text(
                "SELECT count(*) FROM eidos_imports WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision}).scalar_one():
                raise RuntimeError("deleted canonical source import row remains")
            for table in ("eidos_messages", "eidos_content_parts", "eidos_evidence_spans",
                          "eidos_pdm_import_observation_refs"):
                if connection.execute(text(
                    f"SELECT count(*) FROM {table} WHERE tenant_id=:tenant AND import_id=:import"
                ), {"tenant": tenant_id, "import": import_id}).scalar_one():
                    raise RuntimeError(f"deleted canonical source rows remain in {table}")
            if connection.execute(text(
                "SELECT count(*) FROM eidos_pdm_observations WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision}).scalar_one():
                raise RuntimeError("deleted canonical PDM observations remain")
            if connection.execute(text(
                "SELECT count(*) FROM eidos_moonphase_snapshots WHERE tenant_id=:tenant AND stored_snapshot_id=:snapshot"
            ), {"tenant": tenant_id, "snapshot": stored_snapshot_id}).scalar_one():
                raise RuntimeError("deleted canonical snapshot row remains")
            if connection.execute(text(
                "SELECT count(*) FROM eidos_active_import_selection_refs WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).scalar_one():
                raise RuntimeError("deleted canonical alias remains in active selection")
            generation = connection.execute(text(
                "SELECT generation FROM eidos_active_import_selections WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id}).scalar_one_or_none()
            if generation != 2:
                raise RuntimeError("deleting the selected request did not advance the selection generation")
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=("v0.1", "v0.2"), default="v0.1")
    args = parser.parse_args(argv)
    tenant_id = TENANT_ID_V02 if args.scenario == "v0.2" else TENANT_ID
    request_id = REQUEST_ID_V02 if args.scenario == "v0.2" else REQUEST_ID
    if sys.implementation.name != "cpython" or sys.version_info[:3] != (3, 14, 7):
        raise RuntimeError("M7 smoke requires the locked CPython 3.14.7 interpreter")
    uv = shutil.which("uv")
    if not uv or not subprocess.run([uv, "--version"], capture_output=True, text=True, check=True).stdout.strip().startswith("uv 0.13.13"):
        raise RuntimeError("M7 smoke requires uv 0.13.13 on PATH")
    node = shutil.which("node")
    if not node or subprocess.run([node, "--version"], capture_output=True, text=True, check=True).stdout.strip() != "v24.21.0":
        raise RuntimeError("M7 smoke requires Node 24.21.0 on PATH")

    env_path = ROOT / ".env"
    example = ROOT / ".env.example"
    created_env = False
    process = None
    reset_started = False
    token_path: Path | None = None
    m2_workspace: tempfile.TemporaryDirectory | None = None
    selection_generation: int | None = None
    selected_import_id: str | None = None
    m2_state: dict | None = None
    try:
        created_env = not env_path.exists()
        if created_env:
            shutil.copyfile(example, env_path)
        expected = read_env_file(example)
        values = read_env_file(env_path)
        validate_config(values)
        if values != expected:
            raise RuntimeError("M7 smoke accepts only the committed synthetic .env.example values")

        _require_empty_target(values)
        reset_started = True
        _guard("up", uv, os.environ.copy())
        _guard("verify", uv, os.environ.copy())
        _guard("migrate", uv, os.environ.copy())

        runtime_env = os.environ.copy()
        runtime_env.update(values)
        runtime_env["EIDOS_DATABASE_URL"] = values["EIDOS_DATABASE_URL"]
        prepared = _json_output([
            uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
            "--action", "prepare", "--tenant-id", tenant_id, "--request-id", request_id,
            "--input", str(FIXTURE),
        ], runtime_env)
        first = _json_output([
            uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
            "--action", "process", "--tenant-id", tenant_id, "--request-id", request_id,
            "--input", str(FIXTURE),
        ], runtime_env)
        before_replay = _json_output([
            uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
            "--action", "read", "--tenant-id", tenant_id, "--request-id", request_id,
        ], runtime_env)
        replay = _json_output([
            uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
            "--action", "process", "--tenant-id", tenant_id, "--request-id", request_id,
            "--input", str(FIXTURE),
        ], runtime_env)
        if prepared.get("status") != "received" or first.get("status") != "completed" or replay.get("status") != "completed" or not replay.get("replayed"):
            raise RuntimeError("synthetic prepare/process replay did not reach stable completed state")
        if first.get("request_id") != replay.get("request_id") or first.get("fingerprint") != replay.get("fingerprint"):
            raise RuntimeError("same-ID replay changed request identity")
        after_replay = _json_output([
            uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
            "--action", "read", "--tenant-id", tenant_id, "--request-id", request_id,
        ], runtime_env)
        items_before = before_replay.get("items", [])
        items_after = after_replay.get("items", [])
        if (len(items_before) != 1 or len(items_after) != 1
                or items_before[0].get("item_status") != "accepted"
                or items_after[0].get("item_status") != "accepted"
                or items_before[0].get("import_id") != items_after[0].get("import_id")
                or items_before != items_after
                or before_replay.get("request") != after_replay.get("request")):
            raise RuntimeError("same-ID replay changed stored request IDs, status, or item counts")

        canonical_import_id = items_after[0]["import_id"]
        if args.scenario == "v0.2":
            selection_generation, selected_import_id = _set_one_active_alias(
                values["EIDOS_DATABASE_URL"], tenant_id, request_id
            )
            if selected_import_id != canonical_import_id:
                raise RuntimeError("active selection changed the canonical M1 import identity")
            m2_workspace = tempfile.TemporaryDirectory(prefix="eidos-m7-m2-")
            valid_m2, invalid_m2, invalid_source_id = _make_m2_inputs(Path(m2_workspace.name))
            m2_prepared = _json_output([
                uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                "--action", "prepare", "--tenant-id", tenant_id, "--request-id", M2_REQUEST_ID_V02,
                "--input", str(valid_m2), "--input", str(invalid_m2),
            ], runtime_env)
            m2_processed = _json_output([
                uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                "--action", "process", "--tenant-id", tenant_id, "--request-id", M2_REQUEST_ID_V02,
                "--input", str(valid_m2), "--input", str(invalid_m2),
            ], runtime_env)
            m2_summary = _json_output([
                uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                "--action", "read", "--tenant-id", tenant_id, "--request-id", M2_REQUEST_ID_V02,
            ], runtime_env)
            malformed_verdict = _json_output([
                uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                "--tenant-id", tenant_id, "--input", str(invalid_m2),
            ], runtime_env)
            if (m2_prepared.get("status") != "received"
                    or m2_processed.get("status") != "completed_with_errors"
                    or m2_summary.get("request", {}).get("status") != "completed_with_errors"
                    or len(m2_summary.get("items", [])) != 2
                    or [item.get("item_status") for item in m2_summary["items"]] != ["accepted", "quarantined"]
                    or m2_summary["items"][1].get("source_id") != invalid_source_id
                    or m2_summary["items"][1].get("quarantine_record_id") is None
                    or len(malformed_verdict.get("quarantined", [])) != 1
                    or malformed_verdict["quarantined"][0].get("validation_decision") != "quarantined"
                    or malformed_verdict["quarantined"][0].get("contract_version") != "m2"
                    or malformed_verdict["quarantined"][0].get("parser_version") != "m2.0"
                    or "source_time" not in malformed_verdict["quarantined"][0].get("validation_reason", "")):
                raise RuntimeError("mixed M2 prepare/process did not reach the expected request outcome")
            m2_state = _assert_m2_mixed_state(
                values["EIDOS_DATABASE_URL"], tenant_id, M2_REQUEST_ID_V02,
                invalid_source_id, request_id,
            )

        stored_projection = _json_output([
            uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
            "--action", "project", "--tenant-id", tenant_id, "--request-id", request_id,
            "--item-order", "0", "--start-date", "2026-01-01", "--end-date", "2026-01-03",
            "--timezone", "UTC",
        ], runtime_env)
        if (stored_projection.get("request_id") != request_id
                or stored_projection.get("item_order") != 0
                or stored_projection.get("import_id") != canonical_import_id
                or not stored_projection.get("stored_snapshot_id")
                or not stored_projection.get("content_snapshot_id")
                or stored_projection.get("observation_count", 0) < 1
                or stored_projection.get("membership_count", 0) < 1):
            raise RuntimeError("CLI projection did not persist a verifiable stored PDM/Moonphase result")
        stored_projection_replay = _json_output([
            uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
            "--action", "project", "--tenant-id", tenant_id, "--request-id", request_id,
            "--item-order", "0", "--start-date", "2026-01-01", "--end-date", "2026-01-03",
            "--timezone", "UTC",
        ], runtime_env)
        stable_projection_fields = (
            "request_id", "item_order", "import_id", "stored_snapshot_id", "content_snapshot_id",
            "observation_count", "membership_count", "unassigned_count", "snapshot",
        )
        if any(stored_projection.get(key) != stored_projection_replay.get(key)
               for key in stable_projection_fields):
            raise RuntimeError("CLI projection replay changed stored IDs or results")

        _run([node, "frontend/build.mjs"], env=runtime_env)
        token = secrets.token_urlsafe(32)
        descriptor, token_file = tempfile.mkstemp(prefix=f"eidos-{args.scenario}-token-")
        token_path = Path(token_file)
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as token_handle:
            token_handle.write(token)
        runtime_env["EIDOS_API_PRINCIPALS_JSON"] = json.dumps({token: tenant_id}, separators=(",", ":"))
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", PORT)) == 0:
                raise RuntimeError("loopback port 8000 is occupied; stop the unrelated service and retry")
        process = subprocess.Popen([
            uv, "run", "--locked", "--no-sync", "uvicorn", "eidos.api.app:app",
            "--host", "127.0.0.1", "--port", str(PORT), "--no-access-log",
        ], cwd=ROOT, env=runtime_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        base = f"http://127.0.0.1:{PORT}"
        _wait_for_api(base, process, token)

        project_status, projected = _request(f"{base}/v1/snapshots/project", token=token, method="POST", body={
            "request_id": request_id, "item_order": 0, "start_date": "2026-01-01",
            "end_date": "2026-01-03", "timezone_name": "UTC",
        })
        replay_status, replayed_projection = _request(f"{base}/v1/snapshots/project", token=token, method="POST", body={
            "request_id": request_id, "item_order": 0, "start_date": "2026-01-01",
            "end_date": "2026-01-03", "timezone_name": "UTC",
        })
        if (project_status != 200 or replay_status != 200
                or projected.get("stored_snapshot_id") != replayed_projection.get("stored_snapshot_id")
                or projected.get("summary") != replayed_projection.get("summary")):
            raise RuntimeError(
                "API projection replay failed or changed identity/summary "
                f"(first_status={project_status}, replay_status={replay_status})"
            )
        snapshot_id = projected["stored_snapshot_id"]
        summary = projected["summary"]
        if summary.get("unknown_time_observation_count") != 1 or not summary.get("cell_states"):
            raise RuntimeError("API snapshot did not preserve active and unknown-time fixture results")

        snapshot_status, _ = _request(
            f"{base}/v1/snapshots/{snapshot_id}?" + urlencode({"request_id": request_id, "item_order": 0}), token=token)
        if snapshot_status != 200:
            raise RuntimeError("API snapshot read failed")
        slot_id = summary["cell_states"][0]["slot_id"]
        evidence_status, evidence = _request(
            f"{base}/v1/snapshots/{snapshot_id}/cells/{slot_id}/evidence?" + urlencode({"request_id": request_id, "item_order": 0}), token=token)
        if evidence_status != 200 or evidence.get("status") != "observed" or not evidence.get("evidence"):
            raise RuntimeError("API exact cell evidence read failed")

        from eidos.ingestion import parse_document
        provenance = parse_document(FIXTURE.read_bytes()).provenance
        search_query = urlencode({
            "request_id": request_id, "item_order": 0, "source_id": provenance.source_id,
            "source_revision": provenance.source_revision, "source_sha256": provenance.source_sha256_utf8,
        })
        search_status, search = _request(f"{base}/v1/evidence/music-preference?{search_query}", token=token)
        if search_status != 200 or search.get("decision") != "supported" or not search.get("evidence") or not search.get("unknown_time_evidence"):
            raise RuntimeError("API evidence search did not return dated and unknown-time evidence")

        lineage = None
        canonical_item = None
        m2_valid = None
        m2_invalid = None
        if args.scenario == "v0.2":
            canonical_status, canonical_item = _request(
                f"{base}/v1/requests/{request_id}/items/0/status", token=token)
            if (canonical_status != 200 or canonical_item.get("request_phase") != "completed"
                    or canonical_item.get("item_outcome") != "accepted" or not canonical_item.get("selected")
                    or canonical_item.get("selection_generation") != selection_generation
                    or canonical_item.get("import_id") != canonical_import_id):
                raise RuntimeError("API request status did not expose the selected canonical M1 alias")

            lineage_status, lineage = _request(
                f"{base}/v1/snapshots/{snapshot_id}/cells/{slot_id}/lineage?" + urlencode({
                    "request_id": request_id, "item_order": 0, "evidence_id": evidence["evidence"][0]["evidence_id"],
                }), token=token)
            if lineage_status != 200:
                raise RuntimeError("API exact snapshot lineage read failed")
            m2_valid_status, m2_valid = _request(
                f"{base}/v1/requests/{M2_REQUEST_ID_V02}/items/0/status", token=token)
            m2_invalid_status, m2_invalid = _request(
                f"{base}/v1/requests/{M2_REQUEST_ID_V02}/items/1/status", token=token)
            if (m2_valid_status != 200 or m2_valid.get("request_phase") != "completed_with_errors"
                    or m2_valid.get("item_outcome") != "accepted" or m2_valid.get("selected")
                    or m2_valid.get("selection_generation") != selection_generation
                    or m2_invalid_status != 200 or m2_invalid.get("request_phase") != "completed_with_errors"
                    or m2_invalid.get("item_outcome") != "quarantined" or m2_invalid.get("selected")
                    or m2_invalid.get("reason_code") != "parser_quarantine"
                    or m2_invalid.get("selection_generation") != selection_generation):
                raise RuntimeError("API did not preserve mixed M2 accepted/quarantined status and versions")

        print(f"Headless browser checkpoint pending CTO verification: {base}/ui/")
        print(f"Bearer token file (mode 0600): {token_path}")
        print(f"Use request_id={request_id}; item_order=0; dates=2026-01-01..2026-01-03 UTC.")
        checkpoint = {
            "scenario": args.scenario,
            "request_id": request_id,
            "item_order": 0,
            "import_id": canonical_import_id,
            "source_id": provenance.source_id,
            "source_revision": provenance.source_revision,
            "source_sha256": provenance.source_sha256_utf8,
            "selection_generation": selection_generation,
            "stored_snapshot_id": snapshot_id,
            "slot_id": slot_id,
            "api_evidence": [
                {key: span[key] for key in (
                    "observation_id", "evidence_id", "source_message_id", "content_part_id",
                    "start_offset", "end_offset", "text_sha256",
                )}
                for span in evidence["evidence"]
            ],
            "lineage": ({
                "request": lineage.get("request"),
                "imported": lineage.get("imported"),
                "message": lineage.get("message"),
                "evidence": lineage.get("evidence"),
                "hlm": lineage.get("hlm"),
                "pdm": lineage.get("pdm"),
                "snapshot": lineage.get("snapshot"),
            } if lineage else None),
            "request_status": canonical_item,
            "mixed_m2_status": {"accepted": m2_valid, "quarantined": m2_invalid},
            "mixed_m2": m2_state,
        }
        print("Headless/API expected metadata (no token or raw text): " + json.dumps(checkpoint, sort_keys=True))
        print("CTO must run and record the actual headless project/search/evidence check. Enter CONTINUE only to resume teardown; this input is not browser evidence.", flush=True)
        if input().strip() != "CONTINUE":
            raise RuntimeError("smoke teardown was not continued after the browser checkpoint")

        cli_delete = _json_output([
            uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
            "--action", "delete", "--tenant-id", tenant_id, "--request-id", request_id,
        ], runtime_env)
        if not cli_delete.get("succeeded"):
            raise RuntimeError("request deletion did not succeed")
        stale_urls = [
            f"{base}/v1/snapshots/{snapshot_id}?" + urlencode({"request_id": request_id, "item_order": 0}),
            f"{base}/v1/snapshots/{snapshot_id}/cells/{slot_id}/evidence?" + urlencode({"request_id": request_id, "item_order": 0}),
            f"{base}/v1/requests/{request_id}/items/0/status",
            f"{base}/v1/evidence/music-preference?{search_query}",
        ]
        if any(_request(url, token=token)[0] != 404 for url in stale_urls):
            raise RuntimeError("a deleted request left an old snapshot/evidence/search handle readable")
        if args.scenario == "v0.2":
            _assert_deleted_source_rows(
                values["EIDOS_DATABASE_URL"], tenant_id, request_id,
                provenance.source_id, provenance.source_revision, canonical_import_id, snapshot_id,
            )
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
        _guard("reset", uv, os.environ.copy())
        reset_started = False
        _assert_reset(values)
        print(f"M7 {args.scenario} local phases passed: import/replay, API checks, deletion stale-ID checks, guarded reset. Browser verification is reported separately by CTO.")
        return 0
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        try:
            if reset_started:
                _guard("reset", uv, os.environ.copy())
        finally:
            if created_env and env_path.exists():
                env_path.unlink()
            if token_path is not None and token_path.exists():
                token_path.unlink()
            if m2_workspace is not None:
                m2_workspace.cleanup()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"M7 local smoke failed ({type(error).__name__}): {error}", file=sys.stderr)
        raise SystemExit(1)
