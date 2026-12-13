"""Ferramentas dos testes: API falsa da BotGate e clientes falsos do Discord."""

import asyncio
import json
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from aiohttp import web

BOT_ID = "123456789012345678"

Route = Union[Tuple[int, Any], Callable[[Dict[str, Any]], Tuple[int, Any]]]


def default_routes() -> Dict[Tuple[str, str], Route]:
    return {
        ("GET", "/api/v1/verify"): (
            200,
            {"success": True, "data": {"botId": BOT_ID, "tier": {"name": "pro", "updateInterval": "5 minutes"}}},
        ),
        ("POST", "/api/v1/bots/stats"): (
            200,
            {"success": True, "data": {"botId": BOT_ID, "tier": {"name": "pro", "updateIntervalMinutes": 5}}},
        ),
        ("POST", "/api/v1/settings/webhook"): (200, {"success": True}),
        ("POST", "/api/v1/heartbeat"): (200, {"success": True}),
    }


class FakeApi:
    def __init__(self, routes: Optional[Dict[Tuple[str, str], Route]] = None) -> None:
        self.routes = default_routes()
        self.routes.update(routes or {})
        self.requests: List[Dict[str, Any]] = []
        self._runner: Optional[web.AppRunner] = None
        self.url = ""

    async def start(self) -> "FakeApi":
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        port = self._runner.addresses[0][1]
        self.url = f"http://127.0.0.1:{port}"
        return self

    async def close(self) -> None:
        if self._runner:
            await self._runner.cleanup()

    async def _handle(self, request: web.Request) -> web.Response:
        text = await request.text()
        record = {
            "method": request.method,
            "path": request.path,
            "query": dict(request.query),
            "headers": dict(request.headers),
            "body": json.loads(text) if text else None,
        }
        self.requests.append(record)
        route = self.routes.get((request.method, request.path))
        if route is None:
            return web.json_response({"success": False, "error": "Not found"}, status=404)
        status, data = route(record) if callable(route) else route
        if isinstance(data, str):
            return web.Response(text=data, status=status)
        return web.json_response(data, status=status)

    def calls(self, method: str, path: str) -> List[Dict[str, Any]]:
        return [r for r in self.requests if r["method"] == method and r["path"] == path]


class FakeGuild:
    def __init__(self, member_count: Optional[int]) -> None:
        self.member_count = member_count


class FakeClient:
    """Imita o necessário de um discord.Client."""

    def __init__(
        self,
        guilds: int = 3,
        members: int = 10,
        ready: bool = True,
        shard_id: Optional[int] = None,
        shard_ids: Optional[List[int]] = None,
        shard_count: Optional[int] = None,
    ) -> None:
        self.guilds = [FakeGuild(members) for _ in range(guilds)] + [FakeGuild(None)]
        self.user = "BotGate#0001"
        self.shard_id = shard_id
        if shard_ids is not None:
            self.shard_ids = shard_ids
        self.shard_count = shard_count
        self._ready_flag = ready
        self._ready_event: Optional[asyncio.Event] = None

    def _event(self) -> asyncio.Event:
        if self._ready_event is None:
            self._ready_event = asyncio.Event()
            if self._ready_flag:
                self._ready_event.set()
        return self._ready_event

    def is_ready(self) -> bool:
        return self._ready_flag

    def set_ready(self) -> None:
        self._ready_flag = True
        self._event().set()

    async def wait_until_ready(self) -> None:
        await self._event().wait()


class FakeBot(FakeClient):
    """Imita um commands.Bot (tem add_listener)."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.extra_events: Dict[str, List[Callable[..., Any]]] = {}

    def add_listener(self, func: Callable[..., Any], name: str) -> None:
        self.extra_events.setdefault(name, []).append(func)

    def remove_listener(self, func: Callable[..., Any], name: str) -> None:
        self.extra_events.get(name, []).remove(func)

    async def dispatch_ready(self) -> None:
        self.set_ready()
        for func in list(self.extra_events.get("on_ready", [])):
            await func()


async def wait_for(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    """Espera até a condição ficar verdadeira (ou falha o teste)."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not predicate():
        if loop.time() > end:
            raise AssertionError("condição não aconteceu a tempo")
        await asyncio.sleep(0.01)
