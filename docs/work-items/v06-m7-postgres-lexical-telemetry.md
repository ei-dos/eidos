# v0.6 lexical retrieval telemetry smoke

## Scope

This is a local engineering diagnostic for one checked-in synthetic M4 source.
It runs one fixed PostgreSQL lexical hit and one existing no-match control. The
smoke is not an evaluation dataset, M6 measurement, quality result, or M7
acceptance evidence.

The v1 content-free telemetry builder remains unchanged for the exact-term path.
`build_postgres_lexical_candidate_telemetry_event` is a separately versioned
v2 extension with a distinct `LOCAL_SYNTHETIC_POSTGRES_LEXICAL_CANDIDATE_PATH`
scope. It copies only run/corpus/index identities, measured outcome, caller-
supplied duration, and fixed non-acceptance labels. It does not persist events.

The runner times only
`CanonicalStorage.lookup_v06_synthetic_index_lexical`. It records exact elapsed
nanoseconds separately from the telemetry schema's caller-supplied duration in
milliseconds, which remains marked unverified. The report contains no query or
source text, locators, tenant ID, or DSN; it has no percentiles.

## Safety and limits

The entry point accepts only a fresh loopback `*_synthetic` database on its
fixed nonstandard port, rejects URL query/fragment overrides, and checks the
listener PID before migration or connection. It creates no migration or
persistent telemetry. The temporary tenant/index rows are removed in `finally`
and the diagnostic is run only on a disposable cluster owned by the operator.

M6 pinned measurement remains unverified; M6/M7/v0.6 remain Plan/unaccepted.
No semantic answer, Korean support, quality, or product-performance claim is
made. Answer-generation latency and resource cost remain not measured.
