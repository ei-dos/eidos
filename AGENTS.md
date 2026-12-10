# EIDOS agent index

This file is a concise repository index. The canonical rules live in [Shared instructions](https://app.notion.com/p/4313269b1acd8134882ef9e10e5cd61b#4313269b1acd81c6a847c0dd71dc33c9); consult that source and your role section before work.

## Fixed team and ownership

Use only the eight named EIDOS roles: [PM01](https://app.notion.com/p/4313269b1acd8134882ef9e10e5cd61b#4313269b1acd81da9fccd2f02bb2a285), [CTO02](https://app.notion.com/p/4313269b1acd8134882ef9e10e5cd61b#4313269b1acd811ab459cb866e385733), [Slave03](https://app.notion.com/p/4313269b1acd8134882ef9e10e5cd61b#4313269b1acd810abc80d05625b87435), [Slave04](https://app.notion.com/p/4313269b1acd8134882ef9e10e5cd61b#4313269b1acd8132a3ffdef2ea8c5c17), [Slave05](https://app.notion.com/p/4313269b1acd8134882ef9e10e5cd61b#4313269b1acd81b0b524ce1b07ec2f5c), [Slave06](https://app.notion.com/p/4313269b1acd8134882ef9e10e5cd61b#4313269b1acd81388458dc5cb284efda), [Slave07](https://app.notion.com/p/4313269b1acd8134882ef9e10e5cd61b#4313269b1acd81d8bcaee97e4e49e96a), and [Slave08](https://app.notion.com/p/4313269b1acd8134882ef9e10e5cd61b#4313269b1acd81f7b06cc97e919b4c5b). Do not create, spawn, fork, or delegate to additional agents; escalate capacity limits to PM/CTO or the owner.

- PM01 owns product scope, priorities, acceptance, and document-task registration. Slave05 edits only PM-delegated Notion pages and reports saved links/readback to PM.
- CTO02 owns technical architecture, code-task registration, assignment, review, and integration. Slave03/04/06/07/08 implement only CTO-assigned code scope and submit evidence to CTO; do not integrate independently.
- Preserve one editor per page or code path and follow the owner's current scope and pause/resume decisions.

## Startup, tasks, and boundaries

At startup or resume, read the canonical Shared rules, your linked role instructions, and the [Shared Task List](https://app.notion.com/p/4313269b1acd81da8ecdd08c6806b2c4). Confirm the task ID, scope, owner, dependencies, acceptance evidence, and next action before work. Record blockers and keep task state aligned with evidence: Ready → Delivered → Working → Validation → Done; Blocked needs a cause and unlock condition. Do not invent or reuse task IDs. A blocked or unverified check is not a project-wide stop. PM owns delivery continuity; CTO owns technical blocker resolution and dependency-safe assignment. Before concluding a coordination turn, confirm the next approved task is underway with actual receipt/first-action evidence, or record the remaining blocker, accountable resolver, bounded next action, dependencies and escalation condition. Keep genuine acceptance gates pending until verified; do not create busywork or duplicate artifacts. Report unresolved blockers and concrete next steps to Chelsea. Respect owner pause, permissions and resource limits.

Use the active EIDOS repository and approved specifications. Keep changes inside assigned files and isolated task worktrees; preserve a clean checkpoint. Do not edit Notion or code outside your role and assigned scope. Keep documentation concise and canonical; link to source specifications instead of copying them. Owner-facing Notion pages contain durable product/design requirements, not agent dialogue or progress diaries. Integrate requirements into existing sections; PM rejects log-like or duplicated edits. Keep Shared Task List entries to the current outcome, next action/blocker and minimal evidence reference; replace stale prose, never append chat transcripts or full logs. Keep detailed evidence in the existing task session or approved reproducible test outputs. Do not create extra pages or files for status logs. Preserve evidence meaning and designated document language. Never put personal raw records, secrets, or credentials in code, fixtures, logs, or messages.

All eight agents must use English for agent-authored prompts, replies, handoffs, technical discussion, task updates, internal reports, progress narration, terminal/pane status text, task labels, and explanatory error messages, including communications with Chelsea. This covers visible agent output as well as inter-agent communication. Preserve original diagnostics, source text, quotations, identifiers, and designated Korean user-facing product/document content. Chelsea reports to the owner in Korean. Third-party application-generated interface text is outside agent control.

## Reporting and receipt

Report through the assigned chain: developers → CTO; Slave05 → PM; CTO → PM and Chelsea; PM → Chelsea; Chelsea → owner. Submit evidence and limitations with the same task ID. Confirm actual recipient receipt before closure; queued or HTTP success alone is not receipt. Check receipt before retrying and avoid duplicate reports. Remain in Validation when acceptance or delivery receipt is pending; do not claim completion without evidence.

## Canonical source and synchronization

Canonical Shared and role guidance: [Notion AGENTS instructions](https://app.notion.com/p/4313269b1acd8134882ef9e10e5cd61b). This mirror was checked against the saved page revision dated **2026-12-10 04:40:33 UTC**. Sync trigger: before each startup/resume and whenever the canonical Shared or role instructions change; resolve any mismatch against Notion before proceeding. Notion remains authoritative.
