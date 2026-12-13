"""Recebimento de votos: conferência da senha, servidor próprio e handler para aiohttp."""

import asyncio
import hmac
import inspect
import json
import logging
import secrets
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple, Union

from aiohttp import web

from .models import VoteEvent

MAX_BODY_BYTES = 64 * 1024
TOKEN_HEADER = "X-BotGate-Token"

SecretSource = Union[str, None, Callable[[], Optional[str]]]
VoteCallback = Callable[[VoteEvent], Union[None, Awaitable[None]]]
RejectCallback = Callable[[str], None]

_logger = logging.getLogger("botgate_reporter")


def generate_webhook_secret() -> str:
    """Gera uma senha forte (48 caracteres) para o webhook de votos."""
    return secrets.token_hex(24)


def is_valid_token(received: Any, expected: Optional[str]) -> bool:
    """Compara a senha recebida com a esperada sem vazar tempo de comparação."""
    if not expected or not isinstance(received, str) or not received:
        return False
    return hmac.compare_digest(received.encode("utf-8"), expected.encode("utf-8"))


def to_vote_event(body: Any) -> Optional[VoteEvent]:
    """Converte o corpo recebido em VoteEvent (aceita o formato antigo ``{"details": {...}}``)."""
    if not isinstance(body, dict):
        return None
    raw = body.get("details") or body
    if not isinstance(raw, dict):
        return None

    def pick(*keys: str, default: Any = "") -> Any:
        for key in keys:
            if raw.get(key) is not None:
                return raw[key]
        return default

    vote: Dict[str, Any] = dict(raw)
    vote.update(
        type="vote",
        bot_id=str(pick("bot_id", "botId")),
        bot_name=str(pick("bot_name", "botName")),
        user_id=str(pick("user_id", "userId")),
        username=str(pick("username")),
        timestamp=str(
            pick("timestamp", default=datetime.now(timezone.utc).isoformat())
        ),
        is_test=bool(pick("is_test", "isTest", default=False)),
    )
    return vote  # type: ignore[return-value]


def _current_secret(secret: SecretSource) -> Optional[str]:
    return secret() if callable(secret) else secret


def _call_safely(callback: Callable[..., Any], *args: Any) -> None:
    """Chama o código do dev sem deixar um erro dele derrubar o servidor."""
    try:
        result = callback(*args)
    except Exception as error:
        _logger.warning("BotGate webhook: erro no callback: %s", error, exc_info=True)
        return
    if inspect.isawaitable(result):
        task = _schedule(result)
        if task is not None:
            task.add_done_callback(_log_task_error)


def _schedule(awaitable: Awaitable[Any]) -> "Optional[asyncio.Future[Any]]":
    """Agenda no event loop que está rodando. Sem loop rodando, descarta (sem avisos)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        if inspect.iscoroutine(awaitable):
            awaitable.close()
        return None
    return asyncio.ensure_future(awaitable, loop=loop)


def _log_task_error(task: "asyncio.Future[Any]") -> None:
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        _logger.warning("BotGate webhook: erro no callback: %s", error, exc_info=error)


def process_vote_request(
    token: Optional[str],
    body: Union[bytes, bytearray, str, Dict[str, Any], None],
    *,
    secret: SecretSource,
    on_vote: VoteCallback,
    on_rejected: Optional[RejectCallback] = None,
    max_body_bytes: int = MAX_BODY_BYTES,
) -> Tuple[int, Dict[str, Any]]:
    """Confere um pedido de voto e devolve ``(status_http, corpo_da_resposta)``.

    Serve para qualquer framework (FastAPI, Flask, Quart...): passe o cabeçalho
    ``X-BotGate-Token`` e o corpo cru (bytes) ou já lido (dict).
    """

    def reject(reason: str, status: int, error: str) -> Tuple[int, Dict[str, Any]]:
        if on_rejected:
            _call_safely(on_rejected, reason)
        return status, {"success": False, "error": error}

    if not is_valid_token(token, _current_secret(secret)):
        return reject("unauthorized", 401, "Unauthorized")

    parsed: Any = body
    if isinstance(body, (bytes, bytearray, str)):
        raw = body.encode("utf-8") if isinstance(body, str) else bytes(body)
        if len(raw) > max_body_bytes:
            return reject("too_large", 413, "Payload too large")
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return reject("invalid_body", 400, "Invalid JSON")

    vote = to_vote_event(parsed)
    if vote is None:
        return reject("invalid_body", 400, "Invalid payload")

    _call_safely(on_vote, vote)
    return 200, {"success": True}


def create_webhook_handler(
    *,
    secret: SecretSource,
    on_vote: VoteCallback,
    on_rejected: Optional[RejectCallback] = None,
    max_body_bytes: int = MAX_BODY_BYTES,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    """Handler de votos para um app aiohttp seu: ``app.router.add_post("/votos", handler)``."""

    async def botgate_webhook_handler(request: web.Request) -> web.Response:
        token = request.headers.get(TOKEN_HEADER)
        # Confere a senha antes de ler o corpo
        if not is_valid_token(token, _current_secret(secret)):
            status, payload = process_vote_request(
                token, b"", secret=secret, on_vote=on_vote, on_rejected=on_rejected
            )
            return web.json_response(payload, status=status)

        chunks = []
        size = 0
        async for chunk in request.content.iter_chunked(8192):
            size += len(chunk)
            if size > max_body_bytes:
                if on_rejected:
                    _call_safely(on_rejected, "too_large")
                return web.json_response(
                    {"success": False, "error": "Payload too large"}, status=413
                )
            chunks.append(chunk)

        status, payload = process_vote_request(
            token,
            b"".join(chunks),
            secret=secret,
            on_vote=on_vote,
            on_rejected=on_rejected,
            max_body_bytes=max_body_bytes,
        )
        return web.json_response(payload, status=status)

    return botgate_webhook_handler


class VoteServer:
    """Servidor de votos em execução (``create_vote_server``)."""

    def __init__(self, runner: web.AppRunner, path: str) -> None:
        self._runner = runner
        self.path = path

    @property
    def port(self) -> int:
        """Porta real em uso (útil com ``port=0``)."""
        for address in self._runner.addresses:
            if isinstance(address, tuple) and len(address) >= 2:
                return int(address[1])
        return 0

    async def close(self) -> None:
        await self._runner.cleanup()


async def create_vote_server(
    *,
    secret: SecretSource,
    on_vote: VoteCallback,
    on_rejected: Optional[RejectCallback] = None,
    port: int = 8080,
    path: str = "/webhook",
    host: str = "0.0.0.0",
    max_body_bytes: int = MAX_BODY_BYTES,
) -> VoteServer:
    """Sobe um servidor de votos independente (aiohttp). Use ``port=0`` para uma porta livre."""
    app = web.Application()
    app.router.add_post(
        path,
        create_webhook_handler(
            secret=secret,
            on_vote=on_vote,
            on_rejected=on_rejected,
            max_body_bytes=max_body_bytes,
        ),
    )
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        site = web.TCPSite(runner, host, port)
        await site.start()
    except BaseException:
        await runner.cleanup()
        raise
    return VoteServer(runner, path)
