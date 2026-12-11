"""
Link check: can this machine's City Brain reach the Triplet C Twin and Guardian?

    python brain/check_twin_link.py                 Kafka (twin.sensors + guardian.verdicts) and the Twin's MCP server
    python brain/check_twin_link.py --skip-mcp      Kafka only (the Twin's MCP address is not known yet)
    python brain/check_twin_link.py --seconds 30    listen longer
    python brain/check_twin_link.py --write         also write one connection_check message to brain.decisions

Settings come from the environment, then the project's .env, then brain/config/brain.yaml (same as run_brain.py):
KAFKA_BOOTSTRAP_SERVERS=<IP>:9094, secrets/brain.password, secrets/ca.crt, TWIN_MCP_URL, MCP_BRAIN_TOKEN.

Read-only by default: it joins its own consumer group (brain-citybrain-linkcheck), so the running Brain's offsets are
untouched, and it writes nothing unless --write is given. Every reading it receives goes through the Brain's own
normaliser, so a reading the Brain would refuse is reported here with the reason.
Last line: LINK CHECK PASSED, or LINK CHECK FAILED with what to fix. Exit code 0 / 1.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Callable, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "src"), HERE]

from citybrain.config import Config, ConfigError, load_config, load_dotenv  # noqa: E402
from citybrain.contracts import all_devices  # noqa: E402
from citybrain.kafka_io import LAST_ERRORS, KafkaSetupError, client_config, group_id, make_consumer  # noqa: E402
from citybrain.mcp_client import TwinError, as_list  # noqa: E402
from citybrain.sources import ReadingNormaliser  # noqa: E402

Say = Callable[[str], None]


def kafka_settings(cfg: Config, say: Say) -> bool:
    """The connection settings, without the password. False when one is missing or wrong."""
    try:
        conf = client_config(cfg.kafka, cfg.project_root())
    except KafkaSetupError as e:
        say(f"[FAIL] Kafka settings: {e}")
        return False
    say(f"[OK]   broker {conf['bootstrap.servers']}  {conf['security.protocol']}"
        + (f" {conf.get('sasl.mechanism')} user '{conf.get('sasl.username')}'" if "sasl.username" in conf else "")
        + (f"  CA {conf['ssl.ca.location']}" if "ssl.ca.location" in conf else ""))
    return True


def check_kafka(cfg: Config, say: Say, seconds: float = 20.0, consumer=None) -> Dict[str, object]:
    """Listen on twin.sensors and guardian.verdicts. Every reading goes through the Brain's normaliser."""
    from citybrain.guardian import verdict_from_wire
    t = cfg.kafka.topics
    out: Dict[str, object] = {"ok": False, "readings": 0, "refused": [], "devices": set(), "verdicts": 0,
                              "bad_verdicts": [], "error": None}
    try:
        consumer = consumer or make_consumer(cfg.kafka, cfg.project_root(), "linkcheck", [t.sensors, t.verdicts],
                                             {"log_level": 0, "enable.auto.commit": False})
        say(f"[OK]   consumer group {group_id(cfg.kafka, 'linkcheck')} subscribed to {t.sensors}, {t.verdicts}")
    except KafkaSetupError as e:
        out["error"] = str(e)
        say(f"[FAIL] Kafka consumer: {e}")
        return out
    list_topics = getattr(consumer, "list_topics", None)
    if list_topics is not None:                         # a real broker: log in and read the metadata first
        try:
            md = list_topics(timeout=10)
            have = set(md.topics)
        except Exception as e:                          # noqa: BLE001 - timeout, auth refused, TLS ...
            out["error"] = LAST_ERRORS.get("linkcheck") or f"{type(e).__name__}: {e}"
            say(f"[FAIL] cannot log in to the broker: {out['error']}")
            consumer.close()
            return out
        missing = [x for x in (t.sensors, t.verdicts, t.decisions) if x not in have]
        say(f"[OK]   logged in to the broker; topics {'missing: ' + ', '.join(missing) if missing else 'present'}")
    norm = ReadingNormaliser("live")
    norm.max_lag_s = 1e9                                # a check reads old and new frames alike
    start = time.monotonic()
    deadline = start + seconds
    try:
        while time.monotonic() < deadline:
            if len(out["devices"]) >= 42 and (out["verdicts"] or time.monotonic() > start + seconds / 2):
                break                                   # every device seen (and a verdict, or long enough)
            msg = consumer.poll(0.5)
            if msg is None:
                continue
            if msg.error():
                out["error"] = str(msg.error())
                say(f"[FAIL] Kafka: {msg.error()}")
                return out
            try:
                data = json.loads(msg.value())
            except (TypeError, ValueError, UnicodeDecodeError) as e:
                out["refused"].append(f"not JSON on {msg.topic()}: {e}")
                continue
            if msg.topic() == t.verdicts:
                try:
                    verdict_from_wire(data, cfg.kafka.verdict_valid_s)
                    out["verdicts"] += 1
                except Exception as e:                  # noqa: BLE001 - reported, never fatal
                    out["bad_verdicts"].append(str(e)[:160])
                continue
            try:
                ev = norm.event(data, {})
                out["readings"] += 1
                out["devices"].add(ev.origin.device_id)
            except ValueError as e:
                out["refused"].append(str(e)[:160])
    finally:
        try:
            consumer.close()
        except Exception:                               # noqa: BLE001
            pass
    if not out["readings"] and not out["verdicts"] and LAST_ERRORS.get("linkcheck"):
        out["error"] = LAST_ERRORS["linkcheck"]
        say(f"[FAIL] Kafka: {out['error']}")
        return out
    devs = out["devices"]
    if out["readings"]:
        missing = sorted(set(all_devices()) - devs)
        say(f"[OK]   {t.sensors}: {out['readings']} readings accepted from {len(devs)} of 42 devices"
            + (f" (not seen yet: {', '.join(missing[:6])}{' ...' if len(missing) > 6 else ''})" if missing else ""))
    else:
        say(f"[WARN] {t.sensors}: connected but no reading in {seconds:.0f} s (is the Twin streaming?)")
    if out["refused"]:
        say(f"[WARN] {len(out['refused'])} message(s) the Brain would refuse, e.g.: {out['refused'][0]}")
    if out["verdicts"]:
        say(f"[OK]   {t.verdicts}: {out['verdicts']} verdicts understood")
    else:
        say(f"[INFO] {t.verdicts}: no verdict yet (normal until the Guardian runs; the Brain then uses "
            f"guardian.on_missing = {cfg.guardian.on_missing})")
    if out["bad_verdicts"]:
        say(f"[WARN] {len(out['bad_verdicts'])} verdict(s) not understood, e.g.: {out['bad_verdicts'][0]}")
    out["ok"] = out["error"] is None
    return out


def write_check(cfg: Config, say: Say, producer=None) -> bool:
    from citybrain.kafka_io import make_producer
    errors: List[object] = []
    try:
        producer = producer or make_producer(cfg.kafka, cfg.project_root())
        body = json.dumps({"type": "connection_check", "from": "brain", "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                                                          time.gmtime())}).encode()
        producer.produce(cfg.kafka.topics.decisions, key=b"brain", value=body,
                         on_delivery=lambda err, m: errors.append(err) if err else None)
        left = producer.flush(15)
    except KafkaSetupError as e:
        say(f"[FAIL] Kafka producer: {e}")
        return False
    if left or errors:
        say(f"[FAIL] write to {cfg.kafka.topics.decisions}: {errors[0] if errors else 'timed out'}")
        return False
    say(f"[OK]   wrote one connection_check message to {cfg.kafka.topics.decisions}")
    return True


def check_mcp(cfg: Config, say: Say, client=None) -> bool:
    """list_devices + get_city_state with the brain token. Read-only: no actuation tool is called."""
    url = cfg.twin.url()
    if "<" in url:
        say(f"[FAIL] TWIN_MCP_URL '{url}' is still a placeholder: put the Twin host's address in .env")
        return False
    own = client is None
    if own:
        from citybrain.mcp_client import McpTwinClient
        client = McpTwinClient(url, cfg.twin.token(), cfg.twin.timeout_s)
    try:
        rows = [r for r in as_list(client.call_tool("list_devices", {})) if isinstance(r, dict)]
        city = client.call_tool("get_city_state", {}) or {}
    except TwinError as e:
        say(f"[FAIL] Twin MCP at {url}: {e}")
        return False
    finally:
        if own:
            client.close()
    ids = {str(r.get("device_id")) for r in rows}
    unknown = sorted(ids - set(all_devices()))
    missing = sorted(set(all_devices()) - ids)
    say(f"[OK]   Twin MCP {url}: list_devices -> {len(rows)} devices, sim_time {city.get('sim_time', '?')}")
    if unknown:
        say(f"[WARN] devices the Brain does not know: {', '.join(unknown[:8])}")
    if missing:
        say(f"[WARN] devices the Brain expects but the Twin did not list: {', '.join(missing[:8])}")
    return True


def main(argv: Optional[List[str]] = None, say: Say = print) -> int:
    ap = argparse.ArgumentParser(description="City Brain <-> Triplet C link check")
    ap.add_argument("--config", default=None)
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--skip-mcp", action="store_true", help="do not call the Twin's MCP server")
    ap.add_argument("--skip-kafka", action="store_true", help="do not connect to the broker")
    ap.add_argument("--write", action="store_true", help="write one connection_check message to brain.decisions")
    a = ap.parse_args(argv)
    load_dotenv()
    try:
        cfg = load_config(a.config)
    except ConfigError as e:
        say(f"[FAIL] {e}")
        say("LINK CHECK FAILED")
        return 1
    ok = True
    if not a.skip_kafka:
        ok = kafka_settings(cfg, say)
        if ok:
            ok = bool(check_kafka(cfg, say, a.seconds)["ok"])
        if ok and a.write:
            ok = write_check(cfg, say)
    if not a.skip_mcp:
        ok = check_mcp(cfg, say) and ok
    say("LINK CHECK PASSED" if ok else "LINK CHECK FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
