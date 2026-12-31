from eidos import application
from eidos.api.moonphase_readback import preferred_snapshot_crosswalks
from eidos.pdm.approved_bridge import BRIDGE_CROSSWALK_VERSION
from eidos.pdm.catalog_matching import (
    CATALOG_CROSSWALK_VERSION,
    MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION,
    SEMANTIC_CROSSWALK_VERSION,
    SIMILARITY_CROSSWALK_VERSION,
    SINGLE_SIMILARITY_CROSSWALK_VERSION,
)


def test_current_approved_snapshot_precedence_is_shared_without_bridge_fallback():
    approved = (
        MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION,
        SIMILARITY_CROSSWALK_VERSION,
        SINGLE_SIMILARITY_CROSSWALK_VERSION,
        SEMANTIC_CROSSWALK_VERSION,
        CATALOG_CROSSWALK_VERSION,
    )
    assert (
        preferred_snapshot_crosswalks(
            "chatgpt-native:approved-fixture",
            application.E92_SOURCE_SHA256,
            True,
        )
        == approved
    )
    assert preferred_snapshot_crosswalks(
        "chatgpt-native:owner",
        "owner-sha",
        False,
    ) == (*approved, BRIDGE_CROSSWALK_VERSION)
    assert (
        preferred_snapshot_crosswalks(
            "chatgpt-native:synthetic",
            "other-sha",
            True,
        )
        is None
    )
    assert preferred_snapshot_crosswalks("non-native", "other-sha", False) is None
