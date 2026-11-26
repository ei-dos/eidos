# M4 synthetic journey contract v1

## Scope

This contract describes one provider-free synthetic journey. It does not authorize import or processing of user-provided conversation exports. `fixture_status` must equal `synthetic_only` and the source message role must equal `user`.

## PDM observation

`synthetic-enjoys-v1` accepts one source message matching `I enjoy <activity>.` and derives a `preferences` PDM observation. The emitted observation has:

- stable synthetic ID derived from the source message ID;
- `event_time.kind = unknown`, with no substituted source, import, or recording time;
- unset observation confidence and salience (no salience formula is introduced);
- one stable evidence reference containing the source message ID, role, content part ID, half-open Unicode code-point offsets, exact quoted text, direct user authorship status, and evidence confidence;
- evidence confidence, mapping confidence, and salience remain separate fields;
- `schema_version = pdm-m4-synthetic-v1`.

Unsupported messages, non-user roles, missing IDs, or non-synthetic fixture markers fail closed before projection.

## Synthetic ULM mapping

The registry fixture is independent of PDM observations and has an immutable `registry_version`. Mapping normalizes case and whitespace, then compares the complete PDM claim with each alias. One exact alias yields `mapped`, a concept ID, `synthetic_exact_alias`, a separate mapping confidence, and the registry version. No match yields `unmapped` with null concept ID/type/confidence and the same registry version. Multiple matches fail closed as ambiguous.

The registry contains no user identifiers or observations. Mapping records refer to PDM by observation ID and do not own or persist PDM content.

## Moonphase read model

Moonphase joins the PDM observation and mapping by observation ID. It projects the original claim, explicit unknown event time, exact evidence and source role, evidence confidence, and the independent ULM mapping result. It is read-only and has `read_model_version = moonphase-m4-synthetic-v1`.
