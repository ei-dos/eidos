"""Deterministic HLM resolution for the approved M2 synthetic fixture."""

from .resolver import (
    CATALOG_VERSION,
    RESOLVER_VERSION,
    HLMExclusion,
    HLMResolution,
    ResolverResult,
    resolve_fixture_candidate,
)

__all__ = [
    "CATALOG_VERSION",
    "RESOLVER_VERSION",
    "HLMExclusion",
    "HLMResolution",
    "ResolverResult",
    "resolve_fixture_candidate",
]
