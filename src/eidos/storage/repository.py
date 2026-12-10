"""PostgreSQL repository for validated M1 conversations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from collections.abc import Sequence
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import JSON, Engine, bindparam, create_engine, text

from eidos.ingestion.parser import IngestedConversation, QuarantineRecord


@dataclass(frozen=True)
class ImportResult:
    """Outcome of a tenant-scoped import or replay."""

    import_id: UUID
    status: str
    replayed: bool
    quarantine_reason: str | None = None


@dataclass(frozen=True)
class QuarantineResult:
    """Outcome for a persisted parser-level quarantine record."""

    record_id: UUID
    status: Literal["stored", "replayed"]
    replayed: bool


class PostgresRepository:
    """Persist imports under an authenticated tenant supplied by the caller."""

    def __init__(self, engine: Engine | str) -> None:
        self._engine = create_engine(engine, pool_pre_ping=True) if isinstance(engine, str) else engine

    def import_conversation(self, tenant_id: str, conversation: IngestedConversation) -> ImportResult:
        tenant_id = _required_tenant(tenant_id)
        provenance = conversation.provenance
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            lock_key = "\x1f".join((tenant_id, provenance.source_id, provenance.source_revision))
            connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
                {"lock_key": lock_key},
            )
            previous_quarantine = connection.execute(
                text(
                    "SELECT import_id FROM eidos_imports WHERE tenant_id = :tenant_id "
                    "AND source_id = :source_id AND source_revision = :source_revision "
                    "AND source_sha256 = :source_sha256 AND status = 'quarantined'"
                ),
                {
                    "tenant_id": tenant_id,
                    "source_id": provenance.source_id,
                    "source_revision": provenance.source_revision,
                    "source_sha256": provenance.source_sha256_utf8,
                },
            ).scalar_one_or_none()
            if previous_quarantine:
                return ImportResult(previous_quarantine, "quarantined", True, "conflicting source identity")

            existing = connection.execute(
                text(
                    "SELECT import_id, source_sha256 FROM eidos_imports "
                    "WHERE tenant_id = :tenant_id AND source_id = :source_id "
                    "AND source_revision = :source_revision AND status = 'accepted'"
                ),
                {
                    "tenant_id": tenant_id,
                    "source_id": provenance.source_id,
                    "source_revision": provenance.source_revision,
                },
            ).mappings().first()
            if existing:
                if existing["source_sha256"] == provenance.source_sha256_utf8:
                    return ImportResult(existing["import_id"], "accepted", True)
                return self._quarantine_conflict(connection, tenant_id, conversation)

            import_id = uuid4()
            connection.execute(
                text(
                    "INSERT INTO eidos_imports (tenant_id, import_id, source_id, source_revision, source_kind, "
                    "source_locator, source_sha256, import_intent, contract_version, parser_version, conversation_id, status) "
                    "VALUES (:tenant_id, :import_id, :source_id, :source_revision, :source_kind, :source_locator, "
                    ":source_sha256, :import_intent, :contract_version, :parser_version, :conversation_id, 'accepted')"
                ),
                {
                    "tenant_id": tenant_id,
                    "import_id": import_id,
                    "source_id": provenance.source_id,
                    "source_revision": provenance.source_revision,
                    "source_kind": provenance.source_kind,
                    "source_locator": provenance.source_locator,
                    "source_sha256": provenance.source_sha256_utf8,
                    "import_intent": provenance.import_intent,
                    "contract_version": provenance.contract_version,
                    "parser_version": provenance.parser_version,
                    "conversation_id": conversation.conversation_id,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO eidos_conversations (tenant_id, import_id, conversation_id) "
                    "VALUES (:tenant_id, :import_id, :conversation_id)"
                ),
                {"tenant_id": tenant_id, "import_id": import_id, "conversation_id": conversation.conversation_id},
            )
            self._insert_messages(connection, tenant_id, import_id, conversation)
            self._insert_evidence(connection, tenant_id, import_id, conversation)
            self._insert_quarantined_evidence(connection, tenant_id, import_id, conversation)
            return ImportResult(import_id, "accepted", False)

    def persist_parser_quarantines(
        self, tenant_id: str, records: Sequence[QuarantineRecord]
    ) -> tuple[QuarantineResult, ...]:
        """Persist parser quarantine results without imports, preserving input order."""
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            return tuple(self._record_quarantine(connection, tenant_id, record) for record in records)

    @staticmethod
    def _record_quarantine(connection: Any, tenant_id: str, record: QuarantineRecord) -> QuarantineResult:
        record_id = uuid4()
        if record.source_sha256_utf8:
            inserted = connection.execute(
                text(
                    "INSERT INTO eidos_parser_quarantine_records "
                    "(tenant_id, quarantine_record_id, source_id, source_revision, source_sha256_utf8, reason) "
                    "VALUES (:tenant_id, :record_id, :source_id, :source_revision, :digest, :reason) "
                    "ON CONFLICT (tenant_id, source_sha256_utf8, source_id, source_revision) "
                    "WHERE source_sha256_utf8 <> '' DO NOTHING "
                    "RETURNING quarantine_record_id"
                ),
                {
                    "tenant_id": tenant_id,
                    "record_id": record_id,
                    "source_id": record.source_id,
                    "source_revision": record.source_revision,
                    "digest": record.source_sha256_utf8,
                    "reason": record.reason,
                },
            ).scalar_one_or_none()
            if inserted is not None:
                return QuarantineResult(inserted, "stored", False)
            existing_id = connection.execute(
                text(
                    "SELECT quarantine_record_id FROM eidos_parser_quarantine_records "
                    "WHERE tenant_id = :tenant_id AND source_sha256_utf8 = :digest "
                    "AND source_id IS NOT DISTINCT FROM :source_id "
                    "AND source_revision IS NOT DISTINCT FROM :source_revision"
                ),
                {
                    "tenant_id": tenant_id,
                    "digest": record.source_sha256_utf8,
                    "source_id": record.source_id,
                    "source_revision": record.source_revision,
                },
            ).scalar_one()
            return QuarantineResult(existing_id, "replayed", True)

        connection.execute(
            text(
                "INSERT INTO eidos_parser_quarantine_records "
                "(tenant_id, quarantine_record_id, source_id, source_revision, source_sha256_utf8, reason) "
                "VALUES (:tenant_id, :record_id, :source_id, :source_revision, :digest, :reason)"
            ),
            {
                "tenant_id": tenant_id,
                "record_id": record_id,
                "source_id": record.source_id,
                "source_revision": record.source_revision,
                "digest": record.source_sha256_utf8,
                "reason": record.reason,
            },
        )
        return QuarantineResult(record_id, "stored", False)

    def get_parser_quarantine(self, tenant_id: str, record_id: UUID) -> QuarantineRecord | None:
        """Read one parser quarantine under the same tenant boundary."""
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            row = connection.execute(
                text(
                    "SELECT source_id, source_revision, source_sha256_utf8, reason "
                    "FROM eidos_parser_quarantine_records "
                    "WHERE tenant_id = :tenant_id AND quarantine_record_id = :record_id"
                ),
                {"tenant_id": tenant_id, "record_id": record_id},
            ).mappings().first()
            return QuarantineRecord(**{
                "source_id": row["source_id"],
                "source_revision": row["source_revision"],
                "source_sha256_utf8": row["source_sha256_utf8"],
                "reason": row["reason"],
            }) if row else None

    def delete_parser_quarantine(self, tenant_id: str, record_id: UUID) -> bool:
        """Delete one parser quarantine under the same tenant boundary."""
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            deleted = connection.execute(
                text(
                    "DELETE FROM eidos_parser_quarantine_records "
                    "WHERE tenant_id = :tenant_id AND quarantine_record_id = :record_id"
                ),
                {"tenant_id": tenant_id, "record_id": record_id},
            )
            return deleted.rowcount == 1

    def _quarantine_conflict(self, connection: Any, tenant_id: str, conversation: IngestedConversation) -> ImportResult:
        provenance = conversation.provenance
        import_id = uuid4()
        reason = "conflicting payload for existing source ID and revision"
        connection.execute(
            text(
                "INSERT INTO eidos_imports (tenant_id, import_id, source_id, source_revision, source_kind, "
                "source_locator, source_sha256, import_intent, contract_version, parser_version, conversation_id, status, quarantine_reason) "
                "VALUES (:tenant_id, :import_id, :source_id, :source_revision, :source_kind, :source_locator, "
                ":source_sha256, :import_intent, :contract_version, :parser_version, :conversation_id, 'quarantined', :reason)"
            ),
            {
                "tenant_id": tenant_id,
                "import_id": import_id,
                "source_id": provenance.source_id,
                "source_revision": provenance.source_revision,
                "source_kind": provenance.source_kind,
                "source_locator": provenance.source_locator,
                "source_sha256": provenance.source_sha256_utf8,
                "import_intent": provenance.import_intent,
                "contract_version": provenance.contract_version,
                "parser_version": provenance.parser_version,
                "conversation_id": conversation.conversation_id,
                "reason": reason,
            },
        )
        connection.execute(
            text(
                "INSERT INTO eidos_quarantine_records "
                "(tenant_id, import_id, record_order, reason) VALUES (:tenant_id, :import_id, 0, :reason)"
            ),
            {"tenant_id": tenant_id, "import_id": import_id, "reason": reason},
        )
        return ImportResult(import_id, "quarantined", False, reason)

    @staticmethod
    def _insert_messages(connection: Any, tenant_id: str, import_id: UUID, conversation: IngestedConversation) -> None:
        for message in conversation.messages:
            known = message.source_time_utc is not None
            connection.execute(
                text(
                    "INSERT INTO eidos_messages (tenant_id, import_id, conversation_id, source_message_id, message_order, "
                    "role, locator, source_time_original, source_time_zone, source_time_utc, source_time_state) "
                    "VALUES (:tenant_id, :import_id, :conversation_id, :source_message_id, :message_order, :role, :locator, "
                    ":source_time_original, :source_time_zone, :source_time_utc, :source_time_state)"
                ),
                {
                    "tenant_id": tenant_id,
                    "import_id": import_id,
                    "conversation_id": conversation.conversation_id,
                    "source_message_id": message.source_message_id,
                    "message_order": message.order,
                    "role": message.role,
                    "locator": message.locator,
                    "source_time_original": message.source_time_original,
                    "source_time_zone": message.source_time_zone,
                    "source_time_utc": _parse_utc(message.source_time_utc),
                    "source_time_state": "known" if known else "unknown",
                },
            )
            for part_order, part in enumerate(message.content_parts):
                connection.execute(
                    text(
                        "INSERT INTO eidos_content_parts (tenant_id, import_id, source_message_id, content_part_id, "
                        "part_order, part_type, text_content, part_data) VALUES (:tenant_id, :import_id, :source_message_id, "
                        ":content_part_id, :part_order, :part_type, :text_content, :part_data)"
                    ).bindparams(bindparam("part_data", type_=JSON)),
                    {
                        "tenant_id": tenant_id,
                        "import_id": import_id,
                        "source_message_id": message.source_message_id,
                        "content_part_id": part["content_part_id"],
                        "part_order": part_order,
                        "part_type": part["type"],
                        "text_content": part.get("text", ""),
                        "part_data": dict(part),
                    },
                )

    @staticmethod
    def _insert_evidence(connection: Any, tenant_id: str, import_id: UUID, conversation: IngestedConversation) -> None:
        for span in conversation.evidence_spans:
            message = next(m for m in conversation.messages if m.source_message_id == span.source_message_id)
            part = next(p for p in message.content_parts if p["content_part_id"] == span.content_part_id)
            exact = part.get("text", "")[span.start : span.end]
            if exact != span.text or sha256(exact.encode("utf-8")).hexdigest() != span.sha256_utf8:
                raise ValueError(f"evidence span failed storage validation: {span.evidence_id}")
            if message.role != "user":
                raise ValueError(f"non-user evidence cannot be persisted: {span.evidence_id}")
            connection.execute(
                text(
                    "INSERT INTO eidos_evidence_spans (tenant_id, import_id, evidence_id, source_message_id, source_role, content_part_id, "
                    "start_offset, end_offset, exact_text, text_sha256) VALUES (:tenant_id, :import_id, :evidence_id, "
                    ":source_message_id, 'user', :content_part_id, :start_offset, :end_offset, :exact_text, :text_sha256)"
                ),
                {
                    "tenant_id": tenant_id,
                    "import_id": import_id,
                    "evidence_id": span.evidence_id,
                    "source_message_id": span.source_message_id,
                    "content_part_id": span.content_part_id,
                    "start_offset": span.start,
                    "end_offset": span.end,
                    "exact_text": span.text,
                    "text_sha256": span.sha256_utf8,
                },
            )

    @staticmethod
    def _insert_quarantined_evidence(connection: Any, tenant_id: str, import_id: UUID, conversation: IngestedConversation) -> None:
        for order, item in enumerate(conversation.quarantined_evidence):
            connection.execute(
                text(
                    "INSERT INTO eidos_quarantine_records (tenant_id, import_id, record_order, evidence_id, "
                    "source_message_id, content_part_id, reason) VALUES (:tenant_id, :import_id, :record_order, "
                    ":evidence_id, :source_message_id, :content_part_id, :reason)"
                ),
                {
                    "tenant_id": tenant_id,
                    "import_id": import_id,
                    "record_order": order,
                    "evidence_id": item.evidence_id,
                    "source_message_id": item.source_message_id,
                    "content_part_id": item.content_part_id,
                    "reason": item.reason,
                },
            )

    def delete_import(self, tenant_id: str, import_id: UUID) -> bool:
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            result = connection.execute(
                text("DELETE FROM eidos_imports WHERE tenant_id = :tenant_id AND import_id = :import_id"),
                {"tenant_id": tenant_id, "import_id": import_id},
            )
            return result.rowcount == 1

    def get_import(self, tenant_id: str, import_id: UUID) -> dict[str, Any] | None:
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            imported = connection.execute(
                text("SELECT * FROM eidos_imports WHERE tenant_id = :tenant_id AND import_id = :import_id"),
                {"tenant_id": tenant_id, "import_id": import_id},
            ).mappings().first()
            if imported is None:
                return None
            messages = connection.execute(
                text(
                    "SELECT m.*, p.content_part_id, p.part_order, p.part_type, p.text_content, p.part_data "
                    "FROM eidos_messages AS m LEFT JOIN eidos_content_parts AS p USING (tenant_id, import_id, source_message_id) "
                    "WHERE m.tenant_id = :tenant_id AND m.import_id = :import_id ORDER BY m.message_order, p.part_order"
                ),
                {"tenant_id": tenant_id, "import_id": import_id},
            ).mappings().all()
            evidence = connection.execute(
                text("SELECT * FROM eidos_evidence_spans WHERE tenant_id = :tenant_id AND import_id = :import_id ORDER BY evidence_id"),
                {"tenant_id": tenant_id, "import_id": import_id},
            ).mappings().all()
            quarantine = connection.execute(
                text("SELECT * FROM eidos_quarantine_records WHERE tenant_id = :tenant_id AND import_id = :import_id ORDER BY record_order"),
                {"tenant_id": tenant_id, "import_id": import_id},
            ).mappings().all()
            return {"import": dict(imported), "messages": [dict(row) for row in messages],
                    "evidence": [dict(row) for row in evidence], "quarantine": [dict(row) for row in quarantine]}


def _set_tenant(connection: Any, tenant_id: str) -> None:
    connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant_id, true)"), {"tenant_id": tenant_id})


def _required_tenant(tenant_id: str) -> str:
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise ValueError("tenant_id must be a non-empty trusted tenant identifier")
    return tenant_id


def _parse_utc(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))
