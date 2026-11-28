# Prompt for your AI coding assistant

Copy everything inside the block into your AI coding assistant. Replace the three
values in angle brackets first. Do not paste your password into the prompt; give the assistant the
path to the file instead.

```
You are connecting our layer of the TSYP14 Triplet C smart-city system to the shared Kafka broker.
Our layer is: <guardian OR brain>
Broker address: <HOST_IP>:9094
Files we received privately from the Twin team, saved in our repo folder under secrets/ (git-ignored):
  secrets/ca.crt                 (public certificate of the broker's authority)
  secrets/<user>.password        (our Kafka password, one line; never print, log or commit it)

Rules you must follow:
- Use the Python library confluent-kafka (pip install "confluent-kafka>=2.6").
- Every client uses exactly this security config:
    security.protocol = SASL_SSL
    sasl.mechanism    = PLAIN
    sasl.username     = <user>          (guardian or brain)
    sasl.password     = contents of secrets/<user>.password, stripped
    ssl.ca.location   = secrets/ca.crt
  Never switch to PLAINTEXT, never disable certificate checks, never hard-code the password.
- Read the broker address, username, password-file path and CA path from environment variables
  (KAFKA_BOOTSTRAP_SERVERS, KAFKA_USERNAME, KAFKA_PASSWORD_FILE, KAFKA_SSL_CA_LOCATION), with the
  values above as documented defaults in a .env.example file.
- Topics already exist; do not try to create topics. Our permissions:
    guardian: reads twin.sensors and brain.decisions, writes guardian.verdicts
    brain:    reads twin.sensors and guardian.verdicts, writes brain.decisions
- Every consumer group id must start with our username followed by a dash, e.g. "guardian-scorer"
  or "brain-planner". Any other group id is refused by the broker.
- Producers: acks=all, enable.idempotence=true, key = the device_id the message is about,
  value = UTF-8 JSON, one message per event, under 1 KB.

Message formats:
1. twin.sensors (we read it). One JSON object per reading, 10 per second per device, 42 devices:
   {"reading_id":"r-z1-tc1-7559","device_id":"z1-tc1","device_type":"traffic_camera",
    "ts":"2026-10-17T16:11:56Z","seq":7559,"value":87.54,"unit":"veh/min","location":"zone-1",
    "status":"ok","sig":"<base64 Ed25519 signature>"}
   ts is SIMULATION time (not wall clock). status is ok, isolated or quarantined.
   To verify sig: remove the "sig" field, serialize the rest as JSON with keys sorted and separators
   (",", ":"), UTF-8 encode, and verify with the device's Ed25519 public key. Get the key once per
   device from the Twin MCP tool get_device_key(device_id) (base64, raw 32 bytes) and cache it.
2. guardian.verdicts (the Guardian writes it):
   {"verdict_id":"v-<uuid>","reading_id":"r-z2-wl1-10813","device_id":"z2-wl1",
    "verdict":"trusted|degraded|untrusted","score":0.12,"reason":"short human sentence",
    "ts":"<the reading's ts>"}
3. brain.decisions (the Brain writes it):
   {"decision_id":"d-<uuid>","incident":"flood","zone_id":"zone-2","action":"set_valve",
    "target":"z2-wl1","params":{"target_state":"open"},"evidence":["r-z2-wl1-10813"],
    "status":"sent|held|refused","reason":"short human sentence","ts":"<sim ts of the evidence>"}

Tasks:
1. Create a small module (e.g. kafka_io.py) with make_producer() and make_consumer(group_suffix,
   topics) that build the config above from the environment.
2. Wire it into our layer: consume the topics we read, produce to the topic we write, in the
   formats above. Keep our existing logic; only replace how messages arrive and leave.
3. Run the Twin team's check: python check_connection.py --user <user> --password-file
   secrets/<user>.password --ca secrets/ca.crt --bootstrap <HOST_IP>:9094
   It must print CONNECTION CHECK PASSED. Paste its output.
4. Add secrets/ and .env to .gitignore and confirm with git status that no secret is tracked.
5. Write a short section in our README: how to point our layer at the broker.

If anything fails, show the exact error and use this table before changing code:
- "Message timed out" / "Connection refused": wrong HOST_IP, broker not running, or a firewall
  blocks TCP 9094. Test with: Test-NetConnection <HOST_IP> -Port 9094 (Windows) or nc -vz <HOST_IP> 9094.
- "SSL handshake failed" / "certificate verify failed": wrong ca.crt, or the broker certificate was
  made for another IP. Ask the Twin team.
- "Authentication failed": wrong username or password file (check for extra spaces or a BOM).
- "TOPIC_AUTHORIZATION_FAILED": writing or reading a topic we have no right to (see the list above).
- "GROUP_AUTHORIZATION_FAILED": the group id does not start with "<user>-".
Do not work around an error by weakening security. Stop and report it instead.
```
