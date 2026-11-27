# v0.5 synthetic dataset operations

**Scope:** local synthetic preparation and split mechanics only. This runbook does not authorize personal or external corpus processing, cloud execution, or product-user data. The supplied annotation kit is used only for checksum-pinned split mechanics; its taxonomy is not mapped to EIDOS M2 and it is not M6 gold or quality evidence.

## Verified local access paths

| Surface | Verified state | Boundary |
| --- | --- | --- |
| Repository | The checked-in v0.5 manifest, source fixture, config, registry, and guideline are locally readable and checksum validated by `load_dataset_release`. | Git history and repository access do not prove backup or collaborator ACL policy. |
| Synthetic annotation kit | `~/Downloads/EIDOS-Annotation-Kit-v0.1` was locally readable; its manifest and two input JSONL checksums match the versioned split audit. | The audit reads only the pinned development/held-out input files, ignores those original partition labels, and recomputes one split across all rows. It emits counts/checksums only and does not read reviewer-only files, predictions, or the kit's split manifest. The kit is not copied into Git. |
| Review UI | `scripts/v05/serve_review.py` binds to `127.0.0.1` on an ephemeral port. | The local UI has no authentication. This is not a network-isolation or OS access-control proof. Stop it with Ctrl-C when finished. |
| OS, Git host, backups/sync, cloud | Not verified by this repository evidence. | Do not infer filesystem ACLs, GitHub collaborator permissions, backup exclusion, or cloud egress controls from the local checks. |

The local review UI can be started with `PYTHONPATH=src python3 scripts/v05/serve_review.py`; stop the foreground process with Ctrl-C. Its loopback binding is a development convenience, not an authentication boundary.

## Reproduce the pinned split mechanics audit

From the repository root, with the approved kit at the exact Downloads path:

```sh
PYTHONPATH=src python3 scripts/v05/audit_synthetic_kit_split.py
```

The command verifies exact kit manifest/input hashes, loads the checksum-pinned EIDOS synthetic release/config/registry/guideline, and uses `group-hash-sha256-v1` with the release's configured seed and 20% held-out fraction. It writes only content-free counts and checksums to `evals/fixtures/v05/split-audits/synthetic-kit-split-audit-v1.json`; no case/group identifiers, labels, or source text are emitted. The report proves deterministic group-disjoint split mechanics only. It does not prove label quality, two-human adjudication, mapping precision, cohort representativeness, Korean service coverage, or product value.

For the EIDOS project-owned synthetic release, the release loader separately validates rights and checksums. It checks for that release's tombstone after validating its rights/identity and before reading its config, registry, guideline, or source bytes. The supplied kit is independently pinned by its manifest/input checksums in the split audit; it is not loaded as an EIDOS source release.

## Revoke a release

Create a new, content-addressed tombstone at:

```text
evals/fixtures/v05/revocations/<release_id>-<manifest_sha256>.json
```

The JSON schema is fixed to `tombstone_version`, `release_id`, `manifest_sha256`, `revoked_at` (UTC `YYYY-MM-DDTHH:MM:SSZ`), and a nonempty machine `reason_code`. Commit tombstones as append-only records: never edit, rename, or remove an existing tombstone. The loader fails closed on malformed or symlinked tombstones and refuses the exact release before it reads config, registry, guideline, or source bytes. A changed manifest is a distinct release identity and requires its own review; do not reuse a tombstone by changing its contents.

This is a repository-level operational fence. It is not cryptographic protection against an administrator who can rewrite repository history, nor a purge, backup deletion, or retention-control claim. Preserve the source and other evidence; revocation prevents this loader from accepting the bound release.
