# Experimental ChatGPT export adapter — not approved for user records

The code in `src/eidos/ingestion/chatgpt_export.py` can parse decoded JSON
payloads or a downloaded ZIP and convert conversation content into canonical
records. That full-content path is **not approved for user-provided OpenAI
exports**. The accepted product scope for those exports is limited to checking
structure and the presence, format, and timezone of timestamp fields. Do not
inspect, analyze, upload, or persist conversation text. The current code does
not yet provide the required metadata-only audit path; actual exports must not
be passed to these parser functions.

This is based on public, community-inferred examples. OpenAI documents that
exports contain conversation JSON, but does not publish a stable inner JSON
schema. Do not validate this parser against an actual user export. The metadata-
only audit contract and synthetic fixtures must be established before any
format or timestamp claim is made.

The initial implementation supports an array of conversations (or one
conversation object) with a legacy `mapping` node graph and `current_node`. It
walks the selected node's parent chain to preserve the active branch and order.
It accepts text-only `content.parts`, carries message IDs where present, ignores
structural nodes without messages and empty-content events, and rejects other
content parts or unsupported shapes explicitly. It does not interpret multimodal
payloads or export timestamps into event time.

The functions currently exposed by the module perform full-content parsing and
must not be called with an actual user export. They remain only for synthetic
adapter regression fixtures. A separate metadata-only audit path is a required
follow-up; it may report structural validity and timestamp field presence,
format, timezone, and precision, but must not return, persist, or analyze
conversation text. The audit must be tested on synthetic fixtures before use;
no actual export has been opened or validated for this change.

The adapter does not establish consent or generate canonical record IDs. Callers
must supply a verified import context and a complete canonical ID plan.

References:

- [OpenAI export instructions](https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data)
- [Community-inferred schema](https://gist.github.com/dmarx/08afeb669cdc2f974d6aca61dcce360d/)
- [Independent format specification](https://github.com/eamonma/chatgpt-etl/blob/main/spec.md)
