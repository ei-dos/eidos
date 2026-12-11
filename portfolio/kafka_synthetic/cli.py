"""Run the local Kafka producer/consumer recovery exercise."""

from __future__ import annotations

import argparse
import json
import os
import time
from typing import Any

from kafka import KafkaConsumer, KafkaProducer
from kafka.admin import KafkaAdminClient

from . import store
from .release import delivery_plan, load_release

BOOTSTRAP = os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092")
TOPIC = "eidos.synthetic.publication.v1"
GROUP = "eidos-synthetic-recovery-v1"


def emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, sort_keys=True), flush=True)


def ensure_topic() -> None:
    admin = KafkaAdminClient(bootstrap_servers=BOOTSTRAP, client_id="eidos-synthetic-admin")
    try:
        if TOPIC not in admin.list_topics():
            admin.create_topics(
                {TOPIC: {"num_partitions": 1, "replication_factor": 1}},
                wait_for_metadata=True,
            )
    finally:
        admin.close()


def seed_baseline() -> None:
    manifest, events = load_release()
    store.initialize_baseline(events)
    store.initialize_sink()
    emit(
        {
            "release_id": manifest["release_id"],
            "release_sha256": manifest["sha256"],
            "baseline_seeded": len(events),
            "sink_initialized": True,
        }
    )


def produce() -> None:
    manifest, events = load_release()
    ensure_topic()
    producer = KafkaProducer(
        bootstrap_servers=BOOTSTRAP,
        acks="all",
        retries=3,
        max_in_flight_requests_per_connection=1,
    )
    started = time.perf_counter()
    delivery = delivery_plan(events)
    offsets: list[int] = []
    try:
        for event in delivery:
            metadata = producer.send(
                TOPIC,
                key=event["object_id"].encode("utf-8"),
                value=json.dumps(event, sort_keys=True, separators=(",", ":")).encode("utf-8"),
            ).get(timeout=15)
            offsets.append(metadata.offset)
        producer.flush(timeout=15)
    finally:
        producer.close(timeout=15)
    elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
    emit(
        {
            "topic": TOPIC,
            "release_sha256": manifest["sha256"],
            "deliveries_produced": len(delivery),
            "delivery_sequence": [event["sequence"] for event in delivery],
            "kafka_offsets": offsets,
            "producer_elapsed_ms": elapsed_ms,
        }
    )


def consume(max_records: int | None, phase: str) -> None:
    _, events = load_release()
    expected = {event["event_id"]: event for event in events}
    consumer = KafkaConsumer(
        TOPIC,
        bootstrap_servers=BOOTSTRAP,
        group_id=GROUP,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
        max_poll_records=1,
        consumer_timeout_ms=1000,
        client_id=f"eidos-synthetic-consumer-{phase}",
    )
    started = time.perf_counter()
    count = 0
    duplicates = 0
    applied = 0
    idle_polls = 0
    try:
        while max_records is None or count < max_records:
            batches = consumer.poll(timeout_ms=1000, max_records=1)
            messages = [message for values in batches.values() for message in values]
            if not messages:
                idle_polls += 1
                if idle_polls >= 4:
                    break
                continue
            idle_polls = 0
            for message in sorted(messages, key=lambda item: item.offset):
                event = json.loads(message.value.decode("utf-8"))
                if expected.get(event.get("event_id")) != event:
                    raise ValueError("Kafka message is outside the frozen release")
                outcome = store.persist_delivery(event, message.offset)
                consumer.commit()
                count += 1
                duplicates += outcome["duplicate"]
                applied += outcome["applied"]
                if max_records is not None and count >= max_records:
                    break
    finally:
        consumer.close(autocommit=False)
    emit(
        {
            "phase": phase,
            "consumer_process_deliveries": count,
            "duplicate_deliveries": duplicates,
            "events_applied": applied,
            "sink_checkpoint": store.sink_checkpoint(),
            "consumer_elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
        }
    )


def verify() -> None:
    emit(store.comparison())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("seed", help="load the independent PostgreSQL baseline")
    subparsers.add_parser("produce", help="publish deterministic out-of-order deliveries")
    first = subparsers.add_parser("consume-first", help="persist sequence 2 then exit for restart")
    first.add_argument("--max-records", type=int, default=1)
    subparsers.add_parser("consume-restarted", help="resume the same Kafka consumer group")
    subparsers.add_parser("verify", help="compare final consumer state with PostgreSQL baseline")
    args = parser.parse_args()
    if args.command == "seed":
        seed_baseline()
    elif args.command == "produce":
        produce()
    elif args.command == "consume-first":
        consume(args.max_records, "consumer-process-1")
    elif args.command == "consume-restarted":
        consume(None, "consumer-process-2-after-restart")
    elif args.command == "verify":
        verify()


if __name__ == "__main__":
    main()
