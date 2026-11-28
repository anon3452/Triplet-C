#!/bin/sh
# Builds server.properties from the mounted secrets, formats storage once, starts Kafka.
set -eu
umask 077
pw() { tr -d '\r\n' < "/run/secrets/$1"; }
ADMIN="$(pw admin_password)"; TWIN="$(pw twin_password)"
GUARDIAN="$(pw guardian_password)"; BRAIN="$(pw brain_password)"
: "${HOST_IP:?HOST_IP must be set}"

USERS="user_admin=\"$ADMIN\" user_twin=\"$TWIN\" user_guardian=\"$GUARDIAN\" user_brain=\"$BRAIN\""
JAAS="org.apache.kafka.common.security.plain.PlainLoginModule required username=\"admin\" password=\"$ADMIN\" $USERS;"
CFG=/tmp/server.properties
cat > "$CFG" <<PROPS
process.roles=broker,controller
node.id=1
controller.quorum.voters=1@localhost:9093
controller.listener.names=CONTROLLER
inter.broker.listener.name=INTERNAL
# INTERNAL: containers on the same Docker network. EXTERNAL: the other teams' machines.
listeners=INTERNAL://:19094,EXTERNAL://:9094,CONTROLLER://localhost:9093
advertised.listeners=INTERNAL://kafka:19094,EXTERNAL://${HOST_IP}:9094
listener.security.protocol.map=INTERNAL:SASL_SSL,EXTERNAL:SASL_SSL,CONTROLLER:SASL_PLAINTEXT
sasl.enabled.mechanisms=PLAIN
sasl.mechanism.inter.broker.protocol=PLAIN
sasl.mechanism.controller.protocol=PLAIN
listener.name.internal.plain.sasl.jaas.config=$JAAS
listener.name.external.plain.sasl.jaas.config=$JAAS
listener.name.controller.plain.sasl.jaas.config=$JAAS
ssl.keystore.type=PEM
ssl.keystore.location=/certs/broker.pem
ssl.truststore.type=PEM
ssl.truststore.location=/certs/ca.crt
authorizer.class.name=org.apache.kafka.metadata.authorizer.StandardAuthorizer
super.users=User:admin
allow.everyone.if.no.acl.found=false
auto.create.topics.enable=false
num.partitions=3
offsets.topic.replication.factor=1
transaction.state.log.replication.factor=1
transaction.state.log.min.isr=1
group.initial.rebalance.delay.ms=0
log.dirs=/var/lib/kafka/data
PROPS
unset ADMIN TWIN GUARDIAN BRAIN USERS JAAS

/opt/kafka/bin/kafka-storage.sh format -t "${CLUSTER_ID}" -c "$CFG" --ignore-formatted >/dev/null
exec /opt/kafka/bin/kafka-server-start.sh "$CFG"
