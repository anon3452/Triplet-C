"""
Kafka clients of the City Brain on the Triplet C shared broker (infra/kafka in the Triplet C repository).

    make_producer(kcfg)                         writes brain.decisions (acks=all, idempotent)
    make_consumer(kcfg, group_suffix, topics)   reads twin.sensors / guardian.verdicts, group id "brain-<suffix>"
    ConsumerThread(...)                         one consumer polled in a background thread, each message to a callback

Security follows the broker's rules: SASL_SSL + PLAIN, user "brain", password read from a file (never logged),
the broker's CA certificate. The connection values come from the environment first, then brain/config/brain.yaml:

    KAFKA_BOOTSTRAP_SERVERS   KAFKA_SECURITY_PROTOCOL   KAFKA_SASL_MECHANISM
    KAFKA_USERNAME            KAFKA_PASSWORD_FILE       KAFKA_SSL_CA_LOCATION

confluent-kafka is imported only when a client is built, so the Brain runs without it on the mock and live sources.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

PROTOCOLS = ("SASL_SSL", "SASL_PLAINTEXT", "PLAINTEXT")
LAST_ERRORS: Dict[str, str] = {}       # client name -> last error librdkafka reported (broker down, auth refused ...)


def _error_cb(name: str):
    def cb(err) -> None:
        LAST_ERRORS[name] = str(err)
    return cb
MECHANISMS = ("PLAIN", "SCRAM-SHA-256", "SCRAM-SHA-512")


class KafkaSetupError(Exception):
    """A missing or wrong Kafka setting: the message says which one and how to fix it."""


def _kafka():
    try:
        import confluent_kafka
    except ImportError:
        raise KafkaSetupError('confluent-kafka is not installed: pip install "confluent-kafka>=2.6"')
    return confluent_kafka


def _path(value: str, root: Path) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else (root / p)


def client_config(kcfg, root: Path) -> Dict[str, str]:
    """Connection and security settings shared by the producer and the consumers."""
    bootstrap = (os.environ.get("KAFKA_BOOTSTRAP_SERVERS") or kcfg.bootstrap_servers).strip()
    protocol = (os.environ.get("KAFKA_SECURITY_PROTOCOL") or kcfg.security_protocol).strip().upper()
    if not bootstrap:
        raise KafkaSetupError("no broker address: set KAFKA_BOOTSTRAP_SERVERS or kafka.bootstrap_servers")
    if "<" in bootstrap or ">" in bootstrap:
        raise KafkaSetupError(f"broker address '{bootstrap}' is still a placeholder: put the Twin host's IP in "
                              "KAFKA_BOOTSTRAP_SERVERS (.env), e.g. 192.168.1.50:9094")
    if protocol not in PROTOCOLS:
        raise KafkaSetupError(f"KAFKA_SECURITY_PROTOCOL '{protocol}' is not one of {', '.join(PROTOCOLS)}")
    conf = {"bootstrap.servers": bootstrap, "security.protocol": protocol, "client.id": "city-brain"}
    if protocol == "PLAINTEXT":
        return conf                                   # local test broker only; the shared broker refuses it
    mechanism = (os.environ.get("KAFKA_SASL_MECHANISM") or kcfg.sasl_mechanism).strip().upper()
    if mechanism not in MECHANISMS:
        raise KafkaSetupError(f"KAFKA_SASL_MECHANISM '{mechanism}' is not one of {', '.join(MECHANISMS)}")
    username = (os.environ.get("KAFKA_USERNAME") or kcfg.username).strip()
    pw_file = _path(os.environ.get("KAFKA_PASSWORD_FILE") or kcfg.password_file, root)
    try:
        password = pw_file.read_text(encoding="utf-8-sig").strip()
    except OSError:
        raise KafkaSetupError(f"Kafka password file not found: {pw_file} (set KAFKA_PASSWORD_FILE; "
                              "the broker host sends it privately)")
    if not username or not password:
        raise KafkaSetupError(f"empty Kafka username or password (user '{username}', file {pw_file})")
    conf.update({"sasl.mechanism": mechanism, "sasl.username": username, "sasl.password": password})
    if protocol == "SASL_SSL":
        ca = _path(os.environ.get("KAFKA_SSL_CA_LOCATION") or kcfg.ca_file, root)
        if not ca.is_file():
            raise KafkaSetupError(f"broker CA certificate not found: {ca} (set KAFKA_SSL_CA_LOCATION)")
        conf["ssl.ca.location"] = str(ca)
    return conf


def group_id(kcfg, suffix: str) -> str:
    """Consumer group ids must start with the team user and a dash ("brain-..."), or the broker refuses them."""
    user = (os.environ.get("KAFKA_USERNAME") or kcfg.username).strip() or "brain"
    gid = f"{kcfg.group_prefix}-{suffix}" if suffix else kcfg.group_prefix
    if not gid.startswith(f"{user}-"):
        raise KafkaSetupError(f"consumer group '{gid}' must start with '{user}-' (kafka.group_prefix)")
    return gid


def _build(kind: str, conf: dict):
    ck = _kafka()
    try:
        return getattr(ck, kind)(conf)
    except ck.KafkaException as e:                     # e.g. a ca.crt that is not a certificate
        raise KafkaSetupError(f"Kafka {kind.lower()} not created: {e.args[0].str() if e.args else e}")


def make_producer(kcfg, root: Path):
    conf = dict(client_config(kcfg, root), **{"acks": "all", "enable.idempotence": True, "linger.ms": 20,
                                              "error_cb": _error_cb("decisions")})
    return _build("Producer", conf)


def make_consumer(kcfg, root: Path, group_suffix: str, topics: List[str], extra: Optional[dict] = None):
    conf = dict(client_config(kcfg, root), **{"group.id": group_id(kcfg, group_suffix),
                                              "auto.offset.reset": kcfg.offset_reset,
                                              "enable.auto.commit": True,
                                              "error_cb": _error_cb(group_suffix)})
    conf.update(extra or {})
    c = _build("Consumer", conf)
    c.subscribe(list(topics))
    return c


class DecisionPublisher:
    """Every Brain decision on an actuator, out on brain.decisions in the Triplet C format (contracts.Action.decision):
    sent (the Twin applied it), held (the Brain withheld it, or could not execute it) or refused (the Twin refused it).
    Publishing never blocks or stops the Brain: a failure is counted and shown on /v1/status."""

    def __init__(self, kcfg, root: Path, producer=None):
        self.topic = kcfg.topics.decisions
        self.producer = producer or make_producer(kcfg, root)
        self.published = 0
        self.failed = 0
        self.last_error: Optional[str] = None
        self.last: Optional[dict] = None

    def _delivered(self, err, msg) -> None:
        if err is not None:
            self.failed += 1
            self.last_error = f"delivery to {self.topic} failed: {err}"

    def __call__(self, action, status: str, reason: str) -> None:
        try:
            msg = action.decision(status, reason)
            key = msg["target"] or msg["zone_id"] or action.agent
            body = json.dumps(msg, separators=(",", ":"), ensure_ascii=False).encode()
            if len(body) > 1024:                       # broker rule: one message per decision, under 1 KB
                msg["reason"] = msg["reason"][:80]
                msg["evidence"] = msg["evidence"][:2]
                body = json.dumps(msg, separators=(",", ":"), ensure_ascii=False).encode()
            self.producer.produce(self.topic, key=str(key).encode(), value=body, on_delivery=self._delivered)
            self.producer.poll(0)
            self.published += 1
            self.last = msg
        except Exception as e:                         # BufferError, KafkaException, a bad action ...
            self.failed += 1
            self.last_error = f"{type(e).__name__}: {e}"

    def status(self) -> dict:
        return {"topic": self.topic, "published": self.published, "failed": self.failed,
                "last_error": self.last_error or LAST_ERRORS.get("decisions"), "last": self.last}

    def close(self) -> None:
        try:
            self.producer.flush(5)
        except Exception:
            pass


class ConsumerThread:
    """Polls one consumer in a daemon thread; each JSON message goes to on_message(topic, dict).
    A bad message or a callback error never stops the thread: it is counted and the last one is kept for /v1/status."""

    def __init__(self, consumer, on_message: Callable[[str, dict], None], name: str):
        self.consumer = consumer
        self.on_message = on_message
        self.name = name
        self.received = 0
        self.bad = 0
        self.last_msg_at: Optional[float] = None
        self.last_error: Optional[str] = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"kafka-{name}", daemon=True)

    def start(self) -> "ConsumerThread":
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                msg = self.consumer.poll(0.5)
            except Exception as e:                       # broker gone, auth refused ...
                self.last_error = f"{type(e).__name__}: {e}"
                time.sleep(1.0)
                continue
            if msg is None:
                continue
            if msg.error():
                self.last_error = str(msg.error())
                continue
            try:
                data = json.loads(msg.value())
                if not isinstance(data, dict):
                    raise ValueError("not a JSON object")
            except (ValueError, TypeError, UnicodeDecodeError) as e:
                self.bad += 1
                self.last_error = f"bad message on {msg.topic()}: {e}"
                continue
            self.received += 1
            self.last_msg_at = time.monotonic()
            try:
                self.on_message(msg.topic(), data)
            except Exception as e:
                self.bad += 1
                self.last_error = f"message on {msg.topic()} not handled: {type(e).__name__}: {e}"

    def alive(self) -> bool:
        return self._thread.is_alive()

    def silent_for(self) -> Optional[float]:
        return None if self.last_msg_at is None else time.monotonic() - self.last_msg_at

    def status(self) -> dict:
        s = self.silent_for()
        return {"thread": self.name, "alive": self.alive(), "received": self.received, "bad": self.bad,
                "silent_for_s": None if s is None else round(s, 1), "last_error": self.error()}

    def error(self) -> Optional[str]:
        return self.last_error or LAST_ERRORS.get(self.name)

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)
        try:
            self.consumer.close()
        except Exception:
            pass
