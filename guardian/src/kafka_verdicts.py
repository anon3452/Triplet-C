"""Publish scored Guardian evaluations in the shared Kafka wire format."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from twin_kafka import TwinKafkaError, kafka_connection_config


VERDICTS = {"trusted": "trusted", "suspect": "degraded", "compromised": "untrusted"}


def publish_verdicts(producer: Any, topic: str, results: list[dict]) -> int:
    failures = []

    def delivery_report(error, _message):
        if error is not None:
            failures.append(error.code())

    count = 0
    for item in results:
        evaluation = item["evaluation"]
        guardian = evaluation.get("guardian")
        if not isinstance(guardian, dict):
            continue

        device_id = evaluation["sensor_id"]
        reading_id = evaluation["reading_id"]
        timestamp = datetime.fromtimestamp(evaluation["timestamp"], timezone.utc)
        ts = timestamp.isoformat().replace("+00:00", "Z")
        digest = hashlib.sha256(f"{reading_id}:{ts}".encode()).hexdigest()
        payload = {
            "verdict_id": "v-" + digest[:32],
            "reading_id": reading_id,
            "device_id": device_id,
            "verdict": VERDICTS[guardian["verdict"]],
            "score": guardian["trust_score"],
            "reason": "; ".join(guardian.get("reasons") or []),
            "ts": ts,
        }
        producer.produce(topic, key=device_id, value=json.dumps(payload, allow_nan=False),
                         on_delivery=delivery_report)
        count += 1

    pending = producer.flush(10)
    if pending or failures:
        raise TwinKafkaError(f"Kafka verdict delivery failed ({pending} pending, {len(failures)} failed)")
    return count


def make_verdict_producer():
    from confluent_kafka import Producer

    return Producer({**kafka_connection_config(), "enable.idempotence": True, "delivery.timeout.ms": 9000})
