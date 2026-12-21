"""Fixed, narrow HLM baseline for the E75 synthetic held-out release.

The rules below are frozen from separate invented development examples before
the held-out source is opened. They are not a general language model.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

BASELINE_VERSION = "v0.5-m6-fixture-id-hlm-v1"
MUSIC_CONCEPT_ID = "hlm:concept:preference:music"


class HeldoutNotAuthorized(PermissionError):
    """The current rights or exact frozen release binding denied evaluation."""


@dataclass(frozen=True)
class BaselineDecision:
    decision: str
    concept_id: str | None
    reason: str


_EN_POSITIVE = re.compile(r"\bI\s+(?:really\s+)?(?:like|love|enjoy|prefer)\s+(?:listening\s+to\s+)?(?:music|songs)\b", re.I)
_KO_POSITIVE = re.compile(r"(?:나는|저는|내가)\s*(?:음악|노래)(?:을|를|이|가)?\s*(?:정말\s*)?(?:좋아|즐겨|선호)")
_EN_NEGATED = re.compile(r"\b(?:not|never|don't|do not|no longer)\b", re.I)
_KO_NEGATED = re.compile(r"(?:안\s*좋아|좋아하지\s*않|싫어|아니|않아)")
_EN_HYPOTHETICAL = re.compile(r"\b(?:if|would|might|could|suppose|imagine)\b", re.I)
_KO_HYPOTHETICAL = re.compile(r"(?:만약|라면|이라면|가정|것이다)")


def fixture_hlm_baseline(text: str, *, role: str, language: str) -> BaselineDecision:
    """Recognize only explicit first-person music preference in two languages."""
    abstain = lambda reason: BaselineDecision("abstain", None, reason)
    if role != "user":
        return abstain("non_user_role")
    if language not in {"ko", "en"} or not isinstance(text, str):
        return abstain("unsupported_input")
    if any(mark in text for mark in ('"', "“", "”", "‘", "’", "'")):
        return abstain("quoted_or_ambiguous")
    if language == "ko":
        if _KO_NEGATED.search(text):
            return abstain("negated")
        if _KO_HYPOTHETICAL.search(text):
            return abstain("hypothetical")
        positive = _KO_POSITIVE.search(text)
    else:
        if _EN_NEGATED.search(text):
            return abstain("negated")
        if _EN_HYPOTHETICAL.search(text):
            return abstain("hypothetical")
        positive = _EN_POSITIVE.search(text)
    if positive is None:
        return abstain("unsupported_or_insufficient")
    return BaselineDecision("mapped", MUSIC_CONCEPT_ID, "explicit_first_person_music_preference")


def evaluate_heldout(*args: object, **kwargs: object) -> object:
    """Evaluation entrypoint implemented after the baseline is frozen."""
    raise NotImplementedError
