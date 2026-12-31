from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timezone
from hashlib import sha256
from uuid import uuid4

from eidos.pdm.approved_bridge import BRIDGE_CROSSWALK_VERSION
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION
from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION
from eidos.storage.repositories import snapshot_lineage


class _Result:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def mappings(self):
        return self

    def all(self):
        return self.rows

    def one_or_none(self):
        return self.rows[0] if len(self.rows) == 1 else None


class _Connection:
    def __init__(self, snapshot, rows):
        self.snapshot = snapshot
        self.rows = rows
        self.statements = []
        self.lineage_sql = None
        self.lineage_params = None

    def execute(self, statement, params=None):
        sql = str(statement)
        self.statements.append(sql)
        if "SELECT stored_snapshot_id,content_snapshot_id" in sql:
            return _Result([self.snapshot])
        if "WITH targets AS (SELECT * FROM unnest(" in sql:
            params = params or {}
            rows = []
            # Model the current bulk SQL's parallel arrays, including the alias
            # identity, instead of the removed per-index target placeholders.
            targets = zip(
                params["indices"], params["requests"], params["orders"],
                params["imports"], params["slots"], params["evidence"],
                params["observations"], strict=True,
            )
            for index, request, order, import_id, slot, evidence, observation in targets:
                for row in self.rows:
                    if (
                        row["request_id"] == request
                        and row["item_order"] == order
                        and row["import_id"] == import_id
                        and row["evidence_id"] == evidence
                        and row["membership_slot_id"] == slot
                        and (observation is None or row["observation_id"] == observation)
                    ):
                        rows.append({"target_index": index, **row})
            return _Result(rows)
        if "FROM eidos_pdm_import_observation_refs selected_alias" in sql:
            self.lineage_sql = sql
            self.lineage_params = params
            evidence_id = (params or {}).get("evidence_id")
            observation_id = (params or {}).get("observation_id")
            rows = [
                row for row in self.rows
                if (evidence_id is None or row["evidence_id"] == evidence_id)
                and (observation_id is None or row["observation_id"] == observation_id)
            ]
            return _Result(rows)
        return _Result()


class _Engine:
    def __init__(self, connection):
        self.connection = connection

    def begin(self):
        return nullcontext(self.connection)


def _lineage_row(
    import_id, observation_id, digest, at, *,
    slot_id="pdm:slot:fixture:preferences:music", evidence_id="duplicate-evidence",
):
    source_id = "synthetic:journey-lineage"
    source_revision = "1"
    source_sha = "a" * 64
    identity_sha = "b" * 64
    text_digest = sha256(b"x").hexdigest()
    return {
        "request_id": "journey-request", "request_status": "completed", "item_order": 0,
        "item_import_id": import_id, "item_intent": "journey-intent",
        "item_source_id": source_id, "item_source_revision": source_revision,
        "item_source_sha256": source_sha, "item_identity_sha256": identity_sha,
        "item_source_locator": "synthetic/export.json#/0", "item_contract_version": "contract-v1",
        "item_parser_version": "parser-v1", "import_id": import_id, "import_status": "accepted",
        "import_intent": "journey-intent", "source_kind": "synthetic_fixture",
        "source_id": source_id, "source_revision": source_revision, "source_sha256": source_sha,
        "identity_sha256": identity_sha, "contract_version": "contract-v1", "parser_version": "parser-v1",
        "observation_id": observation_id, "alias_evidence_id": evidence_id,
        "source_message_locator": "message/0", "hlm_resolution_id": None,
        "observation_version": "journey-observation-v1", "observation_type": "direct_user",
        "observation_source_id": source_id, "observation_source_revision": source_revision,
        "observation_message_id": "message-1", "observation_part_id": "part-1",
        "observation_role": "user", "observation_start": 0, "observation_end": 1,
        "observation_digest": text_digest, "observation_time_state": "known",
        "observation_time_original": "2026-01-01T00:00:00Z", "observation_time_zone": "UTC",
        "observation_time_utc": at, "hlm_catalog_version": None, "hlm_resolver_version": None,
        "hlm_decision": None, "hlm_concept_id": None, "hlm_candidate_ids": None,
        "hlm_reason_code": None, "membership_slot_id": slot_id,
        "map_version": APPROVED_MAP_VERSION, "crosswalk_version": BRIDGE_CROSSWALK_VERSION,
        "membership_reason": "fixture_direct_support", "weight": 1.0, "cosine_similarity": None,
        "model_revision": None, "embedding_version": None, "rule_sha256": None,
        "evidence_id": evidence_id, "evidence_message_id": "message-1", "evidence_role": "user",
        "evidence_part_id": "part-1", "start_offset": 0, "end_offset": 1,
        "exact_text": "x", "text_sha256": text_digest, "message_source_id": "message-1",
        "message_order": 0, "message_role": "user", "locator": "message/0",
        "source_time_state": "known", "source_time_original": "2026-01-01T00:00:00Z",
        "source_time_zone": "UTC", "source_time_utc": at, "part_id": "part-1",
        "part_type": "text", "text_content": "x", "stored_snapshot_id": "stored-snapshot",
        "content_snapshot_id": "content-snapshot", "active_selection_generation": 4,
        "selection_version": "selection-v4", "observation_rule_versions": ("journey-observation-v1",),
        "snapshot_map_version": APPROVED_MAP_VERSION,
        "snapshot_crosswalk_version": BRIDGE_CROSSWALK_VERSION,
        "formula_version": "journey-formula-v1", "geometry_version": APPROVED_GEOMETRY_VERSION,
    }


def test_snapshot_lineage_can_select_one_observation_when_evidence_id_is_duplicated(monkeypatch):
    tenant_id, request_id, slot_id = "journey-tenant", "journey-request", "pdm:slot:fixture:preferences:music"
    import_id = uuid4()
    at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    snapshot = {
        "stored_snapshot_id": "stored-snapshot", "content_snapshot_id": "content-snapshot",
        "active_selection_generation": 4, "selection_version": "selection-v4",
        "observation_rule_versions": ("journey-observation-v1",),
        "map_version": APPROVED_MAP_VERSION, "crosswalk_version": BRIDGE_CROSSWALK_VERSION,
        "formula_version": "journey-formula-v1", "geometry_version": APPROVED_GEOMETRY_VERSION,
    }
    rows = [
        _lineage_row(import_id, "observation-one", "", at),
        _lineage_row(import_id, "observation-two", "", at),
    ]
    connection = _Connection(snapshot, rows)
    repository = snapshot_lineage.SnapshotLineageRepository()
    repository._engine = _Engine(connection)
    monkeypatch.setattr(snapshot_lineage, "_lock_snapshot_request_aliases", lambda *_args: ([{
        "request_id": request_id, "item_order": 0, "import_id": import_id,
    }], import_id))
    monkeypatch.setattr(snapshot_lineage, "_snapshot_selection_is_current", lambda *_args: True)
    monkeypatch.setattr(snapshot_lineage, "_snapshot_native_rights_are_current", lambda *_args: True)
    monkeypatch.setattr(snapshot_lineage, "_snapshot_slots", lambda *_args: {slot_id: (0.0, 0.0, 0.0)})

    result = repository.get_snapshot_cell_lineage(
        tenant_id, "stored-snapshot", request_id, 0, slot_id, "duplicate-evidence",
        observation_id="observation-two",
    )

    assert result is not None
    assert result["pdm"]["observation_id"] == "observation-two"
    assert connection.lineage_params["observation_id"] == "observation-two"
    assert "selected_alias.observation_id=:observation_id" in connection.lineage_sql


def test_bulk_snapshot_lineage_matches_scalar_reads_with_bounded_sql_for_12_vs_120(monkeypatch):
    tenant_id, request_id, slot_prefix = "journey-tenant", "journey-request", "pdm:slot:fixture:item:"
    import_id = uuid4()
    at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    snapshot = {
        "stored_snapshot_id": "stored-snapshot", "content_snapshot_id": "content-snapshot",
        "active_selection_generation": 4, "selection_version": "selection-v4",
        "observation_rule_versions": ("journey-observation-v1",),
        "map_version": APPROVED_MAP_VERSION, "crosswalk_version": BRIDGE_CROSSWALK_VERSION,
        "formula_version": "journey-formula-v1", "geometry_version": APPROVED_GEOMETRY_VERSION,
    }
    monkeypatch.setattr(snapshot_lineage, "_set_tenant", lambda *_args: None)
    monkeypatch.setattr(snapshot_lineage, "_lock_snapshot_request_aliases", lambda *_args: ([{
        "request_id": request_id, "item_order": 0, "import_id": import_id,
    }], import_id))
    monkeypatch.setattr(snapshot_lineage, "_snapshot_selection_is_current", lambda *_args: True)
    monkeypatch.setattr(snapshot_lineage, "_snapshot_native_rights_are_current", lambda *_args: True)
    monkeypatch.setattr(snapshot_lineage, "_snapshot_slots", lambda _snapshot: {
        f"{slot_prefix}{index:03}": (0.0, 0.0, 0.0) for index in range(120)
    })

    counts = {}
    baseline_counts = {}
    for cell_count in (12, 120):
        targets = tuple(
            snapshot_lineage.SnapshotLineageTarget(
                f"{slot_prefix}{index:03}", f"evidence:{index:03}", f"observation:{index:03}"
            )
            for index in range(cell_count)
        )
        rows = [
            _lineage_row(
                import_id, target.observation_id, "", at,
                slot_id=target.slot_id, evidence_id=target.evidence_id,
            )
            for target in targets
        ]
        connection = _Connection(snapshot, rows)
        repository = snapshot_lineage.SnapshotLineageRepository()
        repository._engine = _Engine(connection)
        expected = tuple(
            repository.get_snapshot_cell_lineage(
                tenant_id, "stored-snapshot", request_id, 0,
                target.slot_id, target.evidence_id, observation_id=target.observation_id,
            )
            for target in targets
        )
        baseline_counts[cell_count] = len(connection.statements)
        connection.statements = []
        actual = repository.get_snapshot_cell_lineages(
            tenant_id, "stored-snapshot", request_id, 0, targets,
        )
        assert actual == expected
        counts[cell_count] = len(connection.statements)

    assert counts == {12: 2, 120: 2}
    assert baseline_counts == {12: 24, 120: 240}
