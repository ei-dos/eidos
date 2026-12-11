# Isolated Kafka synthetic publication exercise

This is a local portfolio exercise under E52. It has no product runtime imports or product dependency. All three fixture events are invented and authored by EIDOS; the manifest records the self-authored local-use rights basis and SHA-256. The fixture contains no people, personal text, or third-party records.

The one-broker KRaft service uses the official Apache `apache/kafka:4.1.2` image, pinned by tag and pulled-image digest. The compose project has a private internal network, separate Kafka/baseline/sink volumes, no published ports, and a distinct PostgreSQL baseline and consumer sink. The baseline is independently seeded from the frozen release. Kafka receives sequence `2, 1, 3, 2`: sequence 2 remains pending, the first consumer process exits after committing that delivery, and a new process resumes the same consumer group. The inbox deduplicates event IDs; the consumer applies only contiguous sequence numbers. Final projection parity and counts are checked against the separate baseline.

## Run

Requirements: Docker Engine with Compose v2, and enough local disk/network to fetch the pinned images and Python wheels. No host Python packages are installed. The exercise uses only Docker resources with the project name `eidos52-kafka-synthetic`; it refuses to run if that project already owns containers, networks, or volumes. No host ports are published. PostgreSQL trust authentication is limited to this internal, disposable demo network.

From the repository root:

```sh
bash portfolio/kafka_synthetic/run.sh
```

The script starts Kafka and two isolated PostgreSQL services, builds a short-lived Python client image with pinned `kafka-python` and `psycopg` packages, seeds the baseline, produces the fixed delivery plan, runs a first consumer process for one record, restarts the consumer in a second process, and verifies parity. It prints the producer/consumer elapsed times, release digest, event counts, applied sequence, and cleanup result. It removes the exercise containers, network, named volumes, and local runner image on success or failure. The Apache Kafka base image remains in Docker's shared image cache.

## Scenario and limits

Expected results: 3 baseline events, 4 Kafka deliveries, 3 unique event IDs, 1 duplicate delivery, applied sequence `[1, 2, 3]`, and one equal final projection. Timings are local observations, not a throughput benchmark. The one-broker, one-partition run does not measure production availability, cross-partition ordering, scale, security hardening, or multi-consumer coordination. No Debezium, Kafka Connect, external deployment, or paid service is used.
