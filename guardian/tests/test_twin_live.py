"""Opt-in live Twin Kafka/MCP smoke tests; skipped without partner settings."""
from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from twin_adapter import verify_twin_reading_signature
from twin_discovery import call_twin_tool_sync
from twin_kafka import TwinKafkaConsumer
from twin_adapter import twin_config, twin_mcp_session

LIVE_TWIN = bool(os.environ.get("TWIN_BASE_URL") and os.environ.get("GUARDIAN_TWIN_BEARER_KEY"))
LIVE_KAFKA = bool(os.environ.get("TWIN_KAFKA_BOOTSTRAP_SERVERS") or os.environ.get("KAFKA_BOOTSTRAP_SERVERS"))


@pytest.mark.skipif(not (LIVE_TWIN and LIVE_KAFKA),
                    reason="live Twin Kafka/MCP not configured: set Twin URL, bearer and Kafka broker settings")
def test_live_twin_kafka_receives_and_verifies_signed_telemetry():
    consumer = TwinKafkaConsumer.from_env()

    async def receive_one():
        deadline = time.monotonic() + 30
        try:
            while time.monotonic() < deadline:
                batch = await asyncio.to_thread(consumer.consume_batch)
                if batch:
                    return batch[0]
            raise TimeoutError("no Twin Kafka telemetry received within 30 seconds")
        finally:
            await asyncio.to_thread(consumer.close)

    record = asyncio.run(receive_one())
    required = {"reading_id", "device_id", "device_type", "ts", "seq", "value", "unit", "location", "status", "sig"}
    assert required <= set(record)
    public_key = call_twin_tool_sync("get_device_key", {"device_id": record["device_id"]})
    assert isinstance(public_key, str) and public_key
    assert verify_twin_reading_signature(record, public_key)


@pytest.mark.skipif(not LIVE_TWIN,
                    reason="live Twin not configured: set TWIN_BASE_URL and GUARDIAN_TWIN_BEARER_KEY")
def test_live_twin_mcp_initializes_and_lists_current_tools():
    async def list_tools():
        cfg = twin_config()
        async with twin_mcp_session(base_url=cfg["base_url"], bearer_key=cfg["bearer_key"],
                                    timeout=cfg["timeout"]) as session:
            return {tool.name for tool in (await session.list_tools()).tools}

    names = asyncio.run(asyncio.wait_for(list_tools(), timeout=30))
    assert {"list_devices", "get_device_key", "get_city_state", "quarantine_device", "isolate_device"} <= names
