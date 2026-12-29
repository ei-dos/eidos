"""Optional local evidence-grounded detail for a current animal profile."""
from __future__ import annotations

import json
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from threading import RLock
from typing import Literal, Protocol


@dataclass(frozen=True, slots=True)
class DetailEvidence:
    evidence_id: str
    source_role: str
    exact_text: str
    text_sha256: str


@dataclass(frozen=True, slots=True)
class AnimalDetailPrompt:
    axis_id: str
    animal: str
    perspective: str
    expansion_topic: str
    start_utc: str
    end_utc: str
    uncertainty: str
    evidence: tuple[DetailEvidence, ...]


@dataclass(frozen=True, slots=True)
class GeneratedDetailClaim:
    text: str
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class GeneratedAnimalDetail:
    claims: tuple[GeneratedDetailClaim, ...]


class LocalDetailGenerator(Protocol):
    """One configured local-only generator; never an external client."""

    def generate(self, request: AnimalDetailPrompt) -> GeneratedAnimalDetail: ...


@dataclass(frozen=True, slots=True)
class AnimalDetailResult:
    status: Literal["generated", "unavailable", "insufficient_evidence", "fallback"]
    summary: str
    claims: tuple[GeneratedDetailClaim, ...]
    evidence_ids: tuple[str, ...]


class AnimalObservationDetailService:
    """Deduplicate one explicit local generation per current evidence key."""

    def __init__(self, *, max_cached_details: int = 128) -> None:
        if isinstance(max_cached_details, bool) or not isinstance(max_cached_details, int) or max_cached_details < 1:
            raise ValueError("max_cached_details must be a positive integer")
        self._max_cached_details = max_cached_details
        self._cache: OrderedDict[tuple[str, str], AnimalDetailResult] = OrderedDict()
        self._lock = RLock()

    def invalidate_tenant(self, tenant_id: str) -> None:
        """Purge derived observations when this tenant loses any source rights."""
        with self._lock:
            for key in tuple(self._cache):
                if key[0] == tenant_id:
                    del self._cache[key]

    def detail(
        self,
        *,
        tenant_id: str,
        selection_generation: int,
        snapshot_id: str,
        axis_id: str,
        animal: str,
        perspective: str,
        expansion_topic: str,
        start_utc: str,
        end_utc: str,
        uncertainty: str,
        evidence: tuple[DetailEvidence, ...],
        fallback_summary: str,
        generator: LocalDetailGenerator | None,
    ) -> AnimalDetailResult:
        if not evidence:
            return AnimalDetailResult("insufficient_evidence", fallback_summary, (), ())
        for item in evidence:
            if (not isinstance(item, DetailEvidence)
                    or not isinstance(item.evidence_id, str) or not item.evidence_id
                    or item.source_role != "user" or not isinstance(item.exact_text, str)
                    or not item.exact_text.strip()
                    or sha256(item.exact_text.encode("utf-8")).hexdigest() != item.text_sha256):
                raise ValueError("detail evidence must be verified direct user text")
        if len({item.evidence_id for item in evidence}) != len(evidence):
            raise ValueError("detail evidence IDs must be unique")

        selected = evidence[:5]  # Caller orders verified evidence by representative cell.
        generator_version = getattr(generator, "cache_version", None)
        if generator is not None and generator_version is None:
            generator_version = f"{type(generator).__module__}.{type(generator).__qualname__}:{id(generator)}"
        key_bytes = json.dumps({
            "tenant": tenant_id,
            "selection_generation": selection_generation,
            "snapshot_id": snapshot_id,
            "axis_id": axis_id,
            "start_utc": start_utc,
            "end_utc": end_utc,
            "uncertainty": uncertainty,
            "generator": generator_version,
            "evidence": [(item.evidence_id, item.text_sha256) for item in selected],
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")
        key = (tenant_id, sha256(key_bytes).hexdigest())

        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached
            if generator is None:
                return AnimalDetailResult(
                    "fallback", fallback_summary, (),
                    tuple(item.evidence_id for item in selected),
                )
            request = AnimalDetailPrompt(
                axis_id=axis_id,
                animal=animal,
                perspective=perspective,
                expansion_topic=expansion_topic,
                start_utc=start_utc,
                end_utc=end_utc,
                uncertainty=uncertainty,
                evidence=selected,
            )
            try:
                generated = generator.generate(request)
            except Exception:
                generated = None
            allowed_ids = {item.evidence_id for item in selected}
            valid_claims = (
                generated.claims if isinstance(generated, GeneratedAnimalDetail) else ()
            )
            valid = isinstance(valid_claims, tuple) and 1 <= len(valid_claims) <= 5
            total_text = 0
            for claim in valid_claims if isinstance(valid_claims, tuple) else ():
                if (not isinstance(claim, GeneratedDetailClaim) or not isinstance(claim.text, str)
                        or not claim.text.strip() or len(claim.text) > 1000
                        or not isinstance(claim.evidence_ids, tuple) or not claim.evidence_ids
                        or any(not isinstance(evidence_id, str) for evidence_id in claim.evidence_ids)
                        or len(set(claim.evidence_ids)) != len(claim.evidence_ids)
                        or not set(claim.evidence_ids) <= allowed_ids
                        or any(ord(character) < 32 and character not in "\n\t" for character in claim.text)):
                    valid = False
                    break
                total_text += len(claim.text)
            if not valid or total_text > 2000:
                result = AnimalDetailResult(
                    "fallback", fallback_summary, (), tuple(item.evidence_id for item in selected),
                )
            else:
                result = AnimalDetailResult(
                    "generated", fallback_summary,
                    tuple(GeneratedDetailClaim(claim.text.strip(), claim.evidence_ids)
                          for claim in valid_claims),
                    tuple(item.evidence_id for item in selected),
                )
            self._cache[key] = result
            self._cache.move_to_end(key)
            while len(self._cache) > self._max_cached_details:
                self._cache.popitem(last=False)
            return result
