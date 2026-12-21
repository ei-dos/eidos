# Internal candidate delivery queue

This is an **inactive internal library**, separate from the EIDOS product runtime
and the official EIDOS Report spool. It accepts only approved developer-to-CTO
candidate identities: native task ID, full commit SHA, Slave03–07 sender, and
CTO02 recipient. The queue stores a fixed plain-text card pointer and exact
handoff text before a transport adapter can send. Its default SQLite location
is `~/Library/Application Support/EIDOS Candidate Queue/candidates.sqlite3`;
the directory and database are private. No code here runs shell commands,
reads credentials, opens a tmux pane, merges Git, or writes a report.

The calling workflow must verify the official PM01 approved-task registration
and supply these separately reviewed adapters:

- `approved`: read-only registration check for the exact task and sender.
- `inspect`: supported readback of the recipient thread and exact draft/turn.
- `send`: supported agent message route, only after `idle_absent` inspection.
- `alert_chelsea`: authorized Chelsea route with task, blocker and next action.
- `verify`: actual recipient ACK readback containing the task, submission and
  next action. A send response, queued turn or local flag cannot create ACK.

An `active_writer` result leaves the candidate pending. A busy pane is never
written. Queued and submitted turns cannot be resent. Unknown drafts and
ambiguous sends block automatic retry; an interrupted `sending` row becomes
ambiguous on the next dispatch. The operator must reconcile the exact turn and
Chelsea alert before any manual recovery. If the alert route fails, the
blocker and next action remain available through `notice_for()` for manual
delivery; a pending candidate becomes blocked rather than sending later without
the alert. This library intentionally has no
live adapter or CLI that could silently activate it.

The synthetic test uses a disposable private SQLite file and an independent
fake recipient ledger. It exercises active-writer, busy-to-idle, duplicate
dispatch, one accepted submission, and a recipient-origin ACK. This is
**simulation evidence**, not a claim that the real CTO thread or Chelsea route
has been activated. To run it:

```sh
PYTHONPATH=. python3 -m pytest -q tests/candidate_delivery/test_queue.py
```
