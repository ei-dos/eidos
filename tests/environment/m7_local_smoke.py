"""Run the guarded local M7 replay, API, browser-checkpoint, and reset path."""

from __future__ import annotations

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

from db import local_docker_environment
from db_guard import read_env_file, validate_config, validate_volume_labels


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/fixtures/m1_synthetic.json"
REQUEST_ID = "m7-local-smoke-synthetic"
TENANT_ID = "m7-local-smoke-tenant"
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


def main() -> int:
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
            "--action", "prepare", "--tenant-id", TENANT_ID, "--request-id", REQUEST_ID,
            "--input", str(FIXTURE),
        ], runtime_env)
        first = _json_output([
            uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
            "--action", "process", "--tenant-id", TENANT_ID, "--request-id", REQUEST_ID,
            "--input", str(FIXTURE),
        ], runtime_env)
        before_replay = _json_output([
            uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
            "--action", "read", "--tenant-id", TENANT_ID, "--request-id", REQUEST_ID,
        ], runtime_env)
        replay = _json_output([
            uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
            "--action", "process", "--tenant-id", TENANT_ID, "--request-id", REQUEST_ID,
            "--input", str(FIXTURE),
        ], runtime_env)
        if prepared.get("status") != "received" or first.get("status") != "completed" or replay.get("status") != "completed" or not replay.get("replayed"):
            raise RuntimeError("synthetic prepare/process replay did not reach stable completed state")
        if first.get("request_id") != replay.get("request_id") or first.get("fingerprint") != replay.get("fingerprint"):
            raise RuntimeError("same-ID replay changed request identity")
        after_replay = _json_output([
            uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
            "--action", "read", "--tenant-id", TENANT_ID, "--request-id", REQUEST_ID,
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

        stored_projection = _json_output([
            uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
            "--action", "project", "--tenant-id", TENANT_ID, "--request-id", REQUEST_ID,
            "--item-order", "0", "--start-date", "2026-01-01", "--end-date", "2026-01-03",
            "--timezone", "UTC",
        ], runtime_env)
        if (stored_projection.get("request_id") != REQUEST_ID
                or stored_projection.get("item_order") != 0
                or stored_projection.get("import_id") != items_after[0].get("import_id")
                or not stored_projection.get("stored_snapshot_id")
                or not stored_projection.get("content_snapshot_id")
                or stored_projection.get("observation_count", 0) < 1
                or stored_projection.get("membership_count", 0) < 1):
            raise RuntimeError("CLI projection did not persist a verifiable stored PDM/Moonphase result")

        _run([node, "frontend/build.mjs"], env=runtime_env)
        token = secrets.token_urlsafe(32)
        descriptor, token_file = tempfile.mkstemp(prefix="eidos-m7-token-")
        token_path = Path(token_file)
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as token_handle:
            token_handle.write(token)
        runtime_env["EIDOS_API_PRINCIPALS_JSON"] = json.dumps({token: TENANT_ID}, separators=(",", ":"))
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
            "request_id": REQUEST_ID, "item_order": 0, "start_date": "2026-01-01",
            "end_date": "2026-01-03", "timezone_name": "UTC",
        })
        replay_status, replayed_projection = _request(f"{base}/v1/snapshots/project", token=token, method="POST", body={
            "request_id": REQUEST_ID, "item_order": 0, "start_date": "2026-01-01",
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
            f"{base}/v1/snapshots/{snapshot_id}?" + urlencode({"request_id": REQUEST_ID, "item_order": 0}), token=token)
        if snapshot_status != 200:
            raise RuntimeError("API snapshot read failed")
        slot_id = summary["cell_states"][0]["slot_id"]
        evidence_status, evidence = _request(
            f"{base}/v1/snapshots/{snapshot_id}/cells/{slot_id}/evidence?" + urlencode({"request_id": REQUEST_ID, "item_order": 0}), token=token)
        if evidence_status != 200 or evidence.get("status") != "observed" or not evidence.get("evidence"):
            raise RuntimeError("API exact cell evidence read failed")

        from eidos.ingestion import parse_document
        provenance = parse_document(FIXTURE.read_bytes()).provenance
        search_query = urlencode({
            "request_id": REQUEST_ID, "item_order": 0, "source_id": provenance.source_id,
            "source_revision": provenance.source_revision, "source_sha256": provenance.source_sha256_utf8,
        })
        search_status, search = _request(f"{base}/v1/evidence/music-preference?{search_query}", token=token)
        if search_status != 200 or search.get("decision") != "supported" or not search.get("evidence") or not search.get("unknown_time_evidence"):
            raise RuntimeError("API evidence search did not return dated and unknown-time evidence")

        print(f"Headless browser checkpoint pending CTO verification: {base}/ui/")
        print(f"Bearer token file (mode 0600): {token_path}")
        print(f"Use request_id={REQUEST_ID}; item_order=0; dates=2026-01-01..2026-01-03 UTC.")
        print("CTO must run and record the actual headless project/search/evidence check. Enter CONTINUE only to resume teardown; this input is not browser evidence.", flush=True)
        if input().strip() != "CONTINUE":
            raise RuntimeError("smoke teardown was not continued after the browser checkpoint")

        cli_delete = _json_output([
            uv, "run", "--locked", "--no-sync", "python", "-m", "eidos",
            "--action", "delete", "--tenant-id", TENANT_ID, "--request-id", REQUEST_ID,
        ], runtime_env)
        if not cli_delete.get("succeeded"):
            raise RuntimeError("request deletion did not succeed")
        stale_urls = [
            f"{base}/v1/snapshots/{snapshot_id}?" + urlencode({"request_id": REQUEST_ID, "item_order": 0}),
            f"{base}/v1/snapshots/{snapshot_id}/cells/{slot_id}/evidence?" + urlencode({"request_id": REQUEST_ID, "item_order": 0}),
            f"{base}/v1/evidence/music-preference?{search_query}",
        ]
        if any(_request(url, token=token)[0] != 404 for url in stale_urls):
            raise RuntimeError("a deleted request left an old snapshot/evidence/search handle readable")
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
        _guard("reset", uv, os.environ.copy())
        reset_started = False
        _assert_reset(values)
        print("M7 local phases passed: import/replay, API checks, deletion stale-ID checks, guarded reset. Browser verification is reported separately by CTO.")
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


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"M7 local smoke failed ({type(error).__name__}): {error}", file=sys.stderr)
        raise SystemExit(1)
