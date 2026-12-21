"""Durable candidate handoff state, without a live transport or shell entry point.

The caller must independently verify approved-task registration and supply
supported recipient inspection, send, ACK verification and Chelsea alert
adapters. This module never reads or writes the EIDOS Report spool.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sqlite3
from typing import Callable, Iterator, Literal


_TASK = re.compile(r"EIDOS-[1-9][0-9]*\Z")
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_CARD = re.compile(r"https://app\.notion\.com/p/[0-9a-f]{32}\Z")
_ACTION = re.compile(r"[A-Za-z0-9 .,/_:()-]{1,200}\Z")
_DEVELOPERS = frozenset({"Slave03", "Slave04", "Slave05", "Slave06", "Slave07"})
DEFAULT_DATABASE = Path.home() / "Library" / "Application Support" / "EIDOS Candidate Queue" / "candidates.sqlite3"
_NEXT_ACTION = {
    "recipient_busy": "Wait for verified idle and inspect exact draft/turn before retry",
    "active_writer": "Wait for idle; inspect exact draft/turn before retry",
    "unknown_draft": "Reconcile draft with recipient; never submit or overwrite it",
    "missing_readback_id": "Inspect exact recipient turn; do not resend",
    "missing_submission_id": "Inspect recipient turn; do not resend",
    "send_exception": "Inspect exact recipient turn and queue before any further action",
    "ambiguous_send": "Inspect recipient turn; do not resend",
    "interrupted_send": "Inspect exact recipient turn and queue; do not resend",
    "alert_unavailable": "Notify Chelsea through an authorized route and reconcile recipient before retry",
}


@dataclass(frozen=True)
class CandidateKey:
    task_id: str
    candidate_sha: str
    sender: str
    recipient: str = "CTO02"

    def validate(self) -> None:
        if (not _TASK.fullmatch(self.task_id) or not _SHA.fullmatch(self.candidate_sha)
                or self.sender not in _DEVELOPERS or self.recipient != "CTO02"):
            raise ValueError("candidate key must name an approved-task-shaped developer-to-CTO handoff")


@dataclass(frozen=True)
class Probe:
    state: Literal["idle_absent", "busy", "queued", "submitted", "unknown_draft"]
    submission_id: str | None = None


@dataclass(frozen=True)
class SendResult:
    state: Literal["submitted", "active_writer", "queued", "ambiguous"]
    submission_id: str | None = None


@dataclass(frozen=True)
class AckEvidence:
    key: CandidateKey
    submission_id: str
    recipient_message_id: str
    next_action: str


@dataclass(frozen=True)
class DeliveryNotice:
    key: CandidateKey
    reason: str
    next_action: str


class CandidateQueue:
    """One durable record per task/SHA/sender/recipient and no implicit resends."""

    def __init__(self, database: Path | None = None):
        self.database = Path(database or DEFAULT_DATABASE).expanduser().resolve()
        if "EIDOS Report" in self.database.parts:
            raise ValueError("the official reporting directory is not a candidate queue")
        self.database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.database.parent.stat().st_mode & 0o077:
            raise ValueError("candidate queue directory must be private")
        old_umask = os.umask(0o077)
        try:
            with self._connect() as db:
                db.execute("""CREATE TABLE IF NOT EXISTS candidates (
                    task_id TEXT NOT NULL, candidate_sha TEXT NOT NULL,
                    sender TEXT NOT NULL, recipient TEXT NOT NULL,
                    card_url TEXT NOT NULL, message TEXT NOT NULL,
                    state TEXT NOT NULL, submission_id TEXT,
                    last_reason TEXT,
                    PRIMARY KEY (task_id, candidate_sha, sender, recipient)
                )""")
        finally:
            os.umask(old_umask)
        if self.database.stat().st_mode & 0o077:
            raise ValueError("candidate queue file must be private")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.database, timeout=5)
        db.execute("PRAGMA busy_timeout=5000")
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _where(key: CandidateKey) -> tuple[str, str, str, str]:
        return key.task_id, key.candidate_sha, key.sender, key.recipient

    def enqueue(
        self, key: CandidateKey, *, card_url: str, next_action: str,
        approved: Callable[[CandidateKey, str], bool],
    ) -> str:
        """Persist the exact fixed-format text before any transport is invoked."""
        key.validate()
        if not _CARD.fullmatch(card_url) or not _ACTION.fullmatch(next_action):
            raise ValueError("card URL or plain next action is invalid")
        if not approved(key, card_url):
            raise PermissionError("official approved-task registration was not verified")
        message = (f"{key.task_id} candidate {key.candidate_sha} from {key.sender} to CTO02. "
                   f"Review approved card {card_url}. ACK task and next action: {next_action}")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT card_url,message FROM candidates WHERE
                task_id=? AND candidate_sha=? AND sender=? AND recipient=?""", self._where(key)).fetchone()
            if row:
                if row != (card_url, message):
                    raise ValueError("same candidate key conflicts with saved handoff")
            else:
                db.execute("""INSERT INTO candidates VALUES (?,?,?,?,?,?,'pending',NULL,NULL)""",
                           (*self._where(key), card_url, message))
        return message

    def status(self, key: CandidateKey) -> tuple[str, str | None, str | None]:
        key.validate()
        with self._connect() as db:
            row = db.execute("""SELECT state,submission_id,last_reason FROM candidates WHERE
                task_id=? AND candidate_sha=? AND sender=? AND recipient=?""", self._where(key)).fetchone()
        if row is None:
            raise KeyError(key)
        return row

    def notice_for(self, key: CandidateKey) -> DeliveryNotice | None:
        """Recover a durable Chelsea notice after an alert adapter fails."""
        _state, _submission_id, reason = self.status(key)
        if reason not in _NEXT_ACTION:
            return None
        return DeliveryNotice(key, reason, _NEXT_ACTION[reason])

    def _notify(self, key: CandidateKey, alert_chelsea: Callable[[DeliveryNotice], None]) -> None:
        notice = self.notice_for(key)
        assert notice is not None
        try:
            alert_chelsea(notice)
        except Exception:
            # A pending candidate must not proceed if its blocker could not
            # reach Chelsea. Ambiguous/blocked candidates were already fenced.
            if self.status(key)[0] == "pending":
                self._transition(key, "pending", "blocked", None, "alert_unavailable")
            raise

    def _transition(self, key: CandidateKey, expected: str, state: str,
                    submission_id: str | None, reason: str | None) -> None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("""UPDATE candidates SET state=?,submission_id=?,last_reason=? WHERE
                task_id=? AND candidate_sha=? AND sender=? AND recipient=? AND state=?""",
                (state, submission_id, reason, *self._where(key), expected)).rowcount
            if changed != 1:
                raise RuntimeError("candidate state changed concurrently; inspect recipient before any retry")

    def dispatch(
        self, key: CandidateKey, *, inspect: Callable[[CandidateKey, str], Probe],
        send: Callable[[CandidateKey, str], SendResult],
        alert_chelsea: Callable[[DeliveryNotice], None],
    ) -> str:
        """Attempt only from verified idle/absent state; never touch a pane.

        An interrupted or ambiguous send remains blocked for human reconciliation.
        The alert callback must use an authorized non-report-spool Chelsea route.
        """
        state, _, _ = self.status(key)
        if state == "sending":
            # The prior process could have sent the turn before it exited.
            # An attempted restart is never evidence that the turn is absent.
            self._transition(key, "sending", "ambiguous", None, "interrupted_send")
            self._notify(key, alert_chelsea)
            return "ambiguous"
        if state != "pending":
            return state
        with self._connect() as db:
            row = db.execute("""SELECT message FROM candidates WHERE task_id=? AND candidate_sha=?
                AND sender=? AND recipient=?""", self._where(key)).fetchone()
        assert row is not None
        message = row[0]
        probe = inspect(key, message)
        if probe.state == "busy":
            self._transition(key, "pending", "pending", None, "recipient_busy")
            self._notify(key, alert_chelsea)
            return "pending"
        if probe.state in ("queued", "submitted"):
            if not probe.submission_id:
                self._transition(key, "pending", "ambiguous", None, "missing_readback_id")
                self._notify(key, alert_chelsea)
                return "ambiguous"
            self._transition(key, "pending", probe.state, probe.submission_id, "recipient_readback")
            return probe.state
        if probe.state == "unknown_draft":
            self._transition(key, "pending", "blocked", None, "unknown_draft")
            self._notify(key, alert_chelsea)
            return "blocked"
        if probe.state != "idle_absent":
            raise ValueError("unsupported recipient inspection")
        self._transition(key, "pending", "sending", None, None)
        try:
            outcome = send(key, message)
        except Exception:
            self._transition(key, "sending", "ambiguous", None, "send_exception")
            self._notify(key, alert_chelsea)
            return "ambiguous"
        if outcome.state == "active_writer":
            self._transition(key, "sending", "pending", None, "active_writer")
            self._notify(key, alert_chelsea)
            return "pending"
        if outcome.state in ("queued", "submitted"):
            if not outcome.submission_id:
                self._transition(key, "sending", "ambiguous", None, "missing_submission_id")
                self._notify(key, alert_chelsea)
                return "ambiguous"
            self._transition(key, "sending", outcome.state, outcome.submission_id, None)
            return outcome.state
        self._transition(key, "sending", "ambiguous", None, "ambiguous_send")
        self._notify(key, alert_chelsea)
        return "ambiguous"

    def acknowledge(self, evidence: AckEvidence, *, verify: Callable[[AckEvidence], bool]) -> bool:
        """A send result cannot ACK; only verified recipient evidence can."""
        evidence.key.validate()
        if (not evidence.recipient_message_id or not _ACTION.fullmatch(evidence.next_action)
                or not verify(evidence)):
            return False
        state, submission_id, _ = self.status(evidence.key)
        if state == "acknowledged":
            return submission_id == evidence.submission_id
        if state not in ("submitted", "queued") or submission_id != evidence.submission_id:
            return False
        self._transition(evidence.key, state, "acknowledged", submission_id, evidence.recipient_message_id)
        return True
