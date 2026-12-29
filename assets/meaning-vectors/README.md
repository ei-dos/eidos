# Approved meaning vector assets

Canonical definitions and approvals: `docs/ontology/base-meanings/`. The generated global catalog contains 10,800 pinned Qwen3-Embedding-0.6B vectors (1,024 dimensions). It contains no personal conversation text, account data, or tenant-scoped evidence. The compressed artifact is excluded from Git; retain a second local copy outside the repository and Docker volumes.

From the repository root, using the existing environment and an explicit loopback `EIDOS_DATABASE_URL`:

```sh
PYTHONPATH=src python assets/meaning-vectors/archive.py export assets/meaning-vectors/approved.jsonl.gz
PYTHONPATH=src python assets/meaning-vectors/archive.py verify assets/meaning-vectors/approved.jsonl.gz
PYTHONPATH=src python assets/meaning-vectors/archive.py restore assets/meaning-vectors/approved.jsonl.gz
```

Restore accepts only a complete, validated catalog and inserts missing rows without overwriting existing records. It refuses mismatched definitions, model revisions, vector dimensions/norms, hashes, incomplete archives, and conflicting existing vectors. Restore is an explicit administrative operation, never an automatic reset or import of private data.
