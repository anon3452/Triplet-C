"""Kafka consumer for the Twin layer's signed telemetry stream."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


class TwinKafkaError(RuntimeError):
    pass


def _secret(prefix: str, name: str) -> str:
    value = os.environ.get(f"{prefix}_{name}") or os.environ.get(name) or ""
    file_path = os.environ.get(f"{prefix}_{name}_FILE") or os.environ.get(f"{name}_FILE")
    if file_path:
        try:
            value = Path(file_path).read_text(encoding="utf-8").rstrip("\r\n")
        except OSError as exc:
            raise TwinKafkaError(f"cannot read configured {name} secret file") from exc
    return value


def kafka_connection_config() -> dict[str, Any]:
    prefix = "TWIN_KAFKA"
    brokers = os.environ.get(f"{prefix}_BOOTSTRAP_SERVERS") or os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "localhost:19092")
    protocol = _secret(prefix, "SECURITY_PROTOCOL") or os.environ.get("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
    if protocol not in {"PLAINTEXT", "SASL_PLAINTEXT", "SASL_SSL"}:
        raise TwinKafkaError("unsupported Twin Kafka security protocol")
    config: dict[str, Any] = {
        "bootstrap.servers": brokers,
        "security.protocol": protocol,
    }
    if protocol != "PLAINTEXT":
        mechanism = _secret(prefix, "SASL_MECHANISM") or os.environ.get("KAFKA_SASL_MECHANISM", "PLAIN")
        username = _secret(prefix, "USERNAME")
        password = _secret(prefix, "PASSWORD")
        if not username or not password:
            raise TwinKafkaError("Twin Kafka SASL credentials are not configured")
        if mechanism not in {"PLAIN", "SCRAM-SHA-256", "SCRAM-SHA-512"}:
            raise TwinKafkaError("unsupported Twin Kafka SASL mechanism")
        config.update({"sasl.mechanism": mechanism, "sasl.username": username, "sasl.password": password})
        if protocol == "SASL_SSL":
            ca = _secret(prefix, "SSL_CA_LOCATION") or os.environ.get("KAFKA_SSL_CA_LOCATION", "")
            if ca:
                if not Path(ca).is_file():
                    raise TwinKafkaError("configured Twin Kafka CA file does not exist")
                config["ssl.ca.location"] = ca
    return config


class TwinKafkaConsumer:
    """Consume Twin's unchanged `twin.sensors` wire messages with manual commits."""

    def __init__(self, consumer: Any, *, batch_size: int = 100, poll_timeout: float = 1.0):
        self.consumer = consumer
        self.batch_size = batch_size
        self.poll_timeout = poll_timeout

    @classmethod
    def from_env(cls) -> "TwinKafkaConsumer":
        try:
            from confluent_kafka import Consumer
        except ImportError as exc:
            raise TwinKafkaError("confluent-kafka is required for Twin telemetry ingestion") from exc
        topic = os.environ.get("TWIN_KAFKA_TOPIC") or os.environ.get("KAFKA_TOPIC", "twin.sensors")
        config = {
            **kafka_connection_config(),
            "group.id": os.environ.get("TWIN_KAFKA_GROUP_ID", "guardian-twin-ingest"),
            "enable.auto.commit": False,
            "auto.offset.reset": os.environ.get("TWIN_KAFKA_AUTO_OFFSET_RESET", "latest"),
        }
        try:
            consumer = Consumer(config)
            consumer.subscribe([topic])
        except Exception as exc:
            raise TwinKafkaError(f"could not initialize Twin Kafka consumer: {type(exc).__name__}") from exc
        return cls(consumer)

    def consume_batch(self) -> list[dict[str, Any]]:
        messages = self.consumer.consume(num_messages=self.batch_size, timeout=self.poll_timeout)
        records = []
        for message in messages or []:
            if message is None:
                continue
            if message.error():
                raise TwinKafkaError(f"Twin Kafka message error: {message.error()}")
            try:
                payload = json.loads(message.value().decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                records.append({"__guardian_parse_error": "invalid_utf8_json"})
                continue
            if not isinstance(payload, dict):
                records.append({"__guardian_parse_error": "record_not_json_object"})
                continue
            records.append(payload)
        return records

    def commit(self) -> None:
        try:
            self.consumer.commit(asynchronous=False)
        except Exception as exc:
            raise TwinKafkaError(f"Twin Kafka offset commit failed: {type(exc).__name__}") from exc

    def close(self) -> None:
        self.consumer.close()
