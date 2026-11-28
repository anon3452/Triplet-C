"""Connection check for the Triplet C Kafka broker.

Every team runs this once from its own machine. It logs in with the team's
user, writes one test message to the team's own topic, and reads a few
messages from a topic the team is allowed to read.

    pip install "confluent-kafka>=2.6"
    python check_connection.py --user guardian --password-file guardian.password \
        --ca ca.crt --bootstrap 192.168.1.50:9094
"""
import argparse
import json
import sys
import time
import uuid

from confluent_kafka import Consumer, KafkaException, Producer

WRITES = {"twin": "twin.sensors", "guardian": "guardian.verdicts", "brain": "brain.decisions"}
READS = {"twin": "guardian.verdicts", "guardian": "twin.sensors", "brain": "twin.sensors"}


def base_config(args, password):
    return {
        "bootstrap.servers": args.bootstrap,
        "security.protocol": "SASL_SSL",
        "sasl.mechanism": "PLAIN",
        "sasl.username": args.user,
        "sasl.password": password,
        "ssl.ca.location": args.ca,
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--user", required=True, choices=sorted(WRITES))
    p.add_argument("--password-file", required=True)
    p.add_argument("--ca", required=True, help="path to ca.crt")
    p.add_argument("--bootstrap", required=True, help="HOST_IP:9094")
    p.add_argument("--no-write", action="store_true", help="skip the test write (e.g. while the real producer runs)")
    args = p.parse_args()
    with open(args.password_file, encoding="utf-8") as f:
        password = f.read().strip()
    conf = base_config(args, password)

    if not args.no_write:
        topic = WRITES[args.user]
        errors = []
        producer = Producer({**conf, "acks": "all"})
        msg = {"type": "connection_check", "from": args.user, "id": str(uuid.uuid4())}
        producer.produce(topic, json.dumps(msg).encode(), key=args.user,
                         on_delivery=lambda err, m: errors.append(err) if err else None)
        if producer.flush(15) > 0 or errors:
            print(f"[FAIL] write to {topic}: {errors[0] if errors else 'timed out'}")
            sys.exit(1)
        print(f"[OK]   wrote one test message to {topic}")

    topic = READS[args.user]
    consumer = Consumer({**conf, "group.id": f"{args.user}-connection-check",
                         "auto.offset.reset": "earliest", "enable.auto.commit": False})
    consumer.subscribe([topic])
    got, deadline = 0, time.time() + 20
    try:
        while time.time() < deadline and got < 3:
            m = consumer.poll(1.0)
            if m is None:
                continue
            if m.error():
                raise KafkaException(m.error())
            got += 1
            print(f"[OK]   read from {topic}: {m.value()[:120].decode(errors='replace')}")
    except KafkaException as exc:
        print(f"[FAIL] read from {topic}: {exc}")
        sys.exit(1)
    finally:
        consumer.close()
    if got == 0:
        print(f"[OK]   connected to {topic}, no messages yet (normal if nobody has written to it)")
    print("CONNECTION CHECK PASSED")


if __name__ == "__main__":
    main()
