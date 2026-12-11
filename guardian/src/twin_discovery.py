"""Thin, read-only Twin MCP discovery client.

This module transports calls only. It does not implement Twin behavior. The
placeholder names and schemas are marked CONFIRM until partners approve them.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from guardian_config import TWIN_TOOLS
from twin_adapter import TwinConnectionError, twin_config, twin_mcp_session


class TwinDiscoveryError(RuntimeError):
    pass


def _tool_result_value(response: Any) -> tuple[bool, Any]:
    """Read the SDK 2.x result fields while tolerating older peer fixtures."""
    is_error = getattr(response, "is_error", None)
    if is_error is None:
        is_error = getattr(response, "isError", False)
    if is_error:
        return True, None

    structured = getattr(response, "structured_content", None)
    if structured is None:
        structured = getattr(response, "structuredContent", None)
    if structured is not None:
        # Some MCP SDK versions wrap primitive/list tool returns in {"result": ...}.
        if isinstance(structured, dict) and set(structured) == {"result"}:
            return False, structured["result"]
        return False, structured

    content = getattr(response, "content", None) or []
    text_parts = []
    for block in content:
        if isinstance(block, dict):
            text = block.get("text") if block.get("type") == "text" else None
        else:
            text = getattr(block, "text", None) if getattr(block, "type", None) == "text" else None
        if isinstance(text, str):
            text_parts.append(text)
    if text_parts:
        joined = "\n".join(text_parts)
        try:
            parsed = json.loads(joined)
            if isinstance(parsed, dict) and set(parsed) == {"result"}:
                parsed = parsed["result"]
            return False, parsed
        except json.JSONDecodeError:
            return False, joined

    model_dump = getattr(response, "model_dump", None)
    return False, model_dump(mode="json") if callable(model_dump) else response


async def discover_twin(*, timeout_seconds: float | None = None) -> dict[str, Any]:
    try:
        cfg = twin_config()
    except TwinConnectionError as exc:
        raise TwinDiscoveryError("Twin connection settings unavailable") from exc
    timeout = timeout_seconds or min(cfg["timeout"], 3.0)
    deferred_error: str | None = None
    result: dict[str, Any] = {}
    try:
        async with twin_mcp_session(base_url=cfg["base_url"], bearer_key=cfg["bearer_key"],
                                    timeout=timeout) as session:
            listed = await asyncio.wait_for(session.list_tools(), timeout=timeout)
            names = {tool.name for tool in listed.tools}
            result = {"tool_names": sorted(names)}
            # Backward-compatible fixture path for the previous mock peer.
            legacy = {"list_actions", "get_clock", "list_nodes", "get_containment_state"}
            if legacy <= names:
                for key in ("list_actions", "get_clock", "list_nodes", "get_containment_state"):
                    try:
                        response = await asyncio.wait_for(session.call_tool(key, {}), timeout=timeout)
                        is_error, value = _tool_result_value(response)
                    except Exception:
                        deferred_error = key
                        break
                    if is_error:
                        deferred_error = key
                        break
                    result[key] = value
            else:
                native_required = {"list_devices", "get_device_key", "get_city_state"}
                missing = sorted(native_required - names)
                if missing:
                    deferred_error = "expected Twin discovery tool missing: " + ", ".join(missing)
                else:
                    for key in ("list_devices", "get_city_state"):
                        try:
                            response = await asyncio.wait_for(session.call_tool(key, {}), timeout=timeout)
                            is_error, value = _tool_result_value(response)
                        except Exception:
                            deferred_error = key
                            break
                        if is_error:
                            deferred_error = key
                            break
                        result[key] = value
                    devices = result.get("list_devices")
                    if deferred_error is None and not isinstance(devices, list):
                        deferred_error = "list_devices did not return a device array"
                    keys: dict[str, str] = {}
                    if deferred_error is None:
                        for device in devices:
                            if not isinstance(device, dict) or not isinstance(device.get("device_id"), str):
                                deferred_error = "invalid device inventory record"
                                break
                            try:
                                response = await asyncio.wait_for(
                                    session.call_tool("get_device_key", {"device_id": device["device_id"]}),
                                    timeout=timeout)
                                is_error, value = _tool_result_value(response)
                            except Exception:
                                deferred_error = "get_device_key"
                                break
                            if is_error or not isinstance(value, str) or not value:
                                deferred_error = "get_device_key"
                                break
                            keys[device["device_id"]] = value
                    if deferred_error is None:
                        result["device_keys"] = keys
                        result["list_nodes"] = devices
                        result["get_clock"] = result["get_city_state"]
                        result["list_actions"] = {"actions": [
                            {"action": name} for name in ("dispatch", "set_signal_plan", "set_valve", "switch_grid")
                            if name in names
                        ]}
                        result["get_containment_state"] = {"quarantined": [
                            d["device_id"] for d in devices if d.get("status") == "quarantined"
                        ], "isolated": [d["device_id"] for d in devices if d.get("status") == "isolated"]}
    except TwinDiscoveryError:
        raise
    except Exception as exc:
        raise TwinDiscoveryError(f"Twin discovery failed: {type(exc).__name__}") from exc
    if deferred_error is not None:
        raise TwinDiscoveryError(deferred_error if deferred_error.startswith("expected Twin discovery tool missing:") else f"Twin discovery call failed: {deferred_error}")
    return result


def discover_twin_sync(*, timeout_seconds: float | None = None) -> dict[str, Any]:
    return asyncio.run(discover_twin(timeout_seconds=timeout_seconds))


async def read_twin_clock(*, timeout_seconds: float | None = None) -> Any:
    """Read the configured Twin clock directly for each token issue/verify."""
    try:
        cfg = twin_config()
    except TwinConnectionError as exc:
        raise TwinDiscoveryError("Twin clock connection settings unavailable") from exc
    timeout = timeout_seconds or min(cfg["timeout"], 3.0)
    failed = False
    try:
        async with twin_mcp_session(base_url=cfg["base_url"], bearer_key=cfg["bearer_key"],
                                    timeout=timeout) as session:
            names = {tool.name for tool in (await session.list_tools()).tools}
            tool_name = "get_clock" if "get_clock" in names else "get_city_state"
            if tool_name not in names:
                raise TwinDiscoveryError("Twin exposes neither get_city_state nor legacy get_clock")
            response = await asyncio.wait_for(session.call_tool(tool_name, {}), timeout=timeout)
            is_error, value = _tool_result_value(response)
            if not is_error:
                return value
            failed = True
    except TwinDiscoveryError:
        raise
    except Exception as exc:
        raise TwinDiscoveryError(f"Twin clock read failed: {type(exc).__name__}") from exc
    if failed:
        raise TwinDiscoveryError("Twin clock tool returned an error")


def read_twin_clock_sync(*, timeout_seconds: float | None = None) -> Any:
    return asyncio.run(read_twin_clock(timeout_seconds=timeout_seconds))


async def call_twin_tool(name: str, arguments: dict[str, Any], *, timeout_seconds: float | None = None) -> Any:
    """Call one explicitly named Twin MCP tool using Guardian's own principal."""
    try:
        cfg = twin_config()
    except TwinConnectionError as exc:
        raise TwinDiscoveryError("Twin connection settings unavailable") from exc
    timeout = timeout_seconds or cfg["timeout"]
    try:
        async with twin_mcp_session(base_url=cfg["base_url"], bearer_key=cfg["bearer_key"],
                                    timeout=timeout) as session:
            names = {tool.name for tool in (await session.list_tools()).tools}
            if name not in names:
                raise TwinDiscoveryError(f"Twin does not expose requested tool: {name}")
            response = await asyncio.wait_for(session.call_tool(name, arguments), timeout=timeout)
            is_error, value = _tool_result_value(response)
            if is_error:
                raise TwinDiscoveryError(f"Twin tool call failed: {name}")
            return value
    except TwinDiscoveryError:
        raise
    except Exception as exc:
        raise TwinDiscoveryError(f"Twin tool call failed: {name}: {type(exc).__name__}") from exc


def call_twin_tool_sync(name: str, arguments: dict[str, Any], *, timeout_seconds: float | None = None) -> Any:
    return asyncio.run(call_twin_tool(name, arguments, timeout_seconds=timeout_seconds))
