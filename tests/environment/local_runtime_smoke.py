"""Run the guarded local M7/M8 replay, API, browser-checkpoint, and reset path."""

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
from datetime import date
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from sqlalchemy import create_engine, text

from db import local_docker_environment
from db_guard import read_env_file, validate_config, validate_volume_labels
from eidos.pipeline import project_active_stored_pdm_selection
from eidos.storage import PostgresRepository


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/fixtures/m1_synthetic.json"
OVERLAP_FIXTURE = ROOT / "tests/fixtures/overlap_synthetic.json"
REQUEST_ID = "m7-local-smoke-synthetic"
TENANT_ID = "m7-local-smoke-tenant"
TENANT_ID_V02 = "m7-v02-local-smoke-tenant"
REQUEST_ID_V02 = "m7-v02-local-smoke-synthetic"
M2_REQUEST_ID_V02 = "m7-v02-mixed-m2-request"
TENANT_ID_M8 = "m8-local-smoke-tenant"
REQUEST_ID_M8 = "m8-local-smoke-i1"
REQUEST_ID_M8_FULL_COPY = "m8-local-smoke-identical-full"
REQUEST_ID_M8_I2 = "m8-local-smoke-i2"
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


def _request_with_headers(url: str, *, token: str) -> tuple[int, dict, dict[str, str]]:
    request = Request(
        url, method="GET",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    try:
        with urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read()), dict(response.headers.items())
    except HTTPError as error:
        return error.code, json.loads(error.read() or b"{}"), dict(error.headers.items())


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


def _make_changed_body_input(directory: Path) -> Path:
    changed = json.loads(FIXTURE.read_text(encoding="utf-8"))
    changed["messages"][1]["content_parts"][0]["text"] += " changed remainder"
    path = directory / "changed-revision-one.json"
    path.write_text(json.dumps(changed, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return path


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


def _project_active_aliases(database_url: str, tenant_id: str, request_ids: list[str]):
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        repository = PostgresRepository(engine)
        aliases = [(request_id, 0) for request_id in request_ids]
        selection = repository.set_active_import_selection(tenant_id, aliases)
        stored_aliases = []
        for request_id, item_order in aliases:
            imported = repository.get_request_import(tenant_id, request_id, item_order)
            if imported is None:
                raise RuntimeError("active selection item has no accepted stored import")
            stored_aliases.append((request_id, item_order, str(imported["import"]["import_id"])))
        projected = project_active_stored_pdm_selection(
            repository,
            tenant_id=tenant_id,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 2),
            timezone_name="UTC",
        )
        if projected.generation != selection.generation or projected.aliases != tuple(sorted(stored_aliases)):
            raise RuntimeError("active snapshot did not retain its selected aliases/generation")
        return selection, projected
    finally:
        engine.dispose()


def _m8_database_state(database_url: str, tenant_id: str, snapshot_id: str,
                      request_ids: list[str], expected_e3_revisions: set[str] | None = None) -> dict:
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant_id})
            snapshot = connection.execute(text(
                "SELECT active_selection_generation,map_version,crosswalk_version,geometry_version,"
                "unknown_time_observation_count FROM eidos_moonphase_snapshots "
                "WHERE tenant_id=:tenant AND stored_snapshot_id=:snapshot"
            ), {"tenant": tenant_id, "snapshot": snapshot_id}).mappings().one_or_none()
            if snapshot is None:
                raise RuntimeError("M8 database snapshot row is missing")
            aliases = connection.execute(text(
                "SELECT request_id,item_order,import_id FROM eidos_moonphase_selection_refs "
                "WHERE tenant_id=:tenant AND stored_snapshot_id=:snapshot ORDER BY request_id,item_order"
            ), {"tenant": tenant_id, "snapshot": snapshot_id}).mappings().all()
            cells = connection.execute(text(
                "SELECT slot_id,frequency,brightness,observation_count FROM eidos_moonphase_cells "
                "WHERE tenant_id=:tenant AND stored_snapshot_id=:snapshot ORDER BY slot_id"
            ), {"tenant": tenant_id, "snapshot": snapshot_id}).mappings().all()
            unassigned = connection.execute(text(
                "SELECT observation_id,reason FROM eidos_moonphase_unassigned "
                "WHERE tenant_id=:tenant AND stored_snapshot_id=:snapshot ORDER BY observation_id"
            ), {"tenant": tenant_id, "snapshot": snapshot_id}).mappings().all()
            cell_refs = connection.execute(text(
                "SELECT slot_id,import_id,observation_id FROM eidos_moonphase_cell_observations "
                "WHERE tenant_id=:tenant AND stored_snapshot_id=:snapshot ORDER BY slot_id,observation_id"
            ), {"tenant": tenant_id, "snapshot": snapshot_id}).mappings().all()
            pdm_refs = connection.execute(text(
                "SELECT r.import_id,r.observation_id,r.evidence_id,o.source_revision,o.source_message_id,"
                "o.content_part_id,o.evidence_start,o.evidence_end,o.evidence_sha256_utf8 "
                "FROM eidos_pdm_import_observation_refs r JOIN eidos_pdm_observations o "
                "ON o.tenant_id=r.tenant_id AND o.observation_row_id=r.observation_row_id "
                "WHERE r.tenant_id=:tenant AND r.import_id IN ("
                "SELECT item.import_id FROM eidos_import_request_items item "
                "WHERE item.tenant_id=:tenant AND item.request_id=ANY(:requests)) "
                "AND r.evidence_id='E3' ORDER BY o.source_revision,r.import_id"
            ), {"tenant": tenant_id, "requests": request_ids}).mappings().all()
            evidence_ids = connection.execute(text(
                "SELECT DISTINCT ref.evidence_id FROM eidos_pdm_import_observation_refs ref "
                "WHERE ref.tenant_id=:tenant AND ref.import_id IN ("
                "SELECT item.import_id FROM eidos_import_request_items item "
                "WHERE item.tenant_id=:tenant AND item.request_id=ANY(:requests)) "
                "ORDER BY ref.evidence_id"
            ), {"tenant": tenant_id, "requests": request_ids}).scalars().all()
        result = {
            "generation": snapshot["active_selection_generation"],
            "map_version": snapshot["map_version"],
            "crosswalk_version": snapshot["crosswalk_version"],
            "geometry_version": snapshot["geometry_version"],
            "unknown_time_observation_count": snapshot["unknown_time_observation_count"],
            "unassigned": [dict(row) for row in unassigned],
            "unassigned_count": len(unassigned),
            "evidence_ids": list(evidence_ids),
            "aliases": [{"request_id": row["request_id"], "item_order": row["item_order"],
                         "import_id": str(row["import_id"])} for row in aliases],
            "cells": [{"slot_id": row["slot_id"], "frequency": float(row["frequency"]),
                       "brightness": float(row["brightness"]), "observation_count": row["observation_count"]}
                      for row in cells],
            "cell_observations": [{"slot_id": row["slot_id"], "import_id": str(row["import_id"]),
                                   "observation_id": row["observation_id"]} for row in cell_refs],
            "e3_import_refs": [{**dict(row), "import_id": str(row["import_id"]),
                                "source_revision": str(row["source_revision"])} for row in pdm_refs],
        }
        expected_revisions = expected_e3_revisions if expected_e3_revisions is not None else {"1", "2"}
        if {str(row["source_revision"]) for row in result["e3_import_refs"]} != expected_revisions:
            raise RuntimeError("M8 database E3 references do not match the active request revisions")
        if any(row["observation_id"] != "pdm-observation:E3" or row["evidence_id"] != "E3"
               or row["source_message_id"] != "M2" or row["content_part_id"] != "M2-P1"
               or row["evidence_start"] != 0 or row["evidence_end"] != 8
               or row["evidence_sha256_utf8"] != "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350"
               for row in result["e3_import_refs"]):
            raise RuntimeError("M8 database E3 source-message/span lineage is inconsistent")
        expected_unassigned = [{"observation_id": "pdm-observation:E4", "reason": "ambiguous"}] \
            if expected_revisions == {"1", "2"} else []
        if result["unassigned"] != expected_unassigned:
            raise RuntimeError("M8 database E4 unassigned reason/count does not match the active selection")
        expected_evidence_ids = {"E1", "E2", "E3", "E4", "E5"} \
            if expected_revisions == {"1", "2"} else {"E3"}
        if set(result["evidence_ids"]) != expected_evidence_ids or "E6" in result["evidence_ids"]:
            raise RuntimeError("M8 PDM evidence IDs included ineligible E6 or differ from the active source revisions")
        return result
    finally:
        engine.dispose()


def _m8_evidence_owner(database_url: str, tenant_id: str, snapshot_id: str) -> tuple[str, str]:
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant_id})
            row = connection.execute(text(
                "SELECT alias.request_id,imported.source_revision FROM eidos_moonphase_cell_observations cell "
                "JOIN eidos_moonphase_selection_refs alias ON alias.tenant_id=cell.tenant_id "
                "AND alias.stored_snapshot_id=cell.stored_snapshot_id AND alias.import_id=cell.import_id "
                "JOIN eidos_imports imported ON imported.tenant_id=alias.tenant_id AND imported.import_id=alias.import_id "
                "WHERE cell.tenant_id=:tenant AND cell.stored_snapshot_id=:snapshot "
                "AND cell.slot_id='pdm:slot:fixture:preferences:music' "
                "AND cell.observation_id='pdm-observation:E3' ORDER BY alias.request_id LIMIT 1"
            ), {"tenant": tenant_id, "snapshot": snapshot_id}).mappings().one_or_none()
        if row is None:
            raise RuntimeError("M8 combined snapshot has no E3 cell evidence owner")
        return row["request_id"], str(row["source_revision"])
    finally:
        engine.dispose()


def _assert_m8_api_snapshot(
    base: str, token: str, stored_snapshot_id: str, *, generation: int,
    unknown_count: int, unassigned_count: int, active_cell_count: int, include_career: bool,
    evidence_request_id: str = REQUEST_ID_M8_I2, evidence_revision: str = "2",
) -> dict:
    query = urlencode({"request_id": evidence_request_id, "item_order": 0})
    status, snapshot = _request(f"{base}/v1/snapshots/{stored_snapshot_id}?{query}", token=token)
    request_status, request = _request(
        f"{base}/v1/requests/{evidence_request_id}/items/0/status", token=token
    )
    if (status != 200 or request_status != 200 or not request.get("selected")
            or request.get("selection_generation") != generation
            or snapshot.get("stored_snapshot_id") != stored_snapshot_id
            or snapshot.get("unknown_time_observation_count") != unknown_count
            or snapshot.get("unassigned_count") != unassigned_count
            or snapshot.get("active_cell_count") != active_cell_count
            or "exact_text" in json.dumps(snapshot)):
        raise RuntimeError("M8 API snapshot/status did not match active selection or privacy contract")
    cells = {cell["slot_id"]: cell for cell in snapshot.get("cell_states", [])}
    music = cells.get("pdm:slot:fixture:preferences:music")
    career = cells.get("pdm:slot:fixture:goals_aspirations:career:data-engineering")
    if (music is None or music.get("frequency") != (2.0 if include_career else 1.0)
            or music.get("brightness") != (0.6667 if include_career else 0.5)
            or (career is not None) != include_career
            or (include_career and (career.get("frequency") != 1.0 or career.get("brightness") != 0.5))):
        raise RuntimeError("M8 API cells do not match the selected I1/I2 gold")
    slot_id = "pdm:slot:fixture:preferences:music"
    evidence_status, evidence = _request(
        f"{base}/v1/snapshots/{stored_snapshot_id}/cells/{slot_id}/evidence?{query}", token=token
    )
    expected_evidence_ids = ["E1", "E3"] if evidence_revision == "1" else ["E3"]
    if (evidence_status != 200 or evidence.get("status") != "observed"
            or [span.get("evidence_id") for span in evidence.get("evidence", [])] != expected_evidence_ids):
        raise RuntimeError("M8 I2 cell evidence did not return only the shared E3 reference")
    expected_digest = "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350"
    e3_evidence = next(
        (item for item in evidence["evidence"] if item.get("evidence_id") == "E3"), None
    )
    if (e3_evidence is None or e3_evidence.get("observation_id") != "pdm-observation:E3"
            or e3_evidence.get("source_message_id") != "M2"
            or e3_evidence.get("source_role") != "user"
            or e3_evidence.get("content_part_id") != "M2-P1"
            or e3_evidence.get("start_offset") != 0 or e3_evidence.get("end_offset") != 8
            or e3_evidence.get("text_sha256") != expected_digest):
        raise RuntimeError("M8 explicit cell evidence E3 metadata differs from the pinned source span")
    lineage_status, lineage = _request(
        f"{base}/v1/snapshots/{stored_snapshot_id}/cells/{slot_id}/lineage?" + urlencode({
            "request_id": evidence_request_id, "item_order": 0, "evidence_id": "E3",
        }), token=token,
    )
    imported = lineage.get("imported", {})
    message = lineage.get("message", {})
    span = lineage.get("evidence", {})
    hlm = lineage.get("hlm", {})
    pdm = lineage.get("pdm", {})
    snap = lineage.get("snapshot", {})
    if (lineage_status != 200 or imported.get("source_id") != "synthetic:canonical-conversation"
            or imported.get("source_revision") != evidence_revision
            or message.get("source_message_id") != "M2" or message.get("locator") != "C1/M2"
            or message.get("role") != "user" or message.get("source_time_original") != "2026-01-02T09:00:00Z"
            or span.get("evidence_id") != "E3" or span.get("content_part_id") != "M2-P1"
            or span.get("start_offset") != 0 or span.get("end_offset") != 8
            or span.get("text_sha256") != expected_digest
            or e3_evidence.get("evidence_id") != span.get("evidence_id")
            or e3_evidence.get("observation_id") != pdm.get("observation_id")
            or e3_evidence.get("source_message_id") != pdm.get("observation_message_id")
            or e3_evidence.get("content_part_id") != span.get("content_part_id")
            or e3_evidence.get("start_offset") != span.get("start_offset")
            or e3_evidence.get("end_offset") != span.get("end_offset")
            or e3_evidence.get("text_sha256") != span.get("text_sha256")
            or hlm.get("decision") != "mapped" or hlm.get("concept_id") != "hlm:concept:preference:music"
            or pdm.get("observation_message_id") != "M2"
            or pdm.get("observation_source_revision") != evidence_revision
            or snap.get("stored_snapshot_id") != stored_snapshot_id
            or snap.get("active_selection_generation") != generation
            or len(snap.get("active_aliases", [])) != (2 if include_career else 1)):
        raise RuntimeError("M8 E3 API lineage did not match the pinned I2 source and snapshot versions")
    return {
        "request_id": evidence_request_id,
        "selection_generation": request["selection_generation"],
        "stored_snapshot_id": stored_snapshot_id,
        "versions": {
            "catalog": hlm.get("catalog_version"), "resolver": hlm.get("resolver_version"),
            "map": pdm.get("map_version"), "crosswalk": pdm.get("crosswalk_version"),
            "geometry": snap.get("geometry_version"),
        },
        "evidence": {
            "observation_id": e3_evidence["observation_id"],
            "evidence_id": e3_evidence["evidence_id"],
            "source_message_id": e3_evidence["source_message_id"],
            "source_role": e3_evidence["source_role"],
            "content_part_id": e3_evidence["content_part_id"],
            "start_offset": e3_evidence["start_offset"], "end_offset": e3_evidence["end_offset"],
            "text_sha256": e3_evidence["text_sha256"],
        },
        "cells": [
            {"slot_id": cell["slot_id"], "frequency": cell["frequency"], "brightness": cell["brightness"]}
            for cell in snapshot.get("cell_states", [])
        ],
    }


def _assert_m8_snapshot_stale(base: str, token: str, snapshot_id: str, request_id: str) -> None:
    query = urlencode({"request_id": request_id, "item_order": 0})
    urls = [
        f"{base}/v1/snapshots/{snapshot_id}?{query}",
        f"{base}/v1/snapshots/{snapshot_id}/cells/pdm:slot:fixture:preferences:music/evidence?{query}",
        f"{base}/v1/snapshots/{snapshot_id}/cells/pdm:slot:fixture:preferences:music/lineage?"
        + urlencode({"request_id": request_id, "item_order": 0, "evidence_id": "E3"}),
    ]
    if any(_request(url, token=token)[0] != 404 for url in urls):
        raise RuntimeError("an old M8 snapshot, evidence, or lineage handle remained readable")


def _assert_m8_tenant_isolation(base: str, database_url: str, token: str, tenant_id: str,
                                snapshot_id: str) -> None:
    urls = [
        f"{base}/v1/snapshots/{snapshot_id}?" + urlencode({"request_id": REQUEST_ID_M8_I2, "item_order": 0}),
        f"{base}/v1/snapshots/{snapshot_id}/cells/pdm:slot:fixture:preferences:music/evidence?"
        + urlencode({"request_id": REQUEST_ID_M8_I2, "item_order": 0}),
        f"{base}/v1/snapshots/{snapshot_id}/cells/pdm:slot:fixture:preferences:music/lineage?"
        + urlencode({"request_id": REQUEST_ID_M8_I2, "item_order": 0, "evidence_id": "E3"}),
    ]
    for url in urls:
        status, _, headers = _request_with_headers(url, token=token)
        cache_control = next((value for key, value in headers.items() if key.lower() == "cache-control"), "")
        if status != 404 or "no-store" not in cache_control.lower():
            raise RuntimeError("foreign tenant received data or a cacheable E18/E35 response")
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        repository = PostgresRepository(engine)
        if (repository.get_request(tenant_id, REQUEST_ID_M8) is not None
                or repository.get_request(tenant_id, REQUEST_ID_M8_I2) is not None):
            raise RuntimeError("foreign tenant repository read crossed the tenant boundary")
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant_id})
            visible = connection.execute(text(
                "SELECT count(*) FROM eidos_import_requests WHERE request_id=ANY(:requests)"
            ), {"requests": [REQUEST_ID_M8, REQUEST_ID_M8_I2]}).scalar_one()
            if visible != 0:
                raise RuntimeError("PostgreSQL row-level security exposed another tenant's requests")
    finally:
        engine.dispose()


def _assert_m2_mixed_state(database_url: str, tenant_id: str, request_id: str,
                           invalid_source_id: str, selected_request_id: str | None) -> dict:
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
        expected_aliases = () if selected_request_id is None else ((
            selected_request_id, 0,
            repository.get_request_import(tenant_id, selected_request_id, 0)["import"]["import_id"],
        ),)
        if ((selection is None and bool(expected_aliases))
                or (selection is not None and selection.aliases != expected_aliases)):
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
            "selection_generation": None if selection is None else selection.generation,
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
    parser.add_argument("--scenario", choices=("v0.1", "v0.2", "m8"), default="v0.1")
    args = parser.parse_args(argv)
    tenant_id = TENANT_ID_M8 if args.scenario == "m8" else (TENANT_ID_V02 if args.scenario == "v0.2" else TENANT_ID)
    request_id = REQUEST_ID_M8 if args.scenario == "m8" else (REQUEST_ID_V02 if args.scenario == "v0.2" else REQUEST_ID)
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
    m8_state: dict | None = None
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
        if args.scenario in {"v0.2", "m8"}:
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
                invalid_source_id, request_id if args.scenario == "v0.2" else None,
            )
        if args.scenario == "m8":
            full_copy = _json_output([
                uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                "--action", "prepare", "--tenant-id", tenant_id,
                "--request-id", REQUEST_ID_M8_FULL_COPY, "--import-intent", "import-retry",
                "--input", str(FIXTURE),
            ], runtime_env)
            full_copy_result = _json_output([
                uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                "--action", "process", "--tenant-id", tenant_id,
                "--request-id", REQUEST_ID_M8_FULL_COPY, "--import-intent", "import-retry",
                "--input", str(FIXTURE),
            ], runtime_env)
            partial_prepared = _json_output([
                uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                "--action", "prepare", "--tenant-id", tenant_id,
                "--request-id", REQUEST_ID_M8_I2, "--input", str(OVERLAP_FIXTURE),
            ], runtime_env)
            partial_processed = _json_output([
                uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                "--action", "process", "--tenant-id", tenant_id,
                "--request-id", REQUEST_ID_M8_I2, "--input", str(OVERLAP_FIXTURE),
            ], runtime_env)
            partial_replay = _json_output([
                uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                "--action", "process", "--tenant-id", tenant_id,
                "--request-id", REQUEST_ID_M8_I2, "--input", str(OVERLAP_FIXTURE),
            ], runtime_env)
            partial_summary = _json_output([
                uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                "--action", "read", "--tenant-id", tenant_id, "--request-id", REQUEST_ID_M8_I2,
            ], runtime_env)
            if (full_copy.get("status") != "received" or full_copy_result.get("status") != "completed"
                    or partial_prepared.get("status") != "received"
                    or partial_processed.get("status") != "completed"
                    or partial_replay.get("status") != "completed" or not partial_replay.get("replayed")
                    or partial_summary.get("request", {}).get("status") != "completed"
                    or len(partial_summary.get("items", [])) != 1
                    or partial_summary["items"][0].get("source_revision") != "2"
                    or partial_summary["items"][0].get("item_status") != "accepted"):
                raise RuntimeError("M8 full/partial import or exact replay did not reach the pinned state")
            full_copy_item = _json_output([
                uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                "--action", "read", "--tenant-id", tenant_id,
                "--request-id", REQUEST_ID_M8_FULL_COPY,
            ], runtime_env)["items"][0]
            if full_copy_item.get("import_id") == canonical_import_id:
                raise RuntimeError("distinct-intent identical full export reused the canonical import ID")
            for selected_request in (REQUEST_ID_M8_FULL_COPY, REQUEST_ID_M8_I2):
                _json_output([
                    uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                    "--action", "project", "--tenant-id", tenant_id,
                    "--request-id", selected_request, "--item-order", "0",
                    "--start-date", "2026-01-01", "--end-date", "2026-01-02", "--timezone", "UTC",
                ], runtime_env)
            m8_state = {
                "generation": None,
                "aliases": [],
                "stored_snapshot_id": None,
                "i2_source_revision": partial_summary["items"][0]["source_revision"],
                "i2_source_sha256": partial_summary["items"][0]["source_sha256"],
                "i2_import_id": partial_summary["items"][0]["import_id"],
                "full_copy_import_id": full_copy_item["import_id"],
                "full_copy_source_revision": full_copy_item["source_revision"],
            }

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
        principals = {token: tenant_id}
        foreign_token = None
        foreign_tenant_id = None
        if args.scenario == "m8":
            foreign_token = secrets.token_urlsafe(32)
            foreign_tenant_id = f"m8-foreign-{secrets.token_hex(8)}"
            principals[foreign_token] = foreign_tenant_id
        runtime_env["EIDOS_API_PRINCIPALS_JSON"] = json.dumps(principals, separators=(",", ":"))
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
        single_item_snapshot_id = projected["stored_snapshot_id"]
        single_item_summary = projected["summary"]
        if single_item_summary.get("unknown_time_observation_count") != 1 or not single_item_summary.get("cell_states"):
            raise RuntimeError("API snapshot did not preserve active and unknown-time fixture results")

        if args.scenario == "m8":
            db_url = values["EIDOS_DATABASE_URL"]
            _, full_duplicate_snapshot = _project_active_aliases(
                db_url, tenant_id, [request_id, REQUEST_ID_M8_FULL_COPY]
            )
            if ((full_duplicate_snapshot.observation_count, full_duplicate_snapshot.membership_count,
                    full_duplicate_snapshot.unassigned_count) != (5, 4, 1)
                    or full_duplicate_snapshot.snapshot.unknown_time_observation_count != 1):
                raise RuntimeError("distinct-intent identical full export inflated stored PDM aggregation")
            combined_selection, combined_snapshot = _project_active_aliases(
                db_url, tenant_id, [request_id, REQUEST_ID_M8_I2]
            )
            cells = {cell.slot_id: cell for cell in combined_snapshot.snapshot.cell_states}
            if ((combined_snapshot.observation_count, combined_snapshot.membership_count,
                    combined_snapshot.unassigned_count) != (5, 4, 1)
                    or combined_snapshot.snapshot.unknown_time_observation_count != 1
                    or cells.get("pdm:slot:fixture:preferences:music") is None
                    or cells["pdm:slot:fixture:preferences:music"].frequency != 2.0
                    or cells["pdm:slot:fixture:preferences:music"].brightness != 0.6667
                    or cells["pdm:slot:fixture:goals_aspirations:career:data-engineering"].frequency != 1.0
                    or cells["pdm:slot:fixture:goals_aspirations:career:data-engineering"].brightness != 0.5):
                raise RuntimeError("M8 I1/I2 active projection did not match the fixed A/B/unknown-time gold")
            m8_database = _m8_database_state(
                db_url, tenant_id, combined_snapshot.stored_snapshot_id, [request_id, REQUEST_ID_M8_I2]
            )
            owner_request, owner_revision = _m8_evidence_owner(
                db_url, tenant_id, combined_snapshot.stored_snapshot_id
            )
            selection_generation = combined_selection.generation
            selected_import_id = canonical_import_id
            m8_state.update({
                "generation": combined_selection.generation,
                "aliases": [
                    {"request_id": alias[0], "item_order": alias[1], "import_id": alias[2]}
                    for alias in combined_snapshot.aliases
                ],
                "stored_snapshot_id": combined_snapshot.stored_snapshot_id,
                "map_version": combined_snapshot.snapshot.map_version,
                "crosswalk_version": combined_snapshot.snapshot.crosswalk_version,
                "geometry_version": combined_snapshot.snapshot.geometry_version,
                "observation_count": combined_snapshot.observation_count,
                "membership_count": combined_snapshot.membership_count,
                "unassigned_count": combined_snapshot.unassigned_count,
                "unknown_time_observation_count": combined_snapshot.snapshot.unknown_time_observation_count,
                "cells": [
                    {"slot_id": cell.slot_id, "frequency": cell.frequency, "brightness": cell.brightness,
                     "observation_ids": list(cell.observation_ids)}
                    for cell in combined_snapshot.snapshot.cell_states
                ],
                "database": m8_database,
                "e3_owner_request_id": owner_request,
                "e3_owner_revision": owner_revision,
            })
            if (m8_database["generation"] != combined_selection.generation
                    or len(m8_database["aliases"]) != 2
                    or len(m8_database["cells"]) != 2
                    or len(m8_database["e3_import_refs"]) != 2):
                raise RuntimeError("M8 database aliases/cells/revisions differ from the active projection")
            stale_single_status, _ = _request(
                f"{base}/v1/snapshots/{single_item_snapshot_id}?" + urlencode({
                    "request_id": request_id, "item_order": 0,
                }), token=token,
            )
            if stale_single_status != 404:
                raise RuntimeError("single-item API snapshot remained current after active alias selection changed")
            if foreign_token is None or foreign_tenant_id is None:
                raise RuntimeError("M8 foreign tenant principal was not initialized")
            _assert_m8_tenant_isolation(
                base, db_url, foreign_token, foreign_tenant_id, combined_snapshot.stored_snapshot_id
            )
            m8_combined_api = _assert_m8_api_snapshot(
                base, token, combined_snapshot.stored_snapshot_id,
                generation=combined_selection.generation, unknown_count=1,
                active_cell_count=2, include_career=True,
                evidence_request_id=owner_request, evidence_revision=owner_revision,
                unassigned_count=1,
            )
            snapshot_id = m8_state["stored_snapshot_id"]
            snapshot_status, summary = _request(
                f"{base}/v1/snapshots/{snapshot_id}?" + urlencode({"request_id": owner_request, "item_order": 0}),
                token=token,
            )
            if (snapshot_status != 200 or summary.get("stored_snapshot_id") != snapshot_id
                    or summary.get("map_version") != m8_state["map_version"]
                    or summary.get("crosswalk_version") != m8_state["crosswalk_version"]
                    or summary.get("geometry_version") != m8_state["geometry_version"]
                    or summary.get("unknown_time_observation_count") != 1
                    or summary.get("active_cell_count") != 2
                    or "exact_text" in json.dumps(summary)):
                raise RuntimeError("E18 API did not read the raw-text-free combined M8 snapshot")
            evidence_request_id = owner_request
        else:
            snapshot_id = single_item_snapshot_id
            summary = single_item_summary

        snapshot_status, _ = _request(
            f"{base}/v1/snapshots/{snapshot_id}?" + urlencode({"request_id": request_id, "item_order": 0}), token=token)
        if snapshot_status != 200:
            raise RuntimeError("API snapshot read failed")
        slot_id = (
            "pdm:slot:fixture:preferences:music" if args.scenario == "m8"
            else summary["cell_states"][0]["slot_id"]
        )
        if args.scenario != "m8":
            evidence_request_id = request_id
        evidence_status, evidence = _request(
            f"{base}/v1/snapshots/{snapshot_id}/cells/{slot_id}/evidence?" + urlencode({"request_id": evidence_request_id, "item_order": 0}), token=token)
        if evidence_status != 200 or evidence.get("status") != "observed" or not evidence.get("evidence"):
            raise RuntimeError("API exact cell evidence read failed")

        from eidos.ingestion import parse_document
        # The fixed M6 music-search endpoint intentionally pins source revision 1.
        # M8 verifies revision-2 E3 through the cell-evidence and lineage endpoints.
        evidence_fixture = FIXTURE
        provenance = parse_document(evidence_fixture.read_bytes()).provenance
        search_request_id = request_id
        search_query = urlencode({
            "request_id": search_request_id, "item_order": 0, "source_id": provenance.source_id,
            "source_revision": provenance.source_revision, "source_sha256": provenance.source_sha256_utf8,
        })
        search_status, search = _request(f"{base}/v1/evidence/music-preference?{search_query}", token=token)
        search_is_valid = (
            search_status == 200 and search.get("decision") == "supported"
            and bool(search.get("evidence")) and bool(search.get("unknown_time_evidence"))
        )
        if not search_is_valid:
            raise RuntimeError("API evidence search did not return the selected fixture's expected time-separated evidence")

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
        elif args.scenario == "m8":
            if [item.get("evidence_id") for item in evidence.get("evidence", [])] != (
                    ["E1", "E3"] if m8_state["e3_owner_revision"] == "1" else ["E3"]):
                raise RuntimeError("combined M8 E18 evidence did not match its persisted E3 owner alias")
            lineage_status, lineage = _request(
                f"{base}/v1/snapshots/{snapshot_id}/cells/{slot_id}/lineage?" + urlencode({
                    "request_id": m8_state["e3_owner_request_id"], "item_order": 0, "evidence_id": "E3",
                }), token=token)
            if (lineage_status != 200 or lineage.get("evidence", {}).get("evidence_id") != "E3"
                    or lineage.get("imported", {}).get("source_revision") != m8_state["e3_owner_revision"]
                    or lineage.get("pdm", {}).get("observation_source_revision") != m8_state["e3_owner_revision"]
                    or lineage.get("snapshot", {}).get("stored_snapshot_id") != snapshot_id
                    or m8_combined_api["evidence"]["evidence_id"] != "E3"):
                raise RuntimeError("M8 combined E3 lineage did not match its stored cell import owner")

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
        if args.scenario == "m8":
            print(f"M8 combined snapshot UI checkpoint: {base}/ui/")
            print(f"Bearer token file (mode 0600): {token_path}")
            print(f"Load stored snapshot {snapshot_id} using selected alias {m8_state['e3_owner_request_id']} item_order=0.")
            print("In the UI load the saved snapshot, verify A F2/.6667 and B F1/.5, unassigned E4=ambiguous, unknown-time E5=1, and assistant E6 absent; then request E3 evidence and lineage.")
            print("No single-item Project action produced this combined snapshot.")
            print("M8 combined/API/DB metadata (no token or raw text): " + json.dumps({
                "generation": m8_state["generation"], "aliases": m8_state["aliases"],
                "stored_snapshot_id": snapshot_id, "e3_owner_request_id": m8_state["e3_owner_request_id"],
                "e3_owner_revision": m8_state["e3_owner_revision"], "snapshot": m8_state,
                "api": m8_combined_api, "m2_mixed": m2_state,
            }, sort_keys=True))
            print("Complete the browser checkpoint, then type CONTINUE to test exclusion.", flush=True)
            if input().strip() != "CONTINUE":
                raise RuntimeError("M8 combined browser checkpoint was not continued")

            excluded_selection, excluded_snapshot = _project_active_aliases(
                values["EIDOS_DATABASE_URL"], tenant_id, [REQUEST_ID_M8_I2]
            )
            _assert_m8_snapshot_stale(base, token, snapshot_id, REQUEST_ID_M8_I2)
            i1_unselected_status, i1_unselected = _request(
                f"{base}/v1/requests/{request_id}/items/0/status", token=token
            )
            if (i1_unselected_status != 200 or i1_unselected.get("selected")
                    or i1_unselected.get("selection_generation") != excluded_selection.generation):
                raise RuntimeError("excluding I1 did not stale its selection handles")
            excluded_db = _m8_database_state(
                values["EIDOS_DATABASE_URL"], tenant_id, excluded_snapshot.stored_snapshot_id,
                [REQUEST_ID_M8_I2], expected_e3_revisions={"2"},
            )
            if (len(excluded_db["aliases"]) != 1 or len(excluded_db["cells"]) != 1
                    or excluded_db["cells"][0]["frequency"] != 1.0
                    or excluded_db["cells"][0]["brightness"] != 0.5
                    or excluded_snapshot.snapshot.unknown_time_observation_count != 0):
                raise RuntimeError("I2-only PostgreSQL projection did not match A F1/.5, B inactive, unknown 0")
            excluded_api = _assert_m8_api_snapshot(
                base, token, excluded_snapshot.stored_snapshot_id,
                generation=excluded_selection.generation, unknown_count=0,
                unassigned_count=0, active_cell_count=1, include_career=False,
            )
            print(f"M8 excluded-I1 UI checkpoint: {base}/ui/; load {excluded_snapshot.stored_snapshot_id} with request_id={REQUEST_ID_M8_I2}.")
            print("Verify I2-only A F1/.5, B inactive, unassigned 0, unknown 0, E6 absent, and E3 evidence/lineage.")
            print("Metadata (no token or raw text): " + json.dumps({
                "generation": excluded_selection.generation, "snapshot": excluded_snapshot.stored_snapshot_id,
                "database": excluded_db, "api": excluded_api,
                "stale_combined_snapshot_id": snapshot_id,
            }, sort_keys=True))
            print("Complete the browser checkpoint, then type CONTINUE to reinclude I1.", flush=True)
            if input().strip() != "CONTINUE":
                raise RuntimeError("M8 excluded-I1 browser checkpoint was not continued")

            reincluded_selection, reincluded_snapshot = _project_active_aliases(
                values["EIDOS_DATABASE_URL"], tenant_id, [request_id, REQUEST_ID_M8_I2]
            )
            _assert_m8_snapshot_stale(base, token, excluded_snapshot.stored_snapshot_id, REQUEST_ID_M8_I2)
            reincluded_owner, reincluded_revision = _m8_evidence_owner(
                values["EIDOS_DATABASE_URL"], tenant_id, reincluded_snapshot.stored_snapshot_id
            )
            reincluded_db = _m8_database_state(
                values["EIDOS_DATABASE_URL"], tenant_id, reincluded_snapshot.stored_snapshot_id,
                [request_id, REQUEST_ID_M8_I2],
            )
            reincluded_api = _assert_m8_api_snapshot(
                base, token, reincluded_snapshot.stored_snapshot_id,
                generation=reincluded_selection.generation, unknown_count=1,
                unassigned_count=1, active_cell_count=2, include_career=True,
                evidence_request_id=reincluded_owner, evidence_revision=reincluded_revision,
            )
            print(f"M8 reinclude-I1 UI checkpoint: {base}/ui/; load {reincluded_snapshot.stored_snapshot_id} with request_id={reincluded_owner}.")
            print("Verify the re-included combined A F2/.6667 and B F1/.5 snapshot, E4=ambiguous, E5 unknown-time=1, and E6 absent.")
            print("Metadata (no token or raw text): " + json.dumps({
                "generation": reincluded_selection.generation, "aliases": reincluded_db["aliases"],
                "snapshot": reincluded_snapshot.stored_snapshot_id, "database": reincluded_db,
                "api": reincluded_api, "e3_owner_revision": reincluded_revision,
            }, sort_keys=True))
            print("Complete the browser checkpoint, then type CONTINUE to delete the I1 request.", flush=True)
            if input().strip() != "CONTINUE":
                raise RuntimeError("M8 reinclude browser checkpoint was not continued")

            i1_delete = _json_output([
                uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                "--action", "delete", "--tenant-id", tenant_id, "--request-id", request_id,
            ], runtime_env)
            if not i1_delete.get("succeeded"):
                raise RuntimeError("M8 I1 request deletion did not succeed")
            _assert_m8_snapshot_stale(base, token, reincluded_snapshot.stored_snapshot_id, REQUEST_ID_M8_I2)
            i1_deleted_status, _ = _request(
                f"{base}/v1/requests/{request_id}/items/0/status", token=token
            )
            if i1_deleted_status != 404:
                raise RuntimeError("deleted I1 request status remained readable")
            final_i2_selection, final_i2_snapshot = _project_active_aliases(
                values["EIDOS_DATABASE_URL"], tenant_id, [REQUEST_ID_M8_I2]
            )
            final_i2_db = _m8_database_state(
                values["EIDOS_DATABASE_URL"], tenant_id, final_i2_snapshot.stored_snapshot_id,
                [REQUEST_ID_M8_I2], expected_e3_revisions={"2"},
            )
            final_i2_api = _assert_m8_api_snapshot(
                base, token, final_i2_snapshot.stored_snapshot_id,
                generation=final_i2_selection.generation, unknown_count=0,
                unassigned_count=0, active_cell_count=1, include_career=False,
            )
            print(f"M8 deleted-I1 UI checkpoint: {base}/ui/; load {final_i2_snapshot.stored_snapshot_id} with request_id={REQUEST_ID_M8_I2}.")
            print("Verify I2-only A F1/.5, B inactive, unassigned 0, unknown 0, E6 absent, and its E3 evidence/lineage.")
            print("Metadata (no token or raw text): " + json.dumps({
                "generation": final_i2_selection.generation, "snapshot": final_i2_snapshot.stored_snapshot_id,
                "database": final_i2_db, "api": final_i2_api,
                "stale_reincluded_snapshot_id": reincluded_snapshot.stored_snapshot_id,
            }, sort_keys=True))
            print("Complete the browser checkpoint, then type CONTINUE to delete the final I2 source.", flush=True)
            if input().strip() != "CONTINUE":
                raise RuntimeError("M8 deleted-I1 browser checkpoint was not continued")

            i2_source_delete = _json_output([
                uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                "--action", "source-delete", "--tenant-id", tenant_id,
                "--source-id", provenance.source_id, "--source-revision", "2",
            ], runtime_env)
            if not i2_source_delete.get("deleted"):
                raise RuntimeError("M8 final I2 source deletion did not succeed")
            _assert_m8_snapshot_stale(base, token, final_i2_snapshot.stored_snapshot_id, REQUEST_ID_M8_I2)
            final_status, _ = _request(
                f"{base}/v1/requests/{REQUEST_ID_M8_I2}/items/0/status", token=token
            )
            engine = create_engine(values["EIDOS_DATABASE_URL"], pool_pre_ping=True)
            try:
                selection = PostgresRepository(engine).get_active_import_selection(tenant_id)
            finally:
                engine.dispose()
            if final_status != 404 or (selection is not None and selection.aliases):
                raise RuntimeError("deleting final I2 did not stale handles and leave an empty active selection")
            final_empty_id = final_i2_snapshot.stored_snapshot_id
            print(f"M8 final-empty UI checkpoint: {base}/ui/; old snapshot {final_empty_id} must be unavailable.")
            print(f"Use request_id={REQUEST_ID_M8_I2} and attempt to load the old snapshot; the UI should report unavailable.")
            print("Then type CONTINUE for the guarded reset.", flush=True)
            if input().strip() != "CONTINUE":
                raise RuntimeError("M8 final-empty browser checkpoint was not continued")

            changed_path = _make_changed_body_input(Path(m2_workspace.name))
            changed_request = "m8-local-smoke-same-revision-conflict"
            changed_prepared = _json_output([
                uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                "--action", "prepare", "--tenant-id", tenant_id,
                "--request-id", changed_request, "--input", str(changed_path),
            ], runtime_env)
            changed_processed = _json_output([
                uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                "--action", "process", "--tenant-id", tenant_id,
                "--request-id", changed_request, "--input", str(changed_path),
            ], runtime_env)
            changed_summary = _json_output([
                uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
                "--action", "read", "--tenant-id", tenant_id, "--request-id", changed_request,
            ], runtime_env)
            if (changed_prepared.get("status") != "received"
                    or changed_processed.get("status") != "quarantined"
                    or changed_summary.get("request", {}).get("status") != "quarantined"
                    or changed_summary.get("items", [{}])[0].get("source_revision") != "1"
                    or changed_summary.get("items", [{}])[0].get("item_status") != "quarantined"
                    or changed_summary.get("items", [{}])[0].get("quarantine_reason")
                    != "conflicting source identity digest"):
                raise RuntimeError("M8 same-revision changed-body input was not quarantined fail-closed")
        else:
            print(f"Headless browser checkpoint pending CTO verification: {base}/ui/")
            print(f"Bearer token file (mode 0600): {token_path}")
            print(f"Use request_id={request_id}; item_order=0; dates=2026-01-01..2026-01-03 UTC.")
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
        phase_label = "M8 cumulative" if args.scenario == "m8" else f"M7 {args.scenario}"
        print(f"{phase_label} local phases passed: import/replay, API checks, deletion stale-ID checks, guarded reset. Browser verification is reported separately by CTO.")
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
        print(f"EIDOS local smoke failed ({type(error).__name__}): {error}", file=sys.stderr)
        raise SystemExit(1)
