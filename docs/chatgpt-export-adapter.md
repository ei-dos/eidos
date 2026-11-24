# Experimental ChatGPT export adapter

The adapter in `src/eidos/ingestion/chatgpt_export.py` accepts decoded JSON
payloads or a downloaded ZIP export, then converts conversations into the source
shape consumed by the canonical v1 ingestion parser.

This is based on public, community-inferred examples. OpenAI documents that
exports contain conversation JSON, but does not publish a stable inner JSON
schema. Treat this adapter as experimental and validate it against an actual
export before relying on it for personal records.

The initial implementation supports an array of conversations (or one
conversation object) with a legacy `mapping` node graph and `current_node`. It
walks the selected node's parent chain to preserve the active branch and order.
It accepts text-only `content.parts`, carries message IDs where present, ignores
structural nodes without messages and empty-content events, and rejects other
content parts or unsupported shapes explicitly. It does not interpret multimodal
payloads or export timestamps into event time.

For file-level ingestion, call `parse_chatgpt_export_input` with one ID plan
covering the flattened messages across all conversations. For a ZIP, also pass a
`ChatGPTExportLimits` value with caller-selected archive size, member count,
per-conversation-file size, and total conversation data size bounds. It accepts
`conversations.json` and numbered siblings, reads matching members in numeric
order, and leaves other archive contents opaque. It creates one `SourceImport`
for the upload intent and associates all normalized messages with that import.
The exact file hash is integrity metadata; retry reuse is handled by storage
only when the same idempotency key and canonical request are supplied. A new
upload intent creates a new import.

The adapter does not establish consent or generate canonical record IDs. Callers
must supply a verified import context and a complete canonical ID plan.

References:

- [OpenAI export instructions](https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data)
- [Community-inferred schema](https://gist.github.com/dmarx/08afeb669cdc2f974d6aca61dcce360d/)
- [Independent format specification](https://github.com/eamonma/chatgpt-etl/blob/main/spec.md)
