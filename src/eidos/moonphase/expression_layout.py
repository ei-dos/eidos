"""Draft v0.9 expression layout contract, independent of private evidence.

The approved visual draft is a fixed public sphere and one immutable
meaning/rank assignment per expression point. Frequency and similarity
are separate channels. There are no direction spokes or hidden extra lights.
"""
from __future__ import annotations
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import json
import math
import numpy as np

_ROOT = Path(__file__).resolve().parent
POSITION_COUNT = 1_080_000
MEANING_COUNT = 10_800
CELLS_PER_MEANING = 100
INITIAL_FREQUENCY_SATURATION = 2.0

@dataclass(frozen=True, slots=True)
class ExpressionLayout:
    version: str
    meaning_ids: tuple[str, ...]
    meaning_indices: np.ndarray
    activation_ranks: np.ndarray
    coordinate_sha256: str
    mapping_sha256: str

def read_expression_layout() -> ExpressionLayout:
    """Load the byte-pinned public draft. No user information is read."""
    meta = json.loads((_ROOT / "expression-layout-draft.json").read_text())
    payload = (_ROOT / "expression-layout-draft.bin").read_bytes()
    if len(payload) != POSITION_COUNT * 3 or sha256(payload).hexdigest() != meta["packed_sha256"]:
        raise ValueError("expression layout artifact differs from pinned draft")
    offset = POSITION_COUNT * 2
    meaning = np.frombuffer(payload[:offset], dtype="<u2")
    rank = np.frombuffer(payload[offset:], dtype=np.uint8)
    ids = tuple(meta["meaning_ids"])
    if len(ids) != MEANING_COUNT or len(set(ids)) != MEANING_COUNT:
        raise ValueError("expression layout meaning identifiers are incomplete")
    if len(meaning) != POSITION_COUNT or len(rank) != POSITION_COUNT or int(meaning.max()) >= MEANING_COUNT or int(rank.max()) >= CELLS_PER_MEANING:
        raise ValueError("invalid expression layout addresses")
    if not np.all(np.bincount(meaning, minlength=MEANING_COUNT) == CELLS_PER_MEANING):
        raise ValueError("meaning capacities differ")
    packed = meaning.astype(np.uint32) * CELLS_PER_MEANING + rank
    if len(np.unique(packed)) != POSITION_COUNT:
        raise ValueError("expression ranks are duplicated or missing")
    return ExpressionLayout(meta["version"],ids,meaning,rank,meta["point_sha256"],meta["mapping_sha256"])

def expression_count(unique_evidence_count: int, *, saturation: float = INITIAL_FREQUENCY_SATURATION) -> int:
    if type(unique_evidence_count) is not int or unique_evidence_count < 0 or isinstance(saturation,bool) or not math.isfinite(saturation) or saturation <= 0:
        raise ValueError("frequency input must be nonnegative and saturation positive")
    return round(100 * -math.expm1(-unique_evidence_count / saturation))

def mean_similarity_brightness(unique_evidence_similarities: dict[str, float]) -> int:
    """One entry per accepted evidence ID. Do not rescale per user."""
    if any(not key or isinstance(value,bool) or not math.isfinite(value) or not 0 <= value <= 1 for key,value in unique_evidence_similarities.items()):
        raise ValueError("invalid evidence similarity")
    return round(100 * math.fsum(unique_evidence_similarities.values()) / len(unique_evidence_similarities)) if unique_evidence_similarities else 0

def expression_attributes(layout: ExpressionLayout, counts: np.ndarray, brightness: np.ndarray) -> np.ndarray:
    """Build lossless 0–100 bytes from independent logical frequency and intensity."""
    if counts.shape != (MEANING_COUNT,) or brightness.shape != (MEANING_COUNT,) or not np.issubdtype(counts.dtype,np.integer) or not np.issubdtype(brightness.dtype,np.integer):
        raise ValueError("one integer frequency/intensity pair per approved meaning required")
    if np.any(counts<0) or np.any(counts>100) or np.any(brightness<0) or np.any(brightness>100):
        raise ValueError("frequency/intensity outside 0–100")
    active = layout.activation_ranks < counts[layout.meaning_indices]
    return np.column_stack((np.where(active,brightness[layout.meaning_indices],0),active)).astype(np.uint8)
