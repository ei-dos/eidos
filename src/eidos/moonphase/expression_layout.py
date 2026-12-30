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


def _assign_progressive(points,seeds,capacity,tau,seed):
 R=np.random.default_rng(seed);k=len(seeds);n=len(points)
 # Gumbel-max gives a fixed sample of a smooth softmax distribution.
 affinity=points@seeds.T
 u=R.random((n,k),dtype=np.float32)
 u=np.clip(u,1e-7,1-1e-7)
 nearest_axis=affinity.argmax(1)
 theta=np.arccos(np.clip(affinity[np.arange(n),nearest_axis],-1,1))
 dots=seeds@seeds.T;np.fill_diagonal(dots,-1)
 boundary=.5*np.arccos(np.clip(dots.max(1),-1,1))
 radius=boundary[nearest_axis];core=radius*.35
 t=np.clip((theta-core)/np.maximum(radius-core,1e-5),0,1)
 strength=tau*t**3
 logits=affinity-strength[:,None]*np.log(-np.log(u))
 locked=theta<=core
 locked_index=np.flatnonzero(locked)
 logits[locked_index,:]=-1e6
 logits[locked_index,nearest_axis[locked_index]]=1.0
 del u
 bias=np.zeros(k,dtype=np.float32)
 for i in range(32):
  scores=logits+bias
  label=scores.argmax(1);counts=np.bincount(label,minlength=k)
  if np.all(counts==capacity):break
  bias+=.75*tau*(capacity-counts)/capacity;bias-=bias.mean()
 scores=logits+bias
 label=scores.argmax(1);counts=np.bincount(label,minlength=k)
 # Exact quota repair changes the smallest sampled-preference losses only.
 total=int(np.maximum(counts-capacity,0).sum());pairs={}
 for a in np.flatnonzero(counts>capacity):
  ix=np.flatnonzero((label==a)&~locked)
  for b in np.flatnonzero(counts<capacity):
   loss=scores[ix,a]-scores[ix,b];take=np.argsort(loss,kind='stable')[:total+1]
   pairs[int(a),int(b)]=(ix[take],loss[take],0)
 moved=0
 while np.any(counts!=capacity):
  best=None
  for (a,b),(ix,loss,j) in list(pairs.items()):
   if counts[a]<=capacity or counts[b]>=capacity:continue
   while j<len(ix) and label[ix[j]]!=a:j+=1
   pairs[a,b]=(ix,loss,j)
   if j<len(ix):
    candidate=(float(loss[j]),a,b,int(ix[j]))
    if best is None or candidate<best:best=candidate
  if best is None:raise RuntimeError('capacity repair unavailable')
  _,a,b,i=best;label[i]=b;counts[a]-=1;counts[b]+=1;moved+=1
 assert np.all(counts==capacity) and np.all(label[locked]==nearest_axis[locked])
 return label.astype(np.uint8),moved,affinity

def regenerate_expression_mapping(positions: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Reproduce the pinned 07 layout using public geometry and frozen region seeds."""
    meta=json.loads((_ROOT/"expression-layout-draft.json").read_text())
    points=np.asarray(positions,dtype="<f4")
    if points.shape!=(POSITION_COUNT,3) or sha256(points.tobytes()).hexdigest()!=meta["point_sha256"]:
        raise ValueError("positions differ from draft Fibonacci geometry")
    seeds=np.array([row["coordinates"] for row in meta["axes"]],dtype=np.float32)
    rng=np.random.default_rng(meta["seed"])
    axis,_,_=_assign_progressive(points,seeds,90000,meta["axis_tau_max"],meta["seed"])
    region=np.empty(POSITION_COUNT,dtype=np.uint8)
    for a in range(12):
        ix=np.flatnonzero(axis==a)
        centers=np.asarray(meta["region_centers"][a],dtype=np.float32)
        d=1-centers@centers.T
        np.fill_diagonal(d,np.inf)
        tau=max(.012,float(np.median(d.min(1)))*meta["region_tau_scale"])
        local,_,_=_assign_progressive(points[ix],centers,10000,tau,meta["seed"]+a*113)
        region[ix]=a*9+local
    meaning=np.empty(POSITION_COUNT,dtype=np.uint16)
    rank=np.empty(POSITION_COUNT,dtype=np.uint8)
    for r in range(108):
        ix=np.flatnonzero(region==r)
        if len(ix)!=10000:raise ValueError("region capacity mismatch")
        shuffle=rng.permutation(ix)
        meaning[shuffle]=np.repeat(np.arange(r*100,(r+1)*100,dtype=np.uint16),100)
        rank[shuffle]=np.tile(np.arange(100,dtype=np.uint8),100)
    blob=meaning.astype("<u2").tobytes()+rank.tobytes()
    if sha256(blob).hexdigest()!=meta["packed_sha256"]:raise ValueError("recreated layout differs from pinned draft")
    return meaning,rank
