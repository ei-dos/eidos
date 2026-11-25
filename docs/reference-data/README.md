# Reference data manifests

`wildchat-4.8m-source-manifest.json` pins the Hugging Face repository revision and the SHA-256 metadata for all 86 parquet shards. `scripts/verify_wildchat_source_manifest.py` verifies the manifest shape, per-shard hash syntax, total byte count, and manifest digest without downloading dataset payloads.

The selected baseline is limited to aggregate statistics from user-role utterances. Any processing implementation must exclude raw utterances/quotes, conversation and turn identifiers, hashed IP, geography, and request headers from baseline outputs. The source revision, shard checksums, attribution, and ODC-BY 1.0 license metadata are recorded for the owner-approved aggregate baseline. Exact Korean counts, cohort stability, and derived baseline outputs are not yet evidenced. The viewer's partial sample is not an exact count. Dimensions without adequate support remain exploratory.
