"""Synthetic transport probes; no live Codex thread or reporting integration."""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.candidate_delivery import (
    AckEvidence,
    CandidateKey,
    CandidateQueue,
    Probe,
    SendResult,
)

KEY = CandidateKey("EIDOS-999", "a" * 40, "Slave04")
CARD = "https://app.notion.com/p/" + "b" * 32
ACTION = "Review exact candidate and report next action"


class SyntheticRecipient:
    """Independent in-test recipient ledger; the queue cannot write its ACKs."""

    def __init__(self):
        self.submissions = {}
        self.acks = {}

    def receive(self, message: str) -> str:
        submission_id = f"submitted-turn-{len(self.submissions) + 1}"
        self.submissions[submission_id] = message
        return submission_id

    def reply(self, submission_id: str, key: CandidateKey) -> AckEvidence:
        message = self.submissions[submission_id]
        assert key.task_id in message and key.candidate_sha in message
        recipient_message_id = f"recipient-ack-{len(self.acks) + 1}"
        next_action = "Review exact candidate"
        self.acks[recipient_message_id] = (submission_id, key, next_action)
        return AckEvidence(key, submission_id, recipient_message_id, next_action)

    def verify(self, receipt: AckEvidence) -> bool:
        return self.acks.get(receipt.recipient_message_id) == (
            receipt.submission_id, receipt.key, receipt.next_action
        )


def _approved(key: CandidateKey, card: str) -> bool:
    return key == KEY and card == CARD


def test_busy_to_idle_duplicate_attempt_has_one_submission_and_recipient_ack(tmp_path: Path):
    unrelated = tmp_path / "unrelated-work.txt"
    unrelated.write_text("leave this alone")
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    queue = CandidateQueue(private / "queue.sqlite3")
    message = queue.enqueue(KEY, card_url=CARD, next_action=ACTION, approved=_approved)
    assert queue.status(KEY) == ("pending", None, None)
    assert private.stat().st_mode & 0o077 == 0
    assert queue.database.stat().st_mode & 0o077 == 0

    send_calls = []
    recipient = SyntheticRecipient()
    alerts = []
    observations = iter((Probe("idle_absent"), Probe("busy"), Probe("idle_absent")))

    def inspect(key, exact_message):
        assert key == KEY and exact_message == message
        return next(observations)

    def send(key, exact_message):
        assert key == KEY and exact_message == message
        # The durable row exists before the transport sees any bytes.
        assert queue.status(KEY)[0] == "sending"
        send_calls.append(exact_message)
        if len(send_calls) == 1:
            return SendResult("active_writer")
        return SendResult("submitted", recipient.receive(exact_message))

    def alert(notice):
        alerts.append(notice)

    assert queue.dispatch(KEY, inspect=inspect, send=send, alert_chelsea=alert) == "pending"
    assert queue.status(KEY) == ("pending", None, "active_writer")
    assert queue.notice_for(KEY).next_action.startswith("Wait for idle")
    assert queue.dispatch(KEY, inspect=inspect, send=send, alert_chelsea=alert) == "pending"
    assert len(send_calls) == 1  # no input to the busy recipient
    assert queue.dispatch(KEY, inspect=inspect, send=send, alert_chelsea=alert) == "submitted"
    assert recipient.submissions == {"submitted-turn-1": message}
    assert queue.dispatch(KEY, inspect=inspect, send=send, alert_chelsea=alert) == "submitted"
    assert len(recipient.submissions) == 1  # duplicate request cannot submit again
    assert [notice.reason for notice in alerts] == ["active_writer", "recipient_busy"]
    assert all(notice.key.task_id == KEY.task_id and notice.next_action for notice in alerts)

    assert not queue.acknowledge(
        AckEvidence(KEY, "submitted-turn-1", "unseen-ack", "Review exact candidate"), verify=recipient.verify
    )
    assert queue.status(KEY)[0] == "submitted"
    evidence = recipient.reply("submitted-turn-1", KEY)
    assert queue.acknowledge(evidence, verify=recipient.verify)
    assert queue.status(KEY) == ("acknowledged", "submitted-turn-1", "recipient-ack-1")
    assert queue.dispatch(KEY, inspect=inspect, send=send, alert_chelsea=alert) == "acknowledged"
    assert unrelated.read_text() == "leave this alone"


def test_ambiguous_queued_and_unknown_draft_never_resend(tmp_path: Path):
    queue = CandidateQueue(tmp_path / "queue.sqlite3")
    alerts = []
    queue.enqueue(KEY, card_url=CARD, next_action=ACTION, approved=_approved)
    calls = []

    def send(_key, _message):
        calls.append(1)
        return SendResult("ambiguous")

    assert queue.dispatch(KEY, inspect=lambda *_: Probe("idle_absent"), send=send,
                          alert_chelsea=alerts.append) == "ambiguous"
    assert queue.dispatch(KEY, inspect=lambda *_: Probe("idle_absent"), send=send,
                          alert_chelsea=alerts.append) == "ambiguous"
    assert calls == [1] and alerts[0].reason == "ambiguous_send"

    queued = CandidateKey("EIDOS-1000", "c" * 40, "Slave03")
    queue.enqueue(queued, card_url=CARD, next_action=ACTION, approved=lambda *_: True)
    assert queue.dispatch(queued, inspect=lambda *_: Probe("queued", "queued-turn-1"), send=send,
                          alert_chelsea=alerts.append) == "queued"
    assert queue.dispatch(queued, inspect=lambda *_: Probe("idle_absent"), send=send,
                          alert_chelsea=alerts.append) == "queued"
    assert calls == [1]

    draft = CandidateKey("EIDOS-1001", "d" * 40, "Slave05")
    queue.enqueue(draft, card_url=CARD, next_action=ACTION, approved=lambda *_: True)
    assert queue.dispatch(draft, inspect=lambda *_: Probe("unknown_draft"), send=send,
                          alert_chelsea=alerts.append) == "blocked"
    assert queue.dispatch(draft, inspect=lambda *_: Probe("idle_absent"), send=send,
                          alert_chelsea=alerts.append) == "blocked"
    assert calls == [1] and alerts[-1].reason == "unknown_draft"


def test_rejects_unapproved_or_shell_like_payload_and_official_spool(tmp_path: Path):
    queue = CandidateQueue(tmp_path / "queue.sqlite3")
    with pytest.raises(PermissionError):
        queue.enqueue(KEY, card_url=CARD, next_action=ACTION, approved=lambda *_: False)
    with pytest.raises(ValueError):
        queue.enqueue(KEY, card_url=CARD, next_action="$(touch /tmp/unsafe)", approved=_approved)
    with pytest.raises(ValueError):
        CandidateQueue(tmp_path / "EIDOS Report" / "queue.sqlite3")
    with pytest.raises(KeyError):
        queue.status(KEY)


def test_full_key_is_unique_and_conflicting_requeue_fails_closed(tmp_path: Path):
    queue = CandidateQueue(tmp_path / "queue.sqlite3")
    message = queue.enqueue(KEY, card_url=CARD, next_action=ACTION, approved=_approved)
    assert queue.enqueue(KEY, card_url=CARD, next_action=ACTION, approved=_approved) == message
    with pytest.raises(ValueError, match="conflicts"):
        queue.enqueue(KEY, card_url=CARD, next_action="Inspect different candidate", approved=_approved)
    other_sha = CandidateKey(KEY.task_id, "b" * 40, KEY.sender)
    queue.enqueue(other_sha, card_url=CARD, next_action=ACTION, approved=lambda *_: True)
    assert queue.status(KEY)[0] == queue.status(other_sha)[0] == "pending"
    with pytest.raises(ValueError, match="candidate key"):
        queue.enqueue(CandidateKey(KEY.task_id, "short", KEY.sender),
                      card_url=CARD, next_action=ACTION, approved=lambda *_: True)


def test_interrupted_inflight_send_becomes_ambiguous_without_resend(tmp_path: Path):
    queue = CandidateQueue(tmp_path / "queue.sqlite3")
    queue.enqueue(KEY, card_url=CARD, next_action=ACTION, approved=_approved)
    # A process can stop after the durable sending marker and before recording
    # whether the external service accepted the turn.
    queue._transition(KEY, "pending", "sending", None, None)
    alerts = []
    sent = []
    assert queue.dispatch(
        KEY, inspect=lambda *_: Probe("idle_absent"),
        send=lambda *_: sent.append(1), alert_chelsea=alerts.append,
    ) == "ambiguous"
    assert sent == []
    assert queue.status(KEY) == ("ambiguous", None, "interrupted_send")
    assert alerts[0].reason == "interrupted_send"
    assert "do not resend" in alerts[0].next_action


def test_failed_chelsea_adapter_leaves_recoverable_notice(tmp_path: Path):
    queue = CandidateQueue(tmp_path / "queue.sqlite3")
    queue.enqueue(KEY, card_url=CARD, next_action=ACTION, approved=_approved)

    def unavailable(_notice):
        raise RuntimeError("Chelsea route unavailable")

    with pytest.raises(RuntimeError, match="Chelsea route unavailable"):
        queue.dispatch(KEY, inspect=lambda *_: Probe("unknown_draft"),
                       send=lambda *_: pytest.fail("must not send"), alert_chelsea=unavailable)
    assert queue.status(KEY) == ("blocked", None, "unknown_draft")
    notice = CandidateQueue(queue.database).notice_for(KEY)
    assert notice.key == KEY
    assert notice.reason == "unknown_draft"
    assert "never submit" in notice.next_action


def test_failed_busy_alert_blocks_later_send(tmp_path: Path):
    queue = CandidateQueue(tmp_path / "queue.sqlite3")
    queue.enqueue(KEY, card_url=CARD, next_action=ACTION, approved=_approved)
    sent = []

    def unavailable(_notice):
        raise RuntimeError("Chelsea route unavailable")

    with pytest.raises(RuntimeError, match="Chelsea route unavailable"):
        queue.dispatch(KEY, inspect=lambda *_: Probe("busy"),
                       send=lambda *_: sent.append(1), alert_chelsea=unavailable)
    assert queue.status(KEY) == ("blocked", None, "alert_unavailable")
    assert queue.dispatch(KEY, inspect=lambda *_: Probe("idle_absent"),
                          send=lambda *_: sent.append(1), alert_chelsea=unavailable) == "blocked"
    assert sent == []
    assert "Notify Chelsea" in queue.notice_for(KEY).next_action
