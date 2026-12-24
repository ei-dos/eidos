"""Native import, request status and scoped source deletion."""
from __future__ import annotations

import base64
import binascii
from pathlib import Path as FilePath

from fastapi import Depends, FastAPI, HTTPException, Path
from starlette.responses import Response

from eidos import application
from eidos.api.auth import Principal, current_principal
from eidos.api.dependencies import _repository
from eidos.api.schemas import (
    NativeImportOutcomeResponse,
    NativeImportRequest,
    NativeImportResponse,
    RequestItemStatusResponse,
)
from eidos.storage import PostgresRepository


def register_import_routes(app: FastAPI) -> None:
    @app.get(
        "/v1/requests/{request_id}/items/{item_order}/status",
        response_model=RequestItemStatusResponse,
    )
    def read_request_item_status(
        request_id: str = Path(min_length=1, max_length=256),
        item_order: int = Path(ge=0),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> RequestItemStatusResponse:
        status = repository.get_request_item_status(
            principal.tenant_id, request_id, item_order
        )
        if status is None:
            raise HTTPException(404, "request item not found")
        return RequestItemStatusResponse(
            request_id=status.request_id,
            item_order=status.item_order,
            request_phase=status.request_phase,
            job_phase=status.job_phase,
            item_outcome=status.item_outcome,
            reason_code=status.reason_code,
            selected=status.selected,
            selection_generation=status.selection_generation,
            import_id=status.import_id,
            contract_version=status.contract_version,
            parser_version=status.parser_version,
        )

    @app.post("/v1/native/import", response_model=NativeImportResponse)
    def import_native_request(
        body: NativeImportRequest,
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> NativeImportResponse:
        filenames = [item.filename for item in body.files]
        normalized_filenames = [name.casefold() for name in filenames]
        if (any(FilePath(name).name != name or "/" in name or "\\" in name for name in filenames)
                or len(set(normalized_filenames)) != len(normalized_filenames)):
            raise HTTPException(422, "native import file names must be unique plain names")
        try:
            exports = tuple(
                (item.filename, base64.b64decode(item.content_base64, validate=True))
                for item in body.files
            )
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(422, "native import file encoding is invalid") from exc
        try:
            result = application.import_native_exports(
                exports,
                export_namespace=body.export_namespace,
                tenant_id=principal.tenant_id,
                request_id=body.request_id,
                repository=repository,
                import_intent=body.import_intent,
            )
        except ValueError as exc:
            raise HTTPException(422, "native import request is invalid") from exc
        return NativeImportResponse(
            request_id=result.request.request_id,
            request_status=result.request.status,
            replayed=result.request.replayed,
            fingerprint=result.request.fingerprint,
            outcomes=tuple(NativeImportOutcomeResponse(
                item_order=outcome.item_order,
                conversation_id=outcome.conversation_id,
                source_id=outcome.source_id,
                source_revision=outcome.source_revision,
                source_sha256=outcome.source_sha256,
                source_locator=outcome.source_locator,
                disposition=outcome.disposition,
                item_outcome=outcome.item_outcome,
                reason_code=outcome.reason_code,
            ) for outcome in result.outcomes),
        )

    @app.delete(
        "/v1/requests/{request_id}/items/{item_order}",
        status_code=204,
    )
    def delete_request_item(
        request_id: str = Path(min_length=1, max_length=256),
        item_order: int = Path(ge=0),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> Response:
        try:
            deleted = application.delete_import_request_item(
                repository, tenant_id=principal.tenant_id,
                request_id=request_id, item_order=item_order,
            )
        except LookupError as exc:
            raise HTTPException(404, "request item not found") from exc
        if not deleted:
            raise HTTPException(404, "request item not found")
        return Response(status_code=204)
