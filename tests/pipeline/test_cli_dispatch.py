"""CLI adapter delegates to the shared native service without requiring a DB."""
from eidos import application
from eidos.cli import build_parser, execute_action
from eidos.storage.repository import RequestResult


def test_native_import_uses_default_intent_and_common_service(monkeypatch):
    calls = []
    def capture(exports, **kwargs):
        calls.append((list(exports), kwargs))
        return application.NativeImportResult(
            request=RequestResult("req", "fingerprint", "completed", False),
            outcomes=(), native_outcomes=(),
        )
    monkeypatch.setattr(application, "import_native_exports", capture)
    parser = build_parser()
    args = parser.parse_args(["--action", "native-import", "--tenant-id", "synthetic-tenant",
                              "--request-id", "req", "--export-namespace", "synthetic"])
    repository = object()
    result = execute_action(args, [b"synthetic"], repository, parser)
    assert result["request_status"] == "completed"
    assert calls == [([("cli-input-0000", b"synthetic")],
                      {"export_namespace":"synthetic", "tenant_id":"synthetic-tenant",
                       "request_id":"req", "repository":repository, "import_intent":"native-export"})]


def test_native_projection_uses_shared_runtime_and_service(monkeypatch):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from eidos import cli

    model, engine, repository = object(), object(), object()
    calls = []
    monkeypatch.setattr(cli, "load_projection_runtime", lambda: (model, b"synthetic-manifest"))
    monkeypatch.setattr(cli, "serialize_snapshot", lambda snapshot: {"found": True})
    def project(repo, **kwargs):
        calls.append((repo, kwargs))
        return SimpleNamespace(stored_snapshot_id="snapshot", replayed=False, snapshot=object())
    monkeypatch.setattr(application, "project_selected_native", project)
    parser = build_parser()
    args = parser.parse_args(["--action", "project-native", "--tenant-id", "tenant",
        "--conversation-choice", "1", "--selection-generation", "2",
        "--start-date", "2026-01-06", "--end-date", "2026-01-06", "--timezone", "UTC"])
    result = execute_action(args, [], repository, parser, engine=engine)
    assert result == {"stored_snapshot_id": "snapshot", "replayed": False, "found": True}
    assert calls == [(repository, {"tenant_id":"tenant", "conversation_choice":1, "selection_generation":2,
        "start_utc":datetime(2026,1,6,tzinfo=timezone.utc), "end_utc":datetime(2026,1,7,tzinfo=timezone.utc),
        "timezone_name":"UTC", "embedding":model, "meaning_vector_engine":engine,
        "rights_manifest_bytes":b"synthetic-manifest"})]


def test_current_dataset_cannot_use_historical_projection():
    from datetime import date
    from types import SimpleNamespace
    import pytest
    from eidos.application.diagnostics.projection import project_stored_pdm_request
    from eidos.storage.evidence import StoredProjectionUnavailable
    item = {"item_order": 0, "native_disposition":"accepted", "source_sha256":application.E92_SOURCE_SHA256}
    repo = SimpleNamespace(get_request=lambda *a: {"request":{"status":"completed"}, "items":[item]},
        get_request_import=lambda *a: {"import":{"source_sha256":"different-stored-digest"}})
    with pytest.raises(StoredProjectionUnavailable, match="current native selection"):
        project_stored_pdm_request(repo, tenant_id="tenant", request_id="request", item_order=0,
            start_date=date(2026,1,6), end_date=date(2026,1,6), timezone_name="UTC")
