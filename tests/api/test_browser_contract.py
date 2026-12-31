"""Regression for shared browser access and selective, identity-free presentation."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from eidos.api.auth import browser_read_allowed
from eidos.api.dependencies import selected_request_item, _snapshot_summary
from eidos.api.moonphase_presenter import visible_current_response
from eidos.moonphase import Snapshot


@pytest.mark.parametrize(("method", "path", "pilot", "demo"), [
    ("GET", "/v1/evidence/options", True, True),
    ("GET", "/v1/moonphase/current", True, True),
    ("GET", "/v1/moonphase/journey", True, True),
    ("GET", "/v1/moonphase/geometry", True, True),
    ("GET", "/v1/moonphase/directional-geometry", True, True),
    ("GET", "/v1/moonphase/current/directional", True, True),
    ("GET", "/v1/moonphase/current/animals/axis_1/detail", True, True),
    ("GET", "/v1/moonphase/current/cells/a/b/c", True, True),
    ("POST", "/v1/evidence/search", True, True),
    ("GET", "/v1/evidence/music-preference", False, True),
    ("GET", "/v1/requests/a/items/0", False, True),
    ("GET", "/v1/snapshots/snapshot-a", False, True),
    ("GET", "/v1/snapshots/snapshot-a/cells/slot-a/evidence", False, True),
    ("GET", "/v1/snapshots/snapshot-a/cells/slot-a/lineage", False, True),
    ("POST", "/v1/snapshots/project", False, False),  # separate same-origin gate
    ("POST", "/v1/moonphase/current", False, False),
    ("DELETE", "/v1/moonphase/current/cells/a", False, False),
    ("GET", "/v1/moonphase/current/animals/AXIS/detail", False, False),
    ("GET", "/v1/moonphase/current/animals/axis/detail/extra", False, False),
    ("GET", "/v1/moonphase/current/cells/", False, False),
    ("GET", "/v1/evidence/options/extra", False, False),
    ("GET", "/v1/requests/a/items/not-a-number", False, False),
    ("GET", "/v1/snapshots/snapshot-a/cells/slot-a/private", False, False),
    ("POST", "/v1/admin/pilot-users", False, False),
    ("GET", "/v1/unregistered", False, False),
])
def test_browser_read_contract_is_exact(method, path, pilot, demo):
    assert browser_read_allowed(method, path) is pilot
    assert browser_read_allowed(method, path, demo_session=True) is demo


def test_alias_lookup_does_not_cross_tenants_or_accept_wrong_import_identity():
    expected = {"item_order": 2, "import_id": "import-a", "item_status": "accepted"}
    calls = []

    def get_request(tenant_id, request_id):
        calls.append((tenant_id, request_id))
        if tenant_id != "a" or request_id != "request-a":
            return None
        return {"items": [None, {"item_order": 1, "import_id": "other"}, expected]}

    repository = SimpleNamespace(get_request=get_request)
    assert selected_request_item(repository, "a", "request-a", 2, "import-a") is expected
    assert selected_request_item(repository, "a", "request-a", 2, "other") is None
    assert selected_request_item(repository, "b", "request-a", 2, "import-a") is None
    assert selected_request_item(repository, "a", "other", 2, "import-a") is None
    assert selected_request_item(repository, "a", "request-a", 3, "import-a") is None
    assert calls == [
        ("a", "request-a"), ("a", "request-a"), ("b", "request-a"),
        ("a", "other"), ("a", "request-a"),
    ]


def test_visible_and_stored_snapshot_share_fields_but_not_storage_identity():
    snapshot = Snapshot(
        snapshot_id="private-snapshot-id", selection_version="selection", map_version="map",
        crosswalk_version="crosswalk", formula_version="formula", geometry_version="geometry",
        observation_rule_versions=(), start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 2, tzinfo=timezone.utc), timezone_name="UTC",
        cell_states=(), unassigned=(), unknown_time_observation_count=0,
    )
    stored = _snapshot_summary("private-storage-id", snapshot).model_dump()
    visible = visible_current_response(snapshot, 7, None).model_dump()
    assert stored.pop("stored_snapshot_id") == "private-storage-id"
    assert stored.pop("snapshot_id") == "private-snapshot-id"
    assert visible.pop("selection_generation") == 7
    assert visible.pop("profiles") == ()
    assert visible.pop("expression") is None
    assert visible == stored
