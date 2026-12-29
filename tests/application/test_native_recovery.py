from types import SimpleNamespace
import pytest
from eidos.storage.repositories.native_recovery import recovery_action,recovery_request_id

def item(disposition="accepted",digest="a"*64):
    return SimpleNamespace(source_id="native:source",source_revision="1",source_sha256=digest,
                           source_locator="file#/1",disposition=disposition,
                           conversation=object() if disposition=="accepted" else None)

def prior(**overrides):
    return {"source_id":"native:source","source_revision":"1","source_sha256":"a"*64,
            "source_locator":"file#/1","status":"quarantined","native_disposition":"abstained",
            "reason":"native_conversation_unsupported","quarantine_record_id":"q","import_id":None,**overrides}

def test_repair_only_old_parser_quarantine():
    assert recovery_action(prior(),item())=="repair"
    assert recovery_action(prior(),item("abstained"))=="keep_quarantined"
    assert recovery_action(prior(status="completed",import_id="existing",native_disposition="accepted"),item())=="keep_accepted"

@pytest.mark.parametrize("prev,new",[ (prior(status="deleted"),item()),(prior(reason="identity_conflict"),item()),
    (prior(source_revision="other"),item()),(prior(),item(digest="b"*64)),
    (prior(status="completed",import_id="existing"),item("abstained")) ])
def test_recovery_fail_closed(prev,new):
    with pytest.raises(ValueError): recovery_action(prev,new)

def test_recovery_alias_is_stable():
    assert recovery_request_id("eidos-v08-admin-"+"a"*32+"-item-0001").endswith("-item-0001-repair-v1")

def test_atomic_publication_keeps_previous_selection_if_final_snapshot_fails():
    from contextlib import contextmanager
    from eidos.storage.repositories.projection import ProjectionRepository
    class Engine:
        @contextmanager
        def begin(self):
            old=repo.visible
            try: yield self
            except Exception:
                repo.visible=old
                raise
    class Repository:
        visible="old"
        _engine=Engine()
        def set_active_import_selection(self, tenant, aliases, *, _connection, _expected_generation):
            assert _connection is self._engine and _expected_generation==7
            self.visible="new"
        def persist_pdm_projection(self,*args,**kwargs):
            assert kwargs["_connection"] is self._engine
        def persist_moonphase_snapshot(self,*args,**kwargs):
            assert kwargs["_connection"] is self._engine
            raise RuntimeError("snapshot failure")
    repo=Repository()
    snapshot=SimpleNamespace(map_version="map",crosswalk_version="crosswalk")
    with pytest.raises(RuntimeError):
        ProjectionRepository.publish_native_batch_snapshot(repo,"tenant",snapshot,[("request",0)],[("import",object())],expected_generation=7)
    assert repo.visible=="old"
