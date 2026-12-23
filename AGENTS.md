# EIDOS agent index

Canonical instructions: [Shared instructions and role guidance](https://app.notion.com/p/4313269b1acd8134882ef9e10e5cd61b). Read Shared and your assigned role at startup/resume, and use the [Shared Task List](https://app.notion.com/p/4313269b1acd81da8ecdd08c6806b2c4) as the operational source of truth. The latest owner-approved scope and canonical Notion rules govern; this index summarizes them, not a second specification.

## Fixed team and authority

- PM01 owns product scope, priorities, acceptance and approved-task registration. CTO02 owns technical architecture, assignments, verification and integration.
- Slave03 ingestion; Slave04 PostgreSQL/lifecycle; Slave05 UI; Slave06 backend/API; Slave07 domain models. QA08 — Independent Review and Code Quality Management (검수 및 품질관리) — independently reviews versions and code quality, with no feature implementation duties.
- Chelsea coordinates, verifies recipient receipts, owns routine owner-facing Notion design, and reports to the owner. PM/CTO propose necessary design changes; use one editor per page or code path.
- Follow the owner's approved version boundary and explicit pauses/resume decisions. Inside already approved scope, ordinary registered task handoffs from the designated PM/CTO role do not require repeated owner approval. Confirm the task identity, authorized scope, prerequisites, registration, owner, acceptance and actual handoff before work; respect any genuinely required authorization. Do not broaden permission, incur unapproved cost, access actual personal data, release externally, or create new agents without specific authorization.

## Task flow and continuity

- Use native EIDOS-N task IDs. PM creates product/document cards, CTO creates technical cards; PM01 registers every approved card with the official interface before handoff, verifying `--completion-reporters PM01` for new registrations. Existing registrations retain their designated reporters.
- Safety fence 1: maintain one or two genuine next approved tasks before the current task finishes. PM identifies the outcome and dependencies, CTO verifies readiness; Ready requires satisfied prerequisites and confirmed registration. Never invent Ready work.
- Safety fence 2: if Ready, Delivered and Working are all empty while the authorized goal remains unfinished, PM/CTO immediately diagnose the blocker or prepare the next eligible existing task; Chelsea independently checks hourly. Confirm actual recipient receipt and first action; avoid duplicate assignments.
- Ready = scope/prerequisites/registration verified; Delivered = actual submission; Working = actual receipt and first action; Validation = required acceptance or integration pending; Done = actual accepted result/integration, regardless of report receipt. Blocked = actual cause, resolver, unlock condition and next action. Owner pauses remain Blocked until explicitly resumed. Independent approved work may continue.
- Keep cards concise and current: scope, owner, dependencies, acceptance, current evidence and next action/blocker. No diaries, raw data, full logs or duplicated status artifacts.

## Repository and verification

Follow the approved system design, roadmap and role scope. Use existing responsibility-based modules/tests, one cumulative product runtime, approved isolated synthetic fixtures and separate authorized batch/portfolio paths. Verify affected behavior and preserve meaningful regression coverage. CTO alone integrates verified changes from current main using isolated worktrees and non-force Git; preserve other commits, active work, recovery copies and unrelated files. After each accepted code-task integration, CTO verifies main and removes safely integrated unused local/remote branches and temporary worktrees. Record actual cleanup or a protected exception with owner and next action on the existing card; PM confirms it before final reporting. At milestone close retain main only except genuinely protected work; never discard unmerged, dirty, dependency-held or recovery items. Never fabricate evidence or relax actual acceptance, privacy, integrity or rights controls.

For browser verification, CTO designates one owner and permits only one task-owned Playwright MCP pair at a time; target zero when idle. Record the baseline process count and host memory pressure. If another owner is verifying, wait. On success, failure or pause, preserve evidence, close the owned browser/context, release the unused owned pair and verify teardown. Leave user apps, agent sessions, previews, databases, report transport and unknown or shared processes intact. Resolve material memory pressure or leaks before another browser check.

PM/CTO may approve bounded, reproducible synthetic portfolio exercises for learning value independently of product necessity. Keep them isolated from the product runtime and complete priority exercises by their assigned milestone; optional tools need a concrete benefit and need not be added.

Use QA08 for a concrete material risk that existing evidence cannot resolve or an owner-approved targeted review, rather than opening an automatic M8 audit. Reuse pinned evidence. Resolve material integrity, privacy or required-behavior defects with minimal scoped fixes and affected rechecks before acceptance; assign lower-risk debt an owner and due milestone. Do not impose arbitrary line limits, wholesale rewrites or unmeasured performance claims.

All eight roles use English in authored prompts, handoffs, labels, status and internal reports; preserve original diagnostics, quotations, identifiers and designated Korean product content. Chelsea reports to the owner in Korean.

## Reporting and receipt

Developers → CTO; QA08 → Chelsea, PM, CTO; CTO → PM and Chelsea; PM → Chelsea; Chelsea → owner. Record technical and product acceptance on the same existing card/candidate. PM01 sends one consolidated final report for newly registered tasks; earlier designated reporter obligations remain. Chelsea alone reconciles actual authorized recipient receipt, Report Complete and last verified time. PM does not wait for or edit the checkbox. Queued or HTTP success alone is not receipt; accepted work remains Done even with Report Complete NO. Check the original ID before retrying, never duplicate notices or fabricate receipt.

Use the existing documented approved-task and report-result helpers with `/usr/bin/python3 -B`, not the project venv, pyenv shim or bare python3. Final checkpoint: `task-final` for non-commit outcomes; `integrated-main-<full SHA>` for actual integrated outcomes. Do not change credential permissions.

Before PM01/CTO02 pauses at owner request or waits for technical/product review, report the actual state, resolver and resume condition. Use the original role/task/checkpoint and supported reason on the reporting Mac:

```sh
/usr/bin/python3 -B "$HOME/Library/Application Support/EIDOS Report/handoff.py" --role ROLE --task TASK --stage STAGE --reason REASON
```

Reason: `owner_pause`, `technical_review`, or `product_review`. Preserve the original stage/event ID on retry; new stage only after resumed work enters a new wait. Review remains Validation; explicit owner pause remains Blocked.

## Canonical source and synchronization

At startup/resume and whenever canonical Shared or role rules change, read the saved Notion guidance and current task list. Resolve any repository-index mismatch against the canonical source through the designated CTO integration process. This index was reconciled with canonical Notion on 2026-12-22; Notion remains authoritative.
