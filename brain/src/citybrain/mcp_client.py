"""
MCP client of the City Brain: the only way the Brain commands or queries the Triplet C Twin.

    client = McpTwinClient("http://127.0.0.1:8000/mcp", token="tok-b")
    client.call_tool("set_valve", {"device_id": "z2-wl1", "target_state": "open", "idempotency_key": "act-..."})

The official MCP SDK is asynchronous; the Brain loop is not. The client runs one MCP session in its own thread and
event loop and exposes a blocking call_tool() with a timeout. A broken session is dropped and re-opened on the next
call. A URL ending in /sse uses the SSE transport, anything else streamable HTTP (/mcp).

Every failure becomes a TwinError with a code the orchestrator understands:
    city_unreachable   the Twin did not answer (connection refused, timeout, session lost)
    unauthorized       the bearer token was refused
    <TWIN_CODE>        the Twin answered {"status": "error", "code": "WRONG_DEVICE_TYPE", ...}
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
from typing import Any, List, Optional

for _name in ("httpx", "httpx2", "mcp"):
    logging.getLogger(_name).setLevel(logging.WARNING)


def as_list(data: Any) -> List[Any]:
    """A tool that returns a list answers one item as a bare object (one text content): always give a list."""
    if data is None:
        return []
    return data if isinstance(data, list) else [data]


class TwinError(Exception):
    def __init__(self, code: str, message: str, allowed: Optional[list] = None):
        super().__init__(message)
        self.code, self.message, self.allowed = code, message, allowed

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


def _leaf(e: BaseException) -> BaseException:
    """The first real error inside an ExceptionGroup (anyio wraps transport errors in task groups)."""
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    return e


def parse_result(result: Any) -> Any:
    """CallToolResult -> the Twin's JSON answer, or TwinError for an error answer."""
    data: Any = getattr(result, "structured_content", None)
    texts = [getattr(c, "text", None) for c in (getattr(result, "content", None) or [])]
    texts = [t for t in texts if t is not None]
    if data is None and texts:
        joined = texts[0] if len(texts) == 1 else "[" + ",".join(texts) + "]"
        try:
            data = json.loads(joined)
        except ValueError:
            data = joined
    if isinstance(data, dict) and set(data) == {"result"}:
        data = data["result"]                         # MCPServer wraps non-object returns as {"result": ...}
    if isinstance(data, dict) and data.get("status") == "error":
        raise TwinError(str(data.get("code") or "TWIN_ERROR"), str(data.get("message") or data), data.get("allowed"))
    if getattr(result, "is_error", False):
        raise TwinError("TOOL_ERROR", str(data if data is not None else "the Twin reported an error"))
    return data


class McpTwinClient:
    def __init__(self, url: str, token: Optional[str] = None, timeout_s: float = 5.0):
        self.url, self.token, self.timeout = url, token, timeout_s
        self.host = url
        self.port = ""
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="mcp-client", daemon=True)
        self._thread.start()
        self._session = None
        self._closer: Optional[asyncio.Event] = None
        self._runner: Optional[asyncio.Future] = None
        self._lock = threading.Lock()
        self.calls = 0
        self.failures = 0

    # ------------------------------------------------------------------ session (runs on the client loop)
    async def _run_session(self, ready: asyncio.Future) -> None:
        from mcp.client.session import ClientSession
        from mcp.shared._httpx_utils import create_mcp_http_client
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        try:
            async with contextlib.AsyncExitStack() as stack:
                if self.url.rstrip("/").endswith("/sse"):
                    from mcp.client.sse import sse_client
                    read, write = await stack.enter_async_context(sse_client(self.url, headers=headers, timeout=self.timeout))
                else:
                    from mcp.client.streamable_http import streamable_http_client
                    http = await stack.enter_async_context(create_mcp_http_client(headers=headers))
                    read, write = await stack.enter_async_context(streamable_http_client(self.url, http_client=http))
                session = await stack.enter_async_context(ClientSession(read, write))
                await asyncio.wait_for(session.initialize(), self.timeout)
                self._session = session
                self._closer = asyncio.Event()
                if not ready.done():
                    ready.set_result(True)
                await self._closer.wait()
        except BaseException as e:                    # noqa: BLE001 - every transport failure ends this session
            if not ready.done():
                ready.set_exception(e if isinstance(e, Exception) else RuntimeError(str(e)))
        finally:
            self._session = None

    async def _connect(self) -> None:
        ready = self._loop.create_future()
        self._runner = asyncio.ensure_future(self._run_session(ready))
        await asyncio.wait_for(ready, self.timeout)

    async def _call(self, name: str, args: dict) -> Any:
        if self._session is None:
            await self._connect()
        res = await asyncio.wait_for(self._session.call_tool(name, args), self.timeout)
        return parse_result(res)

    async def _drop(self) -> None:
        if self._closer is not None:
            self._closer.set()
        if self._runner is not None:
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(self._runner, 2.0)
        self._session, self._closer, self._runner = None, None, None

    # ------------------------------------------------------------------ blocking API (Brain thread)
    def call_tool(self, name: str, args: Optional[dict] = None) -> Any:
        with self._lock:
            self.calls += 1
            fut = asyncio.run_coroutine_threadsafe(self._call(name, dict(args or {})), self._loop)
            try:
                return fut.result(self.timeout * 2 + 1)
            except TwinError:
                raise
            except Exception as e:                    # transport, timeout, auth: drop the session, retry next call
                self.failures += 1
                asyncio.run_coroutine_threadsafe(self._drop(), self._loop).result(5)
                leaf = _leaf(e)
                text = f"{type(leaf).__name__}: {leaf}" if str(leaf) else type(leaf).__name__
                if "401" in text or "403" in text or "nauthori" in text or self._http_status() in (401, 403):
                    raise TwinError("unauthorized", f"the Twin refused the brain token at {self.url} ({text})")
                raise TwinError("city_unreachable", f"cannot reach the Twin MCP server at {self.url} ({text})")

    def _http_status(self) -> Optional[int]:
        """The HTTP status the MCP endpoint gives this token (the SDK hides it inside its error)."""
        import urllib.error
        import urllib.request
        req = urllib.request.Request(self.url, data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                                              **({"Authorization": f"Bearer {self.token}"} if self.token else {})})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
        except OSError:
            return None

    # TwinClient protocol used by the sources
    def request(self, method: str, params: dict, request_id: Optional[str] = None) -> Any:
        return self.call_tool(method, params)

    def close(self) -> None:
        with contextlib.suppress(Exception):
            asyncio.run_coroutine_threadsafe(self._drop(), self._loop).result(3)
        self._loop.call_soon_threadsafe(self._loop.stop)
