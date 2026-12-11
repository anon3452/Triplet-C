"""Loads and validates brain/config/brain.yaml. A wrong setting stops the Brain at start with a clear message."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .contracts import AXES, ZONES, explain_validation

BRAIN_DIR = Path(__file__).resolve().parents[2]          # brain/
DEFAULT_CONFIG = BRAIN_DIR / "config" / "brain.yaml"


class _C(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BrainCfg(_C):
    host: str = "127.0.0.1"
    port: int = Field(default=8500, ge=1, le=65535)
    token_env: str = "BRAIN_TOKEN"
    token_default: Optional[str] = None
    max_body_bytes: int = Field(default=262144, ge=1024)

    def token(self) -> Optional[str]:
        return os.environ.get(self.token_env) or self.token_default


class TwinCfg(_C):
    """The Triplet C Twin: readings on Kafka (kafka.topics.sensors), commands and queries over MCP."""
    mcp_url: str = "http://127.0.0.1:8000/mcp"     # env TWIN_MCP_URL wins; /mcp = streamable HTTP, /sse = SSE
    token_env: str = "MCP_BRAIN_TOKEN"              # Bearer token of the 'brain' principal (also read from MCP_AUTH_TOKENS)
    token_default: Optional[str] = "tok-b"          # the Twin's documented dev token; set the variable on a shared Twin
    timeout_s: float = Field(default=5.0, gt=0)
    poll_s: float = Field(default=1.0, gt=0)        # one pass per second: the newest reading of each device
    registry_s: float = Field(default=15.0, gt=0)   # list_devices / get_city_state refresh

    def url(self) -> str:
        return os.environ.get("TWIN_MCP_URL") or self.mcp_url

    def token(self) -> Optional[str]:
        tok = os.environ.get(self.token_env)
        if tok:
            return tok
        raw = os.environ.get("MCP_AUTH_TOKENS", "")
        path = os.environ.get("MCP_AUTH_TOKENS_FILE", "")
        if not raw and path and os.path.isfile(path):
            raw = Path(path).read_text(encoding="utf-8")
        for part in raw.replace("\n", ",").split(","):
            if ":" in part and part.split(":", 1)[0].strip().lower() == "brain":
                return part.split(":", 1)[1].strip()
        return self.token_default


class GuardianCfg(_C):
    mode: Literal["mock", "http", "kafka", "off"] = "mock"
    url: str = "http://127.0.0.1:8300"
    verdict_path: str = "/v1/trust-verdict"
    token_env: str = "GUARDIAN_TOKEN"
    timeout_s: float = Field(default=1.5, gt=0)
    on_missing: Literal["degraded", "ignore", "trust"] = "degraded"


class KafkaTopics(_C):
    sensors: str = "twin.sensors"          # read: the Twin's signed readings
    verdicts: str = "guardian.verdicts"    # read: the Guardian's verdicts
    decisions: str = "brain.decisions"     # written: one message per Brain decision


class KafkaCfg(_C):
    """The Triplet C shared broker. Environment variables (KAFKA_BOOTSTRAP_SERVERS, KAFKA_SECURITY_PROTOCOL,
    KAFKA_SASL_MECHANISM, KAFKA_USERNAME, KAFKA_PASSWORD_FILE, KAFKA_SSL_CA_LOCATION) win over these values."""
    bootstrap_servers: str = "127.0.0.1:9094"
    security_protocol: Literal["SASL_SSL", "SASL_PLAINTEXT", "PLAINTEXT"] = "SASL_SSL"
    sasl_mechanism: Literal["PLAIN", "SCRAM-SHA-256", "SCRAM-SHA-512"] = "PLAIN"
    username: str = "brain"
    password_file: str = "secrets/brain.password"   # relative to the project root (the folder that holds brain/)
    ca_file: str = "secrets/ca.crt"
    group_prefix: str = "brain-citybrain"           # consumer groups: <prefix>-sensors, <prefix>-verdicts
    offset_reset: Literal["latest", "earliest"] = "latest"
    topics: KafkaTopics = KafkaTopics()
    publish_decisions: bool = True                  # live: every decision (sent, held, refused) on topics.decisions
    stale_after_s: float = Field(default=10.0, gt=0)    # no message this long = the link is down
    verdict_valid_s: float = Field(default=30.0, gt=0)  # a Guardian verdict covers the device's readings this long


class EnginesCfg(_C):
    """Axis engines the agents may consult (optional advisors; the Brain never needs them)."""
    energy_url: Optional[str] = None       # e.g. http://127.0.0.1:8400  (GET /triplet-c/advice)
    emergency_url: Optional[str] = None    # e.g. http://127.0.0.1:8085  (GET /triplet-c/flood)
    pollution_url: Optional[str] = None    # e.g. http://127.0.0.1:8100  (GET /triplet-c/air)
    timeout_s: float = Field(default=0.5, gt=0)
    push_readings: bool = True             # forward the trusted readings each engine needs (POST /triplet-c/readings)


class FallbackCfg(_C):
    auto_switch_to_mock: bool = False
    after_s: float = Field(default=20, gt=0)


class PolicyCfg(_C):
    cooldown_s: float = Field(default=20, ge=0)
    resource_lock_s: float = Field(default=45, ge=0)
    axis_priority: List[str] = Field(default_factory=lambda: list(AXES))
    protected_zones: List[str] = Field(default_factory=lambda: ["zone-5"])

    @field_validator("axis_priority")
    @classmethod
    def all_axes(cls, v: List[str]) -> List[str]:
        if sorted(v) != sorted(AXES):
            raise ValueError(f"axis_priority must list each of {list(AXES)} exactly once")
        return v

    @field_validator("protected_zones")
    @classmethod
    def zones(cls, v: List[str]) -> List[str]:
        bad = [z for z in v if z not in ZONES]
        if bad:
            raise ValueError(f"unknown zones {bad} (zones are zone-1 .. zone-6)")
        return v


class MockCfg(_C):
    step_s: float = Field(default=2.0, gt=0)        # simulated seconds per Brain pass on the mock Twin
    seed: int = 42


class LogsCfg(_C):
    dir: str = "../../logs"
    keep_in_memory: int = Field(default=4000, ge=100)


class Config(_C):
    source: Literal["live", "mock"] = "mock"
    brain: BrainCfg = BrainCfg()
    twin: TwinCfg = TwinCfg()
    guardian: GuardianCfg = GuardianCfg()
    kafka: KafkaCfg = KafkaCfg()
    engines: EnginesCfg = EnginesCfg()
    fallback: FallbackCfg = FallbackCfg()
    policy: PolicyCfg = PolicyCfg()
    mock: MockCfg = MockCfg()
    agents: Dict[str, Dict[str, object]] = Field(default_factory=dict)
    logs: LogsCfg = LogsCfg()
    path: Optional[str] = None

    def logs_dir(self) -> Path:
        base = Path(self.path).parent if self.path else BRAIN_DIR / "config"
        d = (base / self.logs.dir).resolve()
        d.mkdir(parents=True, exist_ok=True)
        return d

    def project_root(self) -> Path:
        """The folder that holds brain/: relative secret paths start here."""
        return BRAIN_DIR.parent

    def agent(self, axis: str) -> Dict[str, object]:
        return dict(self.agents.get(axis, {}))


class ConfigError(Exception):
    pass


def load_dotenv(path: Optional[Path] = None) -> Dict[str, str]:
    """Read KEY=VALUE lines from the project's .env (the folder that holds brain/) into os.environ.
    A variable already set in the shell wins, so `set KAFKA_BOOTSTRAP_SERVERS=...` in CMD still overrides the file.
    Blank lines and # comments are skipped; surrounding quotes are removed. Returns the variables it set."""
    p = Path(path) if path else BRAIN_DIR.parent / ".env"
    done: Dict[str, str] = {}
    try:
        lines = p.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return done
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.lower().startswith("export "):
            key = key[7:].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if key and key not in os.environ:
            os.environ[key] = value
            done[key] = value
    return done


def load_config(path: Optional[str] = None, overrides: Optional[dict] = None) -> Config:
    p = Path(path or os.environ.get("CITY_BRAIN_CONFIG") or DEFAULT_CONFIG)
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {p}")
    except yaml.YAMLError as e:
        raise ConfigError(f"config file {p} is not valid YAML: {e}")
    if not isinstance(raw, dict):
        raise ConfigError(f"config file {p} must contain a mapping at the top level")
    env_source = os.environ.get("CITY_BRAIN_SOURCE")
    if env_source:
        raw["source"] = env_source
    env_host = os.environ.get("CITY_BRAIN_HOST")
    if env_host:
        raw["brain"] = dict(raw.get("brain") or {}, host=env_host)
    env_guardian = os.environ.get("CITY_BRAIN_GUARDIAN")
    if env_guardian:
        raw["guardian"] = dict(raw.get("guardian") or {}, mode=env_guardian)
    for k, v in (overrides or {}).items():
        raw[k] = v
    raw["path"] = str(p.resolve())
    try:
        return Config(**raw)
    except ValidationError as e:
        raise ConfigError(f"invalid config {p}: {explain_validation(e, 'config')}")
