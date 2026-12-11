"""Validated Guardian integration settings and peer-facing contract constants.

Names marked CONFIRM are placeholders pending partner approval; callers must
not interpret their presence here as confirmation that a peer exposes them.
"""
from __future__ import annotations

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


MIN_HISTORY_FOR_STATISTICAL_DRIFT = 5


# CONFIRM with Twin: public MCP tool names and input/output schemas.
TWIN_TOOLS = {
    "list_devices": "list_devices",
    "get_device_key": "get_device_key",
    "get_device_state": "get_device_state",
    "get_city_state": "get_city_state",
    "get_reading": "get_reading",
    "get_readings": "get_readings",
    "isolate_device": "isolate_device",
    "quarantine_device": "quarantine_device",
    "reinstate_device": "reinstate_device",
    "release_device": "release_device",
    "rollback_reading": "rollback_reading",
    "dispatch": "dispatch",
    "set_signal_plan": "set_signal_plan",
    "set_valve": "set_valve",
    "switch_grid": "switch_grid",
    "get_command_result": "get_command_result",
}

# CONFIRM with CIVIS/Twin: stable public error vocabulary.
ERROR_CODES = {
    "cap_exceeded": "CAP_EXCEEDED",
    "device_quarantined": "DEVICE_QUARANTINED",
    "twin_unavailable": "TWIN_UNAVAILABLE",
    "preview_required": "PREVIEW_REQUIRED",
    "preview_failed": "PREVIEW_FAILED",
}

# Twin publishes telemetry to Kafka; MCP is the query/containment channel.
TWIN_SSE_PATH = "/sse"  # legacy MCP SSE transport only; not a telemetry feed
TWIN_MCP_PATH = "/mcp"


class GuardianSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=True)

    twin_base_url: str = Field(default="", alias="TWIN_BASE_URL")
    twin_bearer_key: str = Field(default="", alias="GUARDIAN_TWIN_BEARER_KEY")
    twin_mcp_timeout_seconds: float = Field(default=3.0, gt=0, alias="TWIN_MCP_TIMEOUT_SECONDS")
    brain_mcp_bearer_key: str = Field(default="", alias="GUARDIAN_BRAIN_MCP_BEARER_KEY")
    api_bearer_key: str = Field(default="", alias="GUARDIAN_API_BEARER_KEY")
    brain_webhook_bearer_key: str = Field(default="", alias="GUARDIAN_BRAIN_BEARER_KEY")
    trusted_min: float = Field(default=.7, ge=0, le=1, alias="GUARDIAN_TRUSTED_MIN")
    degraded_min: float = Field(default=.3, ge=0, le=1, alias="GUARDIAN_DEGRADED_MIN")
    r1_min: float = Field(default=.5, ge=0, le=1, alias="GUARDIAN_R1_MIN_SCORE")
    r2_min: float = Field(default=.7, ge=0, le=1, alias="GUARDIAN_R2_MIN_SCORE")
    r3_min: float = Field(default=.85, ge=0, le=1, alias="GUARDIAN_R3_MIN_SCORE")
    replay_tick_tolerance: int = Field(default=100, ge=0, alias="TWIN_REPLAY_TICK_TOLERANCE")
    verdict_retry_after_ms: int = Field(default=500, ge=1, le=60000,
                                        alias="GUARDIAN_VERDICT_RETRY_AFTER_MS")

    @model_validator(mode="after")
    def validate_policy(self):
        if not self.degraded_min < self.trusted_min:
            raise ValueError("Guardian cutoffs must satisfy degraded_min < trusted_min")
        if self.r2_min < self.trusted_min or self.r3_min < self.trusted_min:
            raise ValueError("R2 and R3 minimums must be at or above the Trusted cutoff")
        self.twin_base_url = self.twin_base_url.rstrip("/")
        return self

    @classmethod
    def from_env(cls, env=None):
        if env is None:
            return cls()
        return cls(**dict(env))
