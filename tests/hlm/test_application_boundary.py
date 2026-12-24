"""Canonical application gates reject invalid or unavailable input before inference."""
from datetime import datetime, timezone

import pytest

from eidos.application import project_selected_native

def test_selected_native_rejects_invalid_selection_before_repository_or_model():
    class FailIfCalled:
        def __getattr__(self, name):
            raise AssertionError(f"unexpected call {name}")
    start = datetime(2026,1,6,tzinfo=timezone.utc)
    end = datetime(2026,1,7,tzinfo=timezone.utc)
    for choice, generation in ((0,1),(True,1),(1,0),(1,False)):
        with pytest.raises(ValueError):
            project_selected_native(FailIfCalled(), tenant_id="synthetic", conversation_choice=choice,
                selection_generation=generation,start_utc=start,end_utc=end,timezone_name="UTC",
                embedding=FailIfCalled(),meaning_vector_engine=FailIfCalled(),rights_manifest_bytes=b"invalid")

def test_selected_native_rejects_unapproved_rights_before_repository_or_model():
    class FailIfCalled:
        def __getattr__(self, name):
            raise AssertionError(f"unexpected call {name}")
    with pytest.raises(LookupError):
        project_selected_native(FailIfCalled(), tenant_id="synthetic", conversation_choice=1,
            selection_generation=1,start_utc=datetime(2026,1,6,tzinfo=timezone.utc),
            end_utc=datetime(2026,1,7,tzinfo=timezone.utc),timezone_name="UTC",
            embedding=FailIfCalled(),meaning_vector_engine=FailIfCalled(),rights_manifest_bytes=b"invalid")
