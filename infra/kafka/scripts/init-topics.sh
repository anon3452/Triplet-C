#!/bin/sh
# Creates the shared topics and gives each team exactly the rights it needs.
set -eu
umask 077
ADMIN="$(tr -d '\r\n' < /run/secrets/admin_password)"
CONF=/tmp/admin.properties
cat > "$CONF" <<PROPS
security.protocol=SASL_SSL
sasl.mechanism=PLAIN
sasl.jaas.config=org.apache.kafka.common.security.plain.PlainLoginModule required username="admin" password="$ADMIN";
ssl.truststore.type=PEM
ssl.truststore.location=/certs/ca.crt
PROPS
unset ADMIN
BS=kafka:19094
K=/opt/kafka/bin

echo "waiting for the broker..."
i=0
until $K/kafka-broker-api-versions.sh --bootstrap-server $BS --command-config $CONF >/dev/null 2>&1; do
  i=$((i+1)); [ $i -ge 60 ] && { echo "broker not ready after 5 min" >&2; exit 1; }; sleep 5
done

topic() { $K/kafka-topics.sh --bootstrap-server $BS --command-config $CONF --create --if-not-exists --topic "$1" --partitions "$2" --replication-factor 1 --config retention.ms=86400000; }
topic twin.sensors 6
topic guardian.verdicts 3
topic brain.decisions 3

allow_write() { $K/kafka-acls.sh --bootstrap-server $BS --command-config $CONF --add --allow-principal "User:$1" --operation Write --operation Describe --topic "$2" >/dev/null; }
allow_read()  { $K/kafka-acls.sh --bootstrap-server $BS --command-config $CONF --add --allow-principal "User:$1" --operation Read --operation Describe --topic "$2" >/dev/null; }
allow_group() { $K/kafka-acls.sh --bootstrap-server $BS --command-config $CONF --add --allow-principal "User:$1" --operation Read --group "$1-" --resource-pattern-type PREFIXED >/dev/null; }

# Who writes what (only one writer per topic):
allow_write twin     twin.sensors
allow_write guardian guardian.verdicts
allow_write brain    brain.decisions
# Who reads what:
allow_read guardian twin.sensors
allow_read brain    twin.sensors
allow_read brain    guardian.verdicts
allow_read twin     guardian.verdicts
allow_read twin     brain.decisions
allow_read guardian brain.decisions
# Consumer groups must start with the team name: twin-..., guardian-..., brain-...
for u in twin guardian brain; do allow_group $u; done

$K/kafka-topics.sh --bootstrap-server $BS --command-config $CONF --list
echo "TOPICS AND PERMISSIONS READY"
