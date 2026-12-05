"""Run the bundled pod inside Pyodide and answer the demo page's requests in-process.

The app is imported unchanged. Requests reach it over the same ``httpx.ASGITransport``
the bundled view engine already uses to reach storage, so nothing here is a second
implementation of any pod behaviour — only the browser-specific plumbing around it.
"""

import asyncio
import os
from http import HTTPStatus
from typing import Any

import anyio.to_thread
import httpx


async def _run_inline(func: Any, *args: Any, **_kwargs: Any) -> Any:
    return func(*args)


# Starlette hands every sync route handler and dependency to anyio's worker-thread pool,
# and a browser tab has no threads. Running them inline on the event loop is safe here:
# exactly one visitor drives this pod, so there is no concurrency for threads to buy.
anyio.to_thread.run_sync = _run_inline

_client: httpx.AsyncClient | None = None
_lifespan_task: asyncio.Task[None] | None = None


async def start(env: dict[str, str]) -> None:
    """Configure the pod from *env*, import it, and run its startup (lifespan) hook."""
    global _client, _lifespan_task
    os.environ.update(env)
    from ldp_personal_store.main import app

    _lifespan_task, started = _begin_lifespan(app)
    await asyncio.wait({_lifespan_task, started}, return_when=asyncio.FIRST_COMPLETED)
    if not started.done():
        _lifespan_task.result()
        raise RuntimeError("pod lifespan ended before startup completed")
    started.result()
    _client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url=env["LDP_BASE_URI"],
    )


def _begin_lifespan(app: Any) -> tuple[asyncio.Task[None], asyncio.Future[None]]:
    # ASGI lifespan protocol; shutdown is never sent because the pod lives until the tab
    # closes, and every write is already on disk by then.
    loop = asyncio.get_running_loop()
    started: asyncio.Future[None] = loop.create_future()
    inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    inbox.put_nowait({"type": "lifespan.startup"})

    async def send(message: dict[str, Any]) -> None:
        if started.done():
            return
        if message["type"] == "lifespan.startup.complete":
            started.set_result(None)
        elif message["type"] == "lifespan.startup.failed":
            started.set_exception(RuntimeError(message.get("message", "pod startup failed")))

    scope = {"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}
    return loop.create_task(app(scope, inbox.get, send)), started


async def handle(
    method: str, url: str, headers: Any, body: Any
) -> tuple[int, str, list[tuple[str, str]], bytes]:
    """Serve one request; returns (status, reason phrase, header pairs, body bytes)."""
    if _client is None:
        raise RuntimeError("pod not started")
    pairs = [(str(k), str(v)) for k, v in _to_py(headers)]
    content = body.to_bytes() if hasattr(body, "to_bytes") else body
    response = await _client.request(method, url, headers=pairs, content=content or None)
    try:
        phrase = HTTPStatus(response.status_code).phrase
    except ValueError:
        phrase = ""
    return response.status_code, phrase, response.headers.multi_items(), response.content


def _to_py(value: Any) -> Any:
    return value.to_py() if hasattr(value, "to_py") else value
