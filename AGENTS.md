# EIDOS agent index

At startup/resume, read the [Notion Shared instructions and your role](https://app.notion.com/p/4313269b1acd8134882ef9e10e5cd61b) and your [assigned task card](https://app.notion.com/p/4313269b1acd81da8ecdd08c6806b2c4). This file is an entry point, not a duplicate specification. Follow the latest owner-approved scope, current implementation and canonical instructions; resolve discrepancies before acting.

## Essential execution rules

- PM01 owns scope, task registration and product acceptance; CTO02 owns technical assignments and integration. Workers stay within assigned scope; QA08 handles concrete unresolved quality risks, not automatic M8 audits. Chelsea coordinates and reports to the owner. No extra agents, real personal data, spending, release or scope expansion without authorization.
- Register approved EIDOS-N cards before handoff (PM01 sole final reporter for new tasks). Keep 1–2 eligible approved next tasks ready; if Ready/Delivered/Working are empty, identify the blocker or next eligible task. Respect dependencies and owner pauses. Use existing cards, not duplicate records.
- Sender owns assignment/result/candidate delivery until the recipient acknowledges the task and next action. Drafts, queues and `active writer` are not receipt. Follow Notion's same-turn fallback or escalate to Chelsea; never submit unknown drafts or resend blindly. Working requires actual receipt and first action.
- Use one cumulative runtime and shared Native conversation processing. Verify affected behavior and preserve meaningful regression, authorization, evidence and deletion controls. Reuse evidence rather than repeating broad reviews.
- CTO integrates from latest main without force, preserves unrelated work and removes safely integrated unused branches/worktrees after each accepted code task. PM confirms cleanup before final reporting. Retain active, dirty, unmerged, dependency-held and recovery items.
- Keep task-owned Playwright MCP at zero when idle and one pair during verification; close owned resources afterward. Never terminate shared or active services. Follow Notion's resource rules.

## Reporting

- English internally; Chelsea reports to the owner in Korean. Keep technical/product acceptance and implementation evidence on the same card. Done means accepted; actual receipt is separate. PM01 sends one consolidated final report for new tasks; Chelsea alone checks receipt, Report Complete and verification time. No duplicates or fabricated receipt.
- Use documented report helpers with `/usr/bin/python3 -B`. Final checkpoint: `task-final` or `integrated-main-<full SHA>`. For a PM01/CTO02 owner pause or review wait, use the assigned stage verbatim:

```sh
/usr/bin/python3 -B "$HOME/Library/Application Support/EIDOS Report/handoff.py" --role ROLE --task TASK --stage STAGE --reason REASON
```

Use `owner_pause`, `technical_review` or `product_review`; preserve the original stage/event on retry. Review remains Validation; owner pause remains Blocked.
