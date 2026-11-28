# City Brain Convergence — Triplet C

TSYP14, Phase 2. One smart-city system built by three teams, one layer each:

| Layer | Folder | Role | Key question |
|---|---|---|---|
| Twin | [`twin/`](twin/) | Simulates Greater Tunis: 42 sensors in 6 zones, actuators, incidents and attacks | What is happening in the city? |
| City Brain | [`brain/`](brain/) | Detects real incidents and acts through the Twin's actuators | What should we do? |
| Guardian | [`guardian/`](guardian/) | Checks whether the data tells the truth, contains bad devices | Is this data telling the truth? |

## How the layers talk

```
            twin.sensors (Kafka)            guardian.verdicts (Kafka)
   Twin  ───────────────────────►  Guardian ─────────────────────────►  Brain
    ▲  └──────────────────────────────────────────────────────────────►   │
    │                  twin.sensors (Kafka, Brain reads it too)            │
    │◄── MCP: isolate / quarantine / rollback / get_device_key ── Guardian │
    └◄── MCP: dispatch / set_valve / set_signal_plan / switch_grid ────────┘
                         brain.decisions (Kafka) ► Twin timeline, Guardian
```

- **Streams** go through one shared Kafka broker with TLS, one login per team and per-topic permissions: [`infra/kafka/`](infra/kafka/README.md).
- **Commands** are MCP tool calls to the Twin, one bearer token per layer: [`twin/INTERFACE.md`](twin/INTERFACE.md).
- Full details: [`INTEGRATION.md`](INTEGRATION.md). Scenarios and expected results: [`TESTBOOK.md`](TESTBOOK.md).

## Repository layout

```
README.md            this file
INTEGRATION.md       how the three layers connect
TESTBOOK.md          test scenarios and expected outputs
docker-compose.yml   starts the Twin stack (Kafka, Twin, console) on its own
.github/CODEOWNERS   each folder is owned by its team
infra/kafka/         the shared, secured Kafka broker for the triplet
scenarios/           one trigger script per Test Book scenario (R2)
logs/                one log file per scenario run (R2)
twin/                Twin layer (README, INTERFACE.md, src/, mocks/, tests/)
brain/               City Brain layer (same structure)
guardian/            Guardian layer (same structure)
docs/                report, pitch deck, diagrams
```

Each team commits only inside its own folder. Root files and folders are shared: change them through a pull request that the other two teams can see.

## Quickstart: the Twin on its own (with stand-in Brain and Guardian)

```bash
SIM_SPEED=20 docker compose up -d --build
export RED_TEAM_TOKEN=$(docker exec twin_layer cat /app/data/red_team.token)
pip install -r twin/requirements.txt
python3 scenarios/t6_fake_port_flood.py --with-mocks
```

Console: http://localhost:8501 · MCP: http://localhost:8000/mcp · local Kafka: `localhost:19092`.
Run all eleven Twin scenarios with `python3 scenarios/run_all.py --with-mocks`.

## Rules we follow

- **R1:** every layer runs alone with mocks of the other two and has a one-page `INTERFACE.md`.
- **R2:** every scenario starts with one command and writes its log to `logs/`.
- **R3:** a live timeline shows reading → Guardian verdict → Brain decision → actuator action (Twin console).
- **R4:** collaboration is documented: decisions, partner failures and joint runs (see `INTEGRATION.md`).
- Secrets never enter the repository (`secrets/` and certificates are git-ignored).
