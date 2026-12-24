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
