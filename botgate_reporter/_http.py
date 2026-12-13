"""Cliente HTTP pequeno (aiohttp) para a API da BotGate."""

import asyncio
import json
from typing import Any, Callable, Dict, Optional

import aiohttp

from ._version import VERSION
from .errors import BotGateApiError


class HttpClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        bot_id: Callable[[], str],
        timeout: float = 10.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self._bot_id = bot_id
        self.timeout = timeout
        self._session: Optional[aiohttp.ClientSession] = None
        self._session_loop: Optional[asyncio.AbstractEventLoop] = None

    def user_agent(self) -> str:
        return f"BotGate-Stats-Reporter-Py/{VERSION} (Bot: {self._bot_id()})"

    def _get_session(self) -> aiohttp.ClientSession:
        loop = asyncio.get_running_loop()
        # Sessão nova se não existe, foi fechada ou pertence a outro event loop
        if (
            self._session is None
            or self._session.closed
            or self._session_loop is not loop
        ):
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout)
            )
            self._session_loop = loop
        return self._session

    async def request(
        self,
        method: str,
        path: str,
        query: Optional[Dict[str, Any]] = None,
        body: Any = None,
    ) -> Any:
        params = {k: str(v) for k, v in (query or {}).items() if v is not None}
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
            "User-Agent": self.user_agent(),
        }
        session = self._get_session()
        try:
            async with session.request(
                method,
                self.base_url + path,
                params=params or None,
                json=body,
                headers=headers,
            ) as res:
                status = res.status
                text = await res.text()
        except asyncio.TimeoutError as error:
            raise BotGateApiError("BotGate API: timeout") from error
        except aiohttp.ClientError as error:
            raise BotGateApiError(f"BotGate API: {error or 'network error'}") from error

        data: Any
        try:
            data = json.loads(text) if text else None
        except ValueError:
            data = text

        if not 200 <= status < 300:
            message = None
            if isinstance(data, dict):
                message = data.get("message") or data.get("error")
            raise BotGateApiError(
                f"BotGate API: {message or f'HTTP {status}'}", status, data
            )
        return data

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None
