# Triplet C shared Kafka broker

One Kafka broker for the three layers. Every client connection is encrypted (TLS), every team logs in
with its own password, and each team may only write its own topic.

| Topic | Written by | Read by |
|---|---|---|
| `twin.sensors` | twin | guardian, brain |
| `guardian.verdicts` | guardian | brain, twin |
| `brain.decisions` | brain | twin, guardian |

Consumer group ids must start with the team name and a dash (`guardian-...`, `brain-...`, `twin-...`).
Commands (actuation, containment, queries) do not go through Kafka; they are MCP tool calls to the Twin.

## Host (Twin team, or anyone running a local copy for solo tests)
```bash
cp .env.example .env              # set HOST_IP (use 127.0.0.1 for a solo test on one machine)
HOST_IP=<same IP> ./scripts/gen-secrets.sh
docker compose --env-file .env up -d
docker logs -f tc_kafka_init      # wait for: TOPICS AND PERMISSIONS READY
```
Send each team, privately (never in the repo or a group chat): `certs/ca.crt` and its own
`secrets/<team>.password`. Open TCP 9094 in the host firewall, nothing else. If HOST_IP changes,
rerun `gen-secrets.sh` and `docker compose restart kafka`; passwords and `ca.crt` stay the same.

## Clients (every team)
```bash
pip install "confluent-kafka>=2.6"
python clients/check_connection.py --user guardian --password-file guardian.password --ca ca.crt --bootstrap <HOST_IP>:9094
```
Expected last line: `CONNECTION CHECK PASSED`. For wiring it into your code, see `AI_SETUP_PROMPT.md`.

`secrets/`, `certs/` and `.env` are git-ignored. Never commit them.
