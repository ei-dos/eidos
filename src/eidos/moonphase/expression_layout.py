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
FREQUENCY_REMAINING_FRACTION = 0.75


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
    if (
        len(payload) != POSITION_COUNT * 3
        or sha256(payload).hexdigest() != meta["packed_sha256"]
    ):
        raise ValueError("expression layout artifact differs from pinned draft")
    offset = POSITION_COUNT * 2
    meaning = np.frombuffer(payload[:offset], dtype="<u2")
    rank = np.frombuffer(payload[offset:], dtype=np.uint8)
    ids = tuple(meta["meaning_ids"])
    if len(ids) != MEANING_COUNT or len(set(ids)) != MEANING_COUNT:
        raise ValueError("expression layout meaning identifiers are incomplete")
    if (
        len(meaning) != POSITION_COUNT
        or len(rank) != POSITION_COUNT
        or int(meaning.max()) >= MEANING_COUNT
        or int(rank.max()) >= CELLS_PER_MEANING
    ):
        raise ValueError("invalid expression layout addresses")
    if not np.all(np.bincount(meaning, minlength=MEANING_COUNT) == CELLS_PER_MEANING):
        raise ValueError("meaning capacities differ")
    packed = meaning.astype(np.uint32) * CELLS_PER_MEANING + rank
    if len(np.unique(packed)) != POSITION_COUNT:
        raise ValueError("expression ranks are duplicated or missing")
    return ExpressionLayout(
        meta["version"],
        ids,
        meaning,
        rank,
        meta["point_sha256"],
        meta["mapping_sha256"],
    )


def expression_count(unique_evidence_count: int) -> int:
    """Triangular saturation, fixed across all users and meanings."""
    if type(unique_evidence_count) is not int or unique_evidence_count < 0:
        raise ValueError("frequency input must be a nonnegative integer")
    n = unique_evidence_count
    # Rounded saturation is already 100 at six; avoid huge integer conversion.
    if n >= 6:
        return 100
    return round(100 * (1 - FREQUENCY_REMAINING_FRACTION ** (n * (n + 1) // 2)))


def mean_similarity_brightness(unique_evidence_similarities: dict[str, float]) -> int:
    """One entry per accepted evidence ID. Do not rescale per user."""
    if any(
        not key
        or isinstance(value, bool)
        or not math.isfinite(value)
        or not 0 <= value <= 1
        for key, value in unique_evidence_similarities.items()
    ):
        raise ValueError("invalid evidence similarity")
    return (
        round(
            100
            * math.fsum(unique_evidence_similarities.values())
            / len(unique_evidence_similarities)
        )
        if unique_evidence_similarities
        else 0
    )


def expression_attributes(
    layout: ExpressionLayout, counts: np.ndarray, brightness: np.ndarray
) -> np.ndarray:
    """Build lossless 0–100 bytes from independent logical frequency and intensity."""
    if (
        counts.shape != (MEANING_COUNT,)
        or brightness.shape != (MEANING_COUNT,)
        or not np.issubdtype(counts.dtype, np.integer)
        or not np.issubdtype(brightness.dtype, np.integer)
    ):
        raise ValueError(
            "one integer frequency/intensity pair per approved meaning required"
        )
    if (
        np.any(counts < 0)
        or np.any(counts > 100)
        or np.any(brightness < 0)
        or np.any(brightness > 100)
    ):
        raise ValueError("frequency/intensity outside 0–100")
    active = layout.activation_ranks < counts[layout.meaning_indices]
    return np.column_stack(
        (np.where(active, brightness[layout.meaning_indices], 0), active)
    ).astype(np.uint8)


def _assign_progressive(points, seeds, capacity, tau, seed, core_fraction):
    R = np.random.default_rng(seed)
    k = len(seeds)
    n = len(points)
    # Gumbel-max gives a fixed sample of a smooth softmax distribution.
    affinity = points @ seeds.T
    u = R.random((n, k), dtype=np.float32)
    u = np.clip(u, 1e-7, 1 - 1e-7)
    nearest_axis = affinity.argmax(1)
    theta = np.arccos(np.clip(affinity[np.arange(n), nearest_axis], -1, 1))
    dots = seeds @ seeds.T
    np.fill_diagonal(dots, -1)
    boundary = 0.5 * np.arccos(np.clip(dots.max(1), -1, 1))
    radius = boundary[nearest_axis]
    core = radius * core_fraction
    t = np.clip((theta - core) / np.maximum(radius - core, 1e-5), 0, 1)
    strength = tau * t**3
    logits = affinity - strength[:, None] * np.log(-np.log(u))
    locked = theta <= core
    locked_index = np.flatnonzero(locked)
    logits[locked_index, :] = -1e6
    logits[locked_index, nearest_axis[locked_index]] = 1.0
    del u
    bias = np.zeros(k, dtype=np.float32)
    for i in range(32):
        scores = logits + bias
        label = scores.argmax(1)
        counts = np.bincount(label, minlength=k)
        if np.all(counts == capacity):
            break
        bias += 0.75 * tau * (capacity - counts) / capacity
        bias -= bias.mean()
    scores = logits + bias
    label = scores.argmax(1)
    counts = np.bincount(label, minlength=k)
    # Exact quota repair changes the smallest sampled-preference losses only.
    total = int(np.maximum(counts - capacity, 0).sum())
    pairs = {}
    for a in np.flatnonzero(counts > capacity):
        ix = np.flatnonzero((label == a) & ~locked)
        for b in np.flatnonzero(counts < capacity):
            loss = scores[ix, a] - scores[ix, b]
            take = np.argsort(loss, kind="stable")[: total + 1]
            pairs[int(a), int(b)] = (ix[take], loss[take], 0)
    moved = 0
    while np.any(counts != capacity):
        best = None
        for (a, b), (ix, loss, j) in list(pairs.items()):
            if counts[a] <= capacity or counts[b] >= capacity:
                continue
            while j < len(ix) and label[ix[j]] != a:
                j += 1
            pairs[a, b] = (ix, loss, j)
            if j < len(ix):
                candidate = (float(loss[j]), a, b, int(ix[j]))
                if best is None or candidate < best:
                    best = candidate
        if best is None:
            raise RuntimeError("capacity repair unavailable")
        _, a, b, i = best
        label[i] = b
        counts[a] -= 1
        counts[b] += 1
        moved += 1
    assert np.all(counts == capacity) and np.all(label[locked] == nearest_axis[locked])
    return label.astype(np.uint8), moved, affinity


def urban_activation_ranks(meaning: np.ndarray, config: dict) -> np.ndarray:
    """Fixed multi-scale continuous suitability field; never uses personal data.

    Reorder activation within a meaning only. Positions and semantic ownership
    are untouched; each meaning has exactly one rank 0..99. The shared field
    makes adjacent meanings grow into neighboring metropolitan areas.
    """
    n = POSITION_COUNT
    if meaning.shape != (n,):
        raise ValueError("invalid urban layout input")
    idx = np.arange(n, dtype=np.float64)
    z = 1 - 2 * (idx + 0.5) / n
    r = np.sqrt(1 - z * z)
    a = idx * np.pi * (3 - np.sqrt(5))
    xyz = np.stack((r * np.cos(a), r * np.sin(a), z), axis=1)
    weights = config["weights"]
    scales = config["scales"]
    if (
        len(weights) != 3
        or len(scales) != 3
        or any(w < 0 for w in weights)
        or not math.isclose(sum(weights), 1)
        or any(s <= 0 for s in scales)
    ):
        raise ValueError("invalid urban field configuration")
    rng = np.random.default_rng(config["seed"])

    def field(scale):
        q = (xyz + 1.05) / scale + 1
        k = np.floor(q).astype(np.int32)
        t = q - k
        t = t * t * (3 - 2 * t)
        dim = int(np.max(k)) + 2
        lattice = rng.standard_normal((dim, dim, dim))
        v = np.zeros(n)
        for dx in (0, 1):
            for dy in (0, 1):
                for dz in (0, 1):
                    v += (
                        lattice[k[:, 0] + dx, k[:, 1] + dy, k[:, 2] + dz]
                        * (t[:, 0] if dx else 1 - t[:, 0])
                        * (t[:, 1] if dy else 1 - t[:, 1])
                        * (t[:, 2] if dz else 1 - t[:, 2])
                    )
        return v / v.std()

    urban = sum(w * field(scale) for w, scale in zip(weights, scales) if w > 0)
    order = np.lexsort((idx, -urban, meaning))
    if not np.all(meaning[order].reshape(-1, 100) == np.arange(MEANING_COUNT)[:, None]):
        raise ValueError("urban meaning capacities differ")
    ranks = np.empty(n, dtype=np.uint8)
    ranks[order] = np.tile(np.arange(100, dtype=np.uint8), MEANING_COUNT)
    return ranks


def _build_expression_mapping(
    positions: np.ndarray, meta: dict
) -> tuple[np.ndarray, np.ndarray]:
    """Build the public map from its fixed layout parameters."""
    points = np.asarray(positions, dtype="<f4")
    if (
        points.shape != (POSITION_COUNT, 3)
        or sha256(points.tobytes()).hexdigest() != meta["point_sha256"]
    ):
        raise ValueError("positions differ from draft Fibonacci geometry")
    seeds = np.array([row["coordinates"] for row in meta["axes"]], dtype=np.float32)
    rng = np.random.default_rng(meta["seed"])
    # The fixed public address reference reproduces the original approved
    # allocation; changing only the axis core must not re-shuffle all
    # regional/semantic addresses. Use the same seed and preserve residents.
    axis, _, _ = _assign_progressive(
        points,
        seeds,
        90000,
        meta["axis_tau_max"],
        meta["seed"],
        meta["address_reference_core_fraction"],
    )
    target_axis, _, _ = _assign_progressive(
        points,
        seeds,
        90000,
        meta["axis_tau_max"],
        meta["seed"],
        meta["axis_protected_center_fraction"],
    )
    region = np.empty(POSITION_COUNT, dtype=np.uint8)
    for a in range(12):
        ix = np.flatnonzero(axis == a)
        centers = np.asarray(meta["region_centers"][a], dtype=np.float32)
        d = 1 - centers @ centers.T
        np.fill_diagonal(d, np.inf)
        tau = max(0.012, float(np.median(d.min(1))) * meta["region_tau_scale"])
        local, _, _ = _assign_progressive(
            points[ix],
            centers,
            10000,
            tau,
            meta["seed"] + a * 113,
            meta["region_protected_center_fraction"],
        )
        region[ix] = a * 9 + local
    meaning = np.empty(POSITION_COUNT, dtype=np.uint16)
    for r in range(108):
        ix = np.flatnonzero(region == r)
        if len(ix) != 10000:
            raise ValueError("region capacity mismatch")
        shuffle = rng.permutation(ix)
        meaning[shuffle] = np.repeat(
            np.arange(r * 100, (r + 1) * 100, dtype=np.uint16), 100
        )
    # Conservation: transfer only points whose value-axis ownership changed.
    # Fill region vacancies by affinity and then occupy the exact vacated
    # meaning/rank slots. All unchanged axis residents keep their addresses.
    old_meaning = meaning.copy()
    moved = axis != target_axis
    for a in range(12):
        incoming = np.flatnonzero(moved & (target_axis == a))
        outgoing = np.flatnonzero(moved & (axis == a))
        assert len(incoming) == len(outgoing)
        if not len(incoming):
            continue
        centers = np.asarray(meta["region_centers"][a], dtype=np.float32)
        affinities = points[incoming] @ centers.T
        old_regions = old_meaning[outgoing] // 100 - a * 9
        capacity = np.bincount(old_regions, minlength=9)
        assignments = np.full(len(incoming), -1, dtype=np.int16)
        # The nearest-center protected region core takes precedence when
        # available. It remains fixed for all unaffected resident points.
        nearest = affinities.argmax(1)
        center_dots = centers @ centers.T
        np.fill_diagonal(center_dots, -1)
        boundary = 0.5 * np.arccos(np.clip(center_dots.max(1), -1, 1))
        theta = np.arccos(np.clip(affinities[np.arange(len(incoming)), nearest], -1, 1))
        locked = theta <= boundary[nearest] * meta["region_protected_center_fraction"]
        for i in np.flatnonzero(locked):
            b = int(nearest[i])
            if capacity[b] == 0:
                raise ValueError("protected region capacity unavailable")
            assignments[i] = b
            capacity[b] -= 1
        for flat in np.argsort(-affinities.ravel(), kind="stable"):
            i, b = divmod(int(flat), 9)
            if assignments[i] < 0 and capacity[b] > 0:
                assignments[i] = b
                capacity[b] -= 1
        if np.any(assignments < 0) or np.any(capacity):
            raise ValueError("incomplete region vacancy allocation")
        for b in range(9):
            dst = incoming[assignments == b]
            src = outgoing[old_regions == b]
            assert len(dst) == len(src)
            meaning[dst] = old_meaning[src]
    if not np.array_equal(meaning[~moved], old_meaning[~moved]):
        raise ValueError("unaffected meaning address changed")
    if not np.array_equal(meaning // 900, target_axis):
        raise ValueError("new axis ownership mismatch")
    rank = urban_activation_ranks(meaning, meta["urban_field"])
    return meaning, rank


def regenerate_expression_mapping(
    positions: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Reproduce the pinned urban layout from public geometry and frozen seeds."""
    meta = json.loads((_ROOT / "expression-layout-draft.json").read_text())
    meaning, rank = _build_expression_mapping(positions, meta)
    blob = meaning.astype("<u2").tobytes() + rank.tobytes()
    if sha256(blob).hexdigest() != meta["packed_sha256"]:
        raise ValueError("recreated layout differs from pinned draft")
    return meaning, rank
