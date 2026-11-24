# M7 evidence-backed expansion gate

**Status:** Implemented planning control; M7 remains incomplete pending M6 pilot evidence.

## Purpose

M7 expands only areas supported by demonstrated user value and measured operating need. This repository has no approved pilot or participant feedback, so it does not select or add a production source, dimension, retrieval feature, or infrastructure change.

## Gate behavior

`eidos.ops.evaluate_expansion_proposal` returns whether a proposal is eligible for prioritization. It requires:

- A passed M6 readiness result and a reference to pilot evidence.
- References to validated user value, operational need, and a measured need such as a benchmark or observed bottleneck.
- For a new source, the data type and references to its consent, deletion, and evaluation designs.

The gate checks that references are present; a human owner must inspect the referenced material. Eligibility is not implementation approval, policy approval, or deployment authorization. It is not wired to a service or deployment path.

## Next evidence required

Complete the M6 gates, run an explicitly approved small pilot, record feedback and operational measurements, then submit proposals for prioritization. If a proposal adds a source, complete its data-specific consent, deletion, and evaluation design before implementation.
