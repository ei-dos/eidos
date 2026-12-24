"""Current E92 loopback demo, using the exact approved synthetic source.

Requires the disposable DB to be migrated and the pinned Qwen snapshot to be
installed. No data from downloads or other users is read. Ctrl-C stops the API;
the caller can then reset the guarded DB.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import tempfile
from pathlib import Path
from uuid import uuid4

import uvicorn
from sqlalchemy import create_engine

from db_guard import read_env_file, validate_config
from e92_source import authored_control_export
from eidos.application import import_native_exports
from eidos.hlm.embedding import LocalQwenEmbedding
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.approved_bridge import APPROVED_MEANING_ID
from eidos.pdm.meaning_catalog import load_approved_catalog
from eidos.storage import PostgresRepository
from eidos.storage.meaning_vectors import sync_approved_meaning_vectors

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    values = read_env_file(ROOT / ".env")
    validate_config(values)
    snapshot = os.environ.get("EIDOS_QWEN_SNAPSHOT")
    if not snapshot:
        parser.error("EIDOS_QWEN_SNAPSHOT must point to the installed pinned local model.")
    if not (ROOT / "frontend/dist/index.html").is_file():
        parser.error("Build frontend assets first with npm run build.")
    payload, manifest = authored_control_export()
    tenant = f"e92-local-preview-{uuid4()}"
    request_id = f"e92-local-preview-{uuid4()}"
    engine = create_engine(values["EIDOS_DATABASE_URL"], pool_pre_ping=True)
    try:
        repository = PostgresRepository(engine)
        model = LocalQwenEmbedding(Path(snapshot))
        catalog = load_approved_catalog(ONTOLOGY_CATALOG_ROOT)
        # The existing full 10,800-vector catalog remains reusable; a fresh
        # bounded demo needs only the approved meaning, not another full rebuild.
        sync_approved_meaning_vectors(engine, catalog, model, meaning_ids=(APPROVED_MEANING_ID,))
        result = import_native_exports(
            [("e92-control-preference.json", payload)],
            export_namespace="eidos-authored-e92-local-v1", tenant_id=tenant,
            request_id=request_id, repository=repository,
            import_intent="eidos-v07-m5-control-preference",
        )
        if result.request.status != "completed":
            raise RuntimeError("approved synthetic demo import was not completed")
        repository.set_active_import_selection(tenant, [(request_id, 0)])
    finally:
        engine.dispose()
    # Do not keep the indexing model alive while the API loads its own local model.
    del model
    with tempfile.TemporaryDirectory(prefix="eidos-current-demo-") as directory:
        rights_path = Path(directory) / "rights.json"
        rights_path.write_bytes(manifest)
        token = secrets.token_urlsafe(32)
        os.environ.update({
            "EIDOS_DATABASE_URL": values["EIDOS_DATABASE_URL"],
            "EIDOS_API_PRINCIPALS_JSON": json.dumps({token: tenant}),
            "EIDOS_API_DEMO_SESSION_TOKEN": token,
            "EIDOS_API_DEMO_TENANT": tenant,
            "EIDOS_SYNTHETIC_RIGHTS_MANIFEST": str(rights_path),
        })
        print(f"Open http://127.0.0.1:{args.port}/ui/; select the synthetic conversation and 2026-01-06.", flush=True)
        uvicorn.run("eidos.api.app:app", host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
