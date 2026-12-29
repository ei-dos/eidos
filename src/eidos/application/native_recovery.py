"""Owner-authorized local retry of exact parser-abstained items."""
import hashlib
from dataclasses import replace

from eidos.application.native_import import prepare_native_export_items
from eidos.application.owner_local_rights import current_owner_local_operation_allowed
from eidos.storage.repositories.native_recovery import recover_completed_native_batch


def recover_owner_local_completed_job(job_store, repository, *, tenant_id, job_id, source_loader, owner_rights_provider):
    job=job_store.get_job(tenant_id,job_id)
    if job is None or job.state!="completed" or job.intent.get("kind")!="native_local_import":
        raise ValueError("completed owner-local import is unavailable")
    grant=owner_rights_provider()
    if grant is None or grant.tenant_id!=tenant_id or grant.request_namespace!=job.intent.get("export_namespace"):
        raise PermissionError("owner-local grant is unavailable")
    # Fresh guarded loader verifies private authorization, original file hashes
    # and retention before the actual bytes are opened.
    rights_digest, files=source_loader()
    expected=job.intent.get("files")
    if rights_digest!=job.intent.get("rights_manifest_sha256") or not isinstance(expected,list) or len(expected)!=2 or len(files)!=2:
        raise PermissionError("approved source metadata changed")
    for record,(file_id,raw) in zip(expected,files,strict=True):
        if file_id!=record.get("source_id") or hashlib.sha256(raw).hexdigest()!=record.get("source_sha256"):
            raise PermissionError("approved source identity changed")
    _, items=prepare_native_export_items(files,export_namespace=job.intent["export_namespace"],import_intent=job.intent["import_intent"])
    def authorize(item,request_id):
        return current_owner_local_operation_allowed(owner_rights_provider,
            tenant_id=tenant_id,source_id=item.source_id,source_sha256=item.source_sha256,
            operation="read",request_id=request_id,source_locator=item.source_locator)
    return recover_completed_native_batch(repository,tenant_id=tenant_id,job_id=job_id,
        expected_intent=job.intent,items=items,authorize=authorize)
