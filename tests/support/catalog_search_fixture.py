"""Deterministic approved preference control through the current searcher."""
from eidos.application import projection
from eidos.pdm.approved_bridge import APPROVED_MEANING_ID
from eidos.storage.meaning_vectors import MeaningVectorSearchHit


def install_control_catalog_search(monkeypatch):
    def search_control(_self, query_vector, *, top_k, allowed_axes, min_similarity):
        assert len(query_vector) == 1024
        assert 1 <= top_k <= 100
        if "preferences" not in allowed_axes or .87 < min_similarity:
            return ()
        return (MeaningVectorSearchHit(APPROVED_MEANING_ID, .87),)
    monkeypatch.setattr(projection.ApprovedMeaningVectorSearcher, "search", search_control)
