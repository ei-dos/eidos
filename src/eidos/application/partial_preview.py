"""Read a provisional Moonphase from committed per-import projections only."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

from eidos.application.owner_local_rights import current_owner_local_operation_allowed
from eidos.application.source_policy import is_authorized_native_source
from eidos.moonphase.aggregate import aggregate_approved
from eidos.pdm.catalog_matching import (
    MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION,
    MULTILINGUAL_SELECTION_VERSION,
)
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION


def committed_partial_preview(repository, *, tenant_id, job, rights_manifest_bytes,
                              owner_local_rights_provider):
    """Return (snapshot, projected imports, accepted imports, generation), or None.

    No projection or selection is written. A final selection for this job ends
    the preview, and a changed selection or source grant fails closed.
    """
    checkpoint = job.checkpoint if isinstance(job.checkpoint, dict) else {}
    request_ids = checkpoint.get("item_request_ids")
    accepted = checkpoint.get("accepted_items")
    quarantined = checkpoint.get("quarantined_items")
    total = checkpoint.get("items_total")
    if (job.state != "completed" or checkpoint.get("phase") != "completed"
            or not isinstance(total, int) or isinstance(total, bool) or total < 1
            or not isinstance(request_ids, list) or len(request_ids) != total
            or any(not isinstance(value, str) or not value for value in request_ids)
            or len(set(request_ids)) != total
            or checkpoint.get("items_completed") != total
            or checkpoint.get("completed_item_orders") != list(range(total))
            or not isinstance(accepted, int) or isinstance(accepted, bool) or accepted < 1
            or not isinstance(quarantined, int) or isinstance(quarantined, bool)
            or quarantined < 0 or accepted + quarantined != total):
        return None
    selection = repository.get_active_import_selection(tenant_id)
    generation = selection.generation if selection is not None else 0
    aliases = []
    identities = []
    projections = []
    for request_id in request_ids:
        request = repository.get_request(tenant_id, request_id)
        items = request.get("items") if isinstance(request, dict) else None
        if not isinstance(items, list) or len(items) != 1 or items[0].get("item_order") != 0:
            raise LookupError("committed partial projection is unavailable")
        item = items[0]
        if item.get("item_status") == "quarantined":
            continue
        if (item.get("item_status") != "accepted"
                or request["request"]["status"] not in {"completed", "completed_with_errors"}):
            raise LookupError("committed partial projection is unavailable")
        source_identity = tuple(item.get(key) for key in (
            "source_id", "source_revision", "source_sha256", "source_locator",
        ))
        import_id = item.get("import_id")
        if (not all(isinstance(value, str) and value for value in source_identity)
                or not isinstance(import_id, (str, UUID))):
            raise LookupError("committed partial projection is unavailable")
        try:
            identity = (*source_identity, str(UUID(str(import_id))))
        except ValueError as exc:
            raise LookupError("committed partial projection is unavailable") from exc
        aliases.append((request_id, 0))
        identities.append((request_id, identity))
    if len(aliases) != accepted:
        raise LookupError("committed partial projection is unavailable")
    candidate_aliases = {(request_id, order, identity[4])
                         for (request_id, order), (_, identity) in zip(aliases, identities)}
    if selection is not None and {
            (request_id, order, str(import_id)) for request_id, order, import_id in selection.aliases
    } == candidate_aliases:
        return None  # The complete selection is already published.

    def current() -> bool:
        observed = repository.get_active_import_selection(tenant_id)
        if (observed.generation if observed is not None else 0) != generation:
            return False
        for request_id, identity in identities:
            request = repository.get_request(tenant_id, request_id)
            items = request.get("items") if isinstance(request, dict) else None
            item = items[0] if isinstance(items, list) and len(items) == 1 else None
            if (item is None or item.get("item_status") != "accepted"
                    or (*tuple(item.get(key) for key in (
                        "source_id", "source_revision", "source_sha256", "source_locator",
                    )), str(item.get("import_id"))) != identity):
                return False
            source_id, _revision, digest, locator, _import_id = identity
            synthetic = is_authorized_native_source(
                rights_manifest_bytes, {"source_sha256": digest, "source_locator": locator},
            )
            if not synthetic and not all(current_owner_local_operation_allowed(
                    owner_local_rights_provider, tenant_id=tenant_id, source_id=source_id,
                    source_sha256=digest, operation=operation, request_id=request_id,
                    source_locator=locator,
            ) for operation in ("read", "project")):
                return False
        return True

    if not current():
        raise LookupError("committed partial projection is unavailable")
    for _request_id, identity in identities:
        projection = repository.get_pdm_projection(
            tenant_id, UUID(identity[4]), map_version=APPROVED_MAP_VERSION,
            crosswalk_version=MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION,
        )
        if projection is not None:
            projections.append(projection)
    if not current():
        raise LookupError("committed partial projection is unavailable")
    if not projections:
        return None
    observations = tuple(item for projection in projections for item in projection.observations)
    dates = [datetime.fromisoformat(item.source_time_utc.replace("Z", "+00:00")).astimezone(timezone.utc)
             for item in observations if item.source_time_utc]
    if not dates:
        return None
    snapshot = aggregate_approved(
        observations,
        (item for projection in projections for item in projection.memberships),
        (item for projection in projections for item in projection.unassigned),
        selection_version=MULTILINGUAL_SELECTION_VERSION,
        crosswalk_version=MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION,
        start_utc=min(dates), end_utc=max(dates) + timedelta(microseconds=1), timezone_name="UTC",
    )
    if not current():
        raise LookupError("committed partial projection is unavailable")
    return snapshot, len(projections), accepted, generation
