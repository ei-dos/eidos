"""Independent synthetic PostgreSQL baseline and durable consumer state."""

from __future__ import annotations

import os
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

BASELINE_DSN = os.environ.get(
    "BASELINE_DSN", "postgresql://postgres@baseline:5432/eidos_synthetic_baseline"
)
SINK_DSN = os.environ.get(
    "SINK_DSN", "postgresql://postgres@sink:5432/eidos_synthetic_sink"
)


def connect(dsn: str) -> psycopg.Connection[Any]:
    return psycopg.connect(dsn, connect_timeout=10)


def initialize_baseline(events: list[dict[str, Any]]) -> None:
    with connect(BASELINE_DSN) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS baseline_event (
                event_id text PRIMARY KEY,
                object_id text NOT NULL,
                event_sequence integer NOT NULL,
                payload jsonb NOT NULL,
                UNIQUE (object_id, event_sequence)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS baseline_projection (
                object_id text PRIMARY KEY,
                event_sequence integer NOT NULL,
                payload jsonb NOT NULL
            )
            """
        )
        if connection.execute("SELECT count(*) FROM baseline_event").fetchone()[0]:
            raise RuntimeError("baseline already contains rows; use a fresh isolated project")
        for event in sorted(events, key=lambda item: item["sequence"]):
            connection.execute(
                "INSERT INTO baseline_event VALUES (%s, %s, %s, %s)",
                (event["event_id"], event["object_id"], event["sequence"], Jsonb(event)),
            )
            connection.execute(
                """
                INSERT INTO baseline_projection VALUES (%s, %s, %s)
                ON CONFLICT (object_id) DO UPDATE
                SET event_sequence = EXCLUDED.event_sequence, payload = EXCLUDED.payload
                """,
                (event["object_id"], event["sequence"], Jsonb(event)),
            )


def initialize_sink() -> None:
    with connect(SINK_DSN) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS consumer_inbox (
                event_id text PRIMARY KEY,
                object_id text NOT NULL,
                event_sequence integer NOT NULL,
                payload jsonb NOT NULL,
                delivery_count integer NOT NULL DEFAULT 1,
                applied boolean NOT NULL DEFAULT false,
                UNIQUE (object_id, event_sequence)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS consumer_projection (
                object_id text PRIMARY KEY,
                event_sequence integer NOT NULL,
                next_expected integer NOT NULL,
                payload jsonb NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS consumer_delivery (
                delivery_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                event_id text NOT NULL,
                event_sequence integer NOT NULL,
                kafka_offset bigint NOT NULL,
                received_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS consumer_applied (
                apply_order bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                event_id text NOT NULL UNIQUE,
                object_id text NOT NULL,
                event_sequence integer NOT NULL,
                UNIQUE (object_id, event_sequence)
            )
            """
        )
        existing = connection.execute("SELECT count(*) FROM consumer_inbox").fetchone()[0]
        if existing:
            raise RuntimeError("sink already has rows; use a fresh isolated project")


def persist_delivery(event: dict[str, Any], kafka_offset: int) -> dict[str, int]:
    """Persist before offset commit; apply only a contiguous sequence."""
    with connect(SINK_DSN) as connection:
        inserted = connection.execute(
            """
            INSERT INTO consumer_inbox
                (event_id, object_id, event_sequence, payload)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (event_id) DO NOTHING
            RETURNING event_id
            """,
            (event["event_id"], event["object_id"], event["sequence"], Jsonb(event)),
        ).fetchone()
        is_duplicate = inserted is None
        if is_duplicate:
            existing = connection.execute(
                "SELECT payload FROM consumer_inbox WHERE event_id = %s",
                (event["event_id"],),
            ).fetchone()
            if existing is None or existing[0] != event:
                raise ValueError("duplicate event ID has different bytes")
            connection.execute(
                "UPDATE consumer_inbox SET delivery_count = delivery_count + 1 WHERE event_id = %s",
                (event["event_id"],),
            )
        connection.execute(
            "INSERT INTO consumer_delivery (event_id, event_sequence, kafka_offset) VALUES (%s, %s, %s)",
            (event["event_id"], event["sequence"], kafka_offset),
        )
        connection.execute(
            """
            INSERT INTO consumer_projection (object_id, event_sequence, next_expected, payload)
            VALUES (%s, 0, 1, '{}'::jsonb) ON CONFLICT (object_id) DO NOTHING
            """,
            (event["object_id"],),
        )
        applied = 0
        while True:
            cursor = connection.execute(
                "SELECT next_expected FROM consumer_projection WHERE object_id = %s FOR UPDATE",
                (event["object_id"],),
            ).fetchone()
            expected = cursor[0]
            ready = connection.execute(
                """
                SELECT event_id, payload FROM consumer_inbox
                WHERE object_id = %s AND event_sequence = %s AND applied = false
                """,
                (event["object_id"], expected),
            ).fetchone()
            if ready is None:
                break
            event_id, payload = ready
            connection.execute(
                """
                UPDATE consumer_projection
                SET event_sequence = %s, next_expected = %s, payload = %s
                WHERE object_id = %s
                """,
                (expected, expected + 1, Jsonb(payload), event["object_id"]),
            )
            connection.execute(
                "UPDATE consumer_inbox SET applied = true WHERE event_id = %s", (event_id,)
            )
            connection.execute(
                "INSERT INTO consumer_applied (event_id, object_id, event_sequence) VALUES (%s, %s, %s)",
                (event_id, event["object_id"], expected),
            )
            applied += 1
        return {"duplicate": int(is_duplicate), "applied": applied}


def comparison() -> dict[str, Any]:
    with connect(BASELINE_DSN) as baseline, connect(SINK_DSN) as sink:
        baseline_events = baseline.execute("SELECT count(*) FROM baseline_event").fetchone()[0]
        baseline_rows = baseline.execute(
            "SELECT object_id, event_sequence, payload FROM baseline_projection ORDER BY object_id"
        ).fetchall()
        deliveries = sink.execute("SELECT count(*) FROM consumer_delivery").fetchone()[0]
        unique_events = sink.execute("SELECT count(*) FROM consumer_inbox").fetchone()[0]
        duplicate_deliveries = deliveries - unique_events
        applied = sink.execute(
            "SELECT event_sequence FROM consumer_applied ORDER BY apply_order"
        ).fetchall()
        sink_rows = sink.execute(
            "SELECT object_id, event_sequence, payload FROM consumer_projection ORDER BY object_id"
        ).fetchall()
    baseline_projection = [(key, sequence, payload) for key, sequence, payload in baseline_rows]
    sink_projection = [(key, sequence, payload) for key, sequence, payload in sink_rows]
    applied_order = [row[0] for row in applied]
    if baseline_projection != sink_projection:
        raise AssertionError("Kafka consumer projection differs from separate PostgreSQL baseline")
    if applied_order != [1, 2, 3]:
        raise AssertionError(f"consumer applied out of order: {applied_order}")
    if (baseline_events, deliveries, unique_events, duplicate_deliveries) != (3, 4, 3, 1):
        raise AssertionError("event/duplicate counts differ from deterministic recovery scenario")
    return {
        "baseline_event_count": baseline_events,
        "baseline_projection_count": len(baseline_projection),
        "consumer_delivery_count": deliveries,
        "consumer_unique_event_count": unique_events,
        "duplicate_delivery_count": duplicate_deliveries,
        "applied_sequence": applied_order,
        "projection_parity": True,
    }


def sink_checkpoint() -> dict[str, Any]:
    with connect(SINK_DSN) as connection:
        projection = connection.execute(
            "SELECT event_sequence FROM consumer_projection WHERE object_id = 'synthetic-catalog-01'"
        ).fetchone()
        applied = connection.execute("SELECT count(*) FROM consumer_applied").fetchone()[0]
        pending = connection.execute(
            "SELECT count(*) FROM consumer_inbox WHERE applied = false"
        ).fetchone()[0]
    return {"projection_sequence": projection[0] if projection else 0, "applied_count": applied, "pending_count": pending}
