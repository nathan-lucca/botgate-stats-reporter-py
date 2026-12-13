"""Reporter oficial da BotGate para bots do Discord em Python."""

import asyncio
import inspect
import logging
import os
import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple, Union
from urllib.parse import quote

import aiohttp
from aiohttp import web

from ._http import HttpClient
from .errors import BotGateApiError, BotGateError
from .i18n import STRINGS, get_strings
from .models import BotGateResponse, BotStats, VoteEvent
from .webhook import (
    VoteServer,
    _schedule,
    create_vote_server,
    create_webhook_handler,
    generate_webhook_secret,
    process_vote_request,
    to_vote_event,
)

DEFAULT_API_URL = "https://api-bot.botgate.com.br"
DEFAULT_INTERVAL_MIN = 30
HEARTBEAT_SECONDS = 5 * 60
RETRY_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 5.0

#: Eventos aceitos por ``reporter.on(...)``
EVENTS = ("ready", "posted", "vote", "tier_change", "error")
_EVENT_ALIASES = {"tierChange": "tier_change"}

_default_logger = logging.getLogger("botgate_reporter")

Listener = Callable[[Any], Union[None, Awaitable[None]]]
StatsProvider = Callable[[], Union[Dict[str, Any], Awaitable[Dict[str, Any]]]]


def _to_minutes(value: Any) -> Optional[int]:
    """Aceita 5, "5" ou "5 minutes" e devolve 5."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if value > 0 else None
    if isinstance(value, str):
        match = re.match(r"\s*(\d+)", value)
        if match and int(match.group(1)) > 0:
            return int(match.group(1))
    return None


class BotGateReporter:
    """Envia as estatísticas do bot, mantém o plano sincronizado e recebe os votos em tempo real.

    Exemplo::

        reporter = BotGateReporter(bot_id="...", api_key="...")

        class MeuBot(commands.Bot):
            async def setup_hook(self):
                reporter.start(self)
    """

    def __init__(
        self,
        bot_id: Union[str, int],
        api_key: str,
        enable_webhooks: bool = False,
        webhook_port: int = 8080,
        auto_config: Optional[bool] = None,
        debug: bool = False,
        lang: str = "pt-BR",
        api_url: Optional[str] = None,
        *,
        webhook_path: str = "/webhook",
        webhook_url: Optional[str] = None,
        webhook_secret: Optional[str] = None,
        logger: Optional[logging.Logger] = None,
        stats_provider: Optional[StatsProvider] = None,
        timeout: float = 10.0,
    ) -> None:
        self.lang = lang if lang in STRINGS else "pt-BR"
        t = get_strings(self.lang)
        if not bot_id:
            raise ValueError(f"[BotGate Reporter] {t['error_bot_id']}")
        if not api_key:
            raise ValueError(f"[BotGate Reporter] {t['error_api_key']}")

        self.bot_id = str(bot_id)
        self.api_key = api_key
        self.enable_webhooks = bool(enable_webhooks)
        self.webhook_port = webhook_port
        self.webhook_path = (
            webhook_path if webhook_path.startswith("/") else f"/{webhook_path}"
        )
        self.webhook_url = webhook_url
        # Antes da 1.4.0 rodava sempre. Agora só com o servidor de votos ligado (ou se pedir).
        self.auto_config = (
            self.enable_webhooks if auto_config is None else bool(auto_config)
        )
        self.debug = bool(debug)
        self.api_url = (
            api_url or os.environ.get("BOTGATE_API_URL") or DEFAULT_API_URL
        ).rstrip("/")
        self.stats_provider = stats_provider

        self.client: Any = None
        self.current_tier = ""
        self.update_interval = DEFAULT_INTERVAL_MIN  # minutos
        self.is_running = False

        self.logger = logger or _default_logger
        if self.debug and logger is None and not _default_logger.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(
                logging.Formatter(
                    "[BotGate Reporter] %(asctime)s %(levelname)s %(message)s"
                )
            )
            _default_logger.addHandler(handler)
        if self.debug and logger is None:
            _default_logger.setLevel(logging.DEBUG)

        self._listeners: Dict[str, List[Listener]] = {name: [] for name in EVENTS}
        self.events = self._listeners  # compatível com a 1.0.x
        self._secret: Optional[str] = webhook_secret
        self._http = HttpClient(
            self.api_url, api_key, lambda: self.bot_id, timeout=timeout
        )
        self._vote_server: Optional[VoteServer] = None
        self._stats_task: Optional["asyncio.Task[None]"] = None
        self._heartbeat_task: Optional["asyncio.Task[None]"] = None
        self._tasks: Set["asyncio.Future[Any]"] = set()
        self._launched = False
        self._listener_added = False
        self._key_invalid = False
        self._retry_delay = RETRY_DELAY_SECONDS

        self._debug(t["initialized"])

    # ─── Utilidades ─────────────────────────────────────────────────────────

    @property
    def _t(self) -> Dict[str, str]:
        return get_strings(self.lang)

    def _debug(self, message: str) -> None:
        if self.debug:
            self.logger.debug(message)

    def _spawn(
        self, awaitable: Awaitable[Any], code: str = "UNKNOWN"
    ) -> Optional["asyncio.Future[Any]"]:
        """Roda em segundo plano; erros viram evento ``error`` (nunca derrubam o bot)."""
        task = _schedule(awaitable)
        if task is None:
            return None
        self._tasks.add(task)

        def done(t: "asyncio.Future[Any]") -> None:
            self._tasks.discard(t)
            if t.cancelled():
                return
            error = t.exception()
            if error is not None:
                self._fail(code, str(error) or error.__class__.__name__, error)

        task.add_done_callback(done)
        return task

    def _fail(
        self, code: str, message: str, cause: Optional[BaseException] = None
    ) -> None:
        """Emite ``error`` se alguém estiver ouvindo; senão só registra no log."""
        if self._listeners["error"]:
            self._emit("error", BotGateError(code, message, cause))
        else:
            self.logger.warning(message)

    # ─── Eventos ────────────────────────────────────────────────────────────

    def on(self, event: str, callback: Optional[Listener] = None) -> Any:
        """Registra um ouvinte. Pode ser usado como decorator ``@reporter.on("vote")``
        ou direto ``reporter.on("vote", funcao)``. Eventos: ready, posted, vote, tier_change, error.
        """
        name = _EVENT_ALIASES.get(event, event)
        if name not in self._listeners:
            raise ValueError(
                self._t["error_unknown_event"].format(
                    event=event, events=", ".join(EVENTS)
                )
            )

        if callback is None:

            def decorator(func: Listener) -> Listener:
                self._listeners[name].append(func)
                return func

            return decorator

        self._listeners[name].append(callback)
        return callback

    def off(self, event: str, callback: Listener) -> None:
        """Remove um ouvinte registrado com ``on``."""
        name = _EVENT_ALIASES.get(event, event)
        if callback in self._listeners.get(name, []):
            self._listeners[name].remove(callback)

    def _emit(self, event: str, data: Any) -> None:
        for callback in list(self._listeners.get(event, [])):
            try:
                result = callback(data)
            except Exception as error:
                self._listener_failed(event, error)
                continue
            if inspect.isawaitable(result):
                self._spawn_listener(event, result)

    def _spawn_listener(self, event: str, awaitable: Awaitable[Any]) -> None:
        task = _schedule(awaitable)
        if task is None:
            return
        self._tasks.add(task)

        def done(t: "asyncio.Future[Any]") -> None:
            self._tasks.discard(t)
            if not t.cancelled() and t.exception() is not None:
                self._listener_failed(event, t.exception())  # type: ignore[arg-type]

        task.add_done_callback(done)

    def _listener_failed(self, event: str, error: BaseException) -> None:
        # Erro no código do dev: só registra (não dispara "error" para não entrar em loop)
        self.logger.warning(
            self._t["listener_failed"].format(event=event, msg=error), exc_info=error
        )

    # ─── Votos ──────────────────────────────────────────────────────────────

    @property
    def webhook_secret(self) -> Optional[str]:
        """Senha atual do webhook de votos (útil para repassar a um servidor próprio)."""
        return self._secret

    def _on_rejected(self, reason: str) -> None:
        if reason == "unauthorized":
            self.logger.warning(self._t["webhook_rejected"])
        else:
            self._debug(f"Webhook: {reason}")

    def _on_vote(self, vote: VoteEvent) -> None:
        self._emit("vote", vote)

    async def init_webhook_server(self) -> None:
        """Abre o servidor de votos interno (porta ``webhook_port``, caminho ``webhook_path``)."""
        if self._vote_server is not None:
            return
        try:
            self._vote_server = await create_vote_server(
                port=self.webhook_port,
                path=self.webhook_path,
                secret=lambda: self._secret,
                on_vote=self._on_vote,
                on_rejected=self._on_rejected,
            )
            self._debug(
                self._t["webhook_listening"].format(
                    port=self._vote_server.port, path=self.webhook_path
                )
            )
        except Exception as error:
            self._fail(
                "WEBHOOK_SERVER_FAILED",
                self._t["webhook_port_failed"].format(
                    port=self.webhook_port, msg=error
                ),
                error,
            )

    def webhook_handler(self) -> Callable[[web.Request], Awaitable[web.Response]]:
        """Handler de votos para o seu próprio app aiohttp: ``app.router.add_post("/votos", reporter.webhook_handler())``."""
        return create_webhook_handler(
            secret=lambda: self._secret,
            on_vote=self._on_vote,
            on_rejected=self._on_rejected,
        )

    def process_webhook(
        self, token: Optional[str], body: Union[bytes, str, Dict[str, Any], None]
    ) -> Tuple[int, Dict[str, Any]]:
        """Confere um voto recebido em outro framework (FastAPI, Flask...).

        Passe o cabeçalho ``X-BotGate-Token`` e o corpo; devolve ``(status_http, resposta)``.
        """
        return process_vote_request(
            token,
            body,
            secret=lambda: self._secret,
            on_vote=self._on_vote,
            on_rejected=self._on_rejected,
        )

    def handle_shard_message(self, message: Any) -> None:
        """Repassa votos vindos de outro processo (mensagem ``{"type": "BOTGATE_VOTE", "data": {...}}``)."""
        if isinstance(message, dict) and message.get("type") == "BOTGATE_VOTE":
            vote = to_vote_event(message.get("data"))
            if vote is not None:
                self._emit("vote", vote)

    async def setup_auto_webhook(self) -> bool:
        """Descobre o endereço de votos e cadastra na BotGate (com a senha forte). Retorna True se deu certo."""
        t = self._t
        try:
            self._debug(t["starting_auto_config"])
            if not self._secret:
                self._secret = generate_webhook_secret()
            webhook_url = self.webhook_url or await self._detect_webhook_url()
            if not webhook_url:
                raise RuntimeError(t["error_webhook_url"])
            self._debug(t["auto_config_webhook_url"].format(url=webhook_url))
            await self._http.request(
                "POST",
                "/api/v1/settings/webhook",
                body={
                    "url": webhook_url,
                    "secret": self._secret,
                    "isReporter": True,
                    "lang": self.lang,
                },
            )
            self._debug(t["auto_config_success"])
            return True
        except BotGateApiError as error:
            if error.status == 401:
                self._handle_invalid_key()
            else:
                self._fail(
                    "AUTO_CONFIG_FAILED", f"{t['auto_config_failed']}: {error}", error
                )
            return False
        except Exception as error:
            self._fail(
                "AUTO_CONFIG_FAILED", f"{t['auto_config_failed']}: {error}", error
            )
            return False

    async def _detect_webhook_url(self) -> Optional[str]:
        t = self._t
        path = self.webhook_path

        # Google Cloud Run
        service = os.environ.get("K_SERVICE")
        if service:
            try:
                async with aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=2)
                ) as session:
                    async with session.get(
                        "http://metadata.google.internal/computeMetadata/v1/project/numeric-project-id",
                        headers={"Metadata-Flavor": "Google"},
                    ) as res:
                        project = (await res.text()).strip()
            except Exception as error:
                self._debug(t["failed_gcr_metadata"])
                raise RuntimeError(t["error_gcr_webhook"]) from error
            region = os.environ.get("GOOGLE_CLOUD_REGION", "us-central1")
            self._debug(t["detected_gcr"].format(project=project))
            return f"https://{service}-{project}.{region}.run.app{path}"

        # Desenvolvimento local
        if "localhost" in self.api_url or "127.0.0.1" in self.api_url:
            self._debug(t["detected_localhost"])
            return f"http://localhost:{self.webhook_port}{path}"

        # VPS / outros: IP público
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=5)
        ) as session:
            async with session.get("https://api.ipify.org?format=json") as res:
                ip = (await res.json())["ip"]
        self._debug(t["detected_public_ip"].format(ip=ip))
        return f"http://{ip}:{self.webhook_port}{path}"

    # ─── Ciclo ──────────────────────────────────────────────────────────────

    def start(self, client: Any) -> None:
        """Liga o envio automático. Chame no ``setup_hook`` (recomendado), no ``on_ready``
        ou antes do ``bot.run`` (com ``commands.Bot``)."""
        if self.is_running:
            return
        self.client = client
        self.is_running = True

        try:
            asyncio.get_running_loop()
            in_loop = True
        except RuntimeError:
            in_loop = False

        if in_loop:
            self._spawn(self._launch(wait_ready=True))
        elif callable(getattr(client, "add_listener", None)):
            # commands.Bot: ouve o on_ready sem tomar o lugar do on_ready do dev
            client.add_listener(self._on_discord_ready, "on_ready")
            self._listener_added = True
        elif hasattr(client, "setup_hook"):
            original = client.setup_hook

            async def setup_hook_with_botgate() -> None:
                await original()
                if self.is_running:
                    self._spawn(self._launch(wait_ready=True))

            client.setup_hook = setup_hook_with_botgate
        else:
            self.is_running = False
            raise RuntimeError(f"[BotGate Reporter] {self._t['no_event_loop']}")

        self._debug(self._t["reporter_started"])

    async def _on_discord_ready(self) -> None:
        if not self._launched and self.is_running:
            await self._launch(wait_ready=False)

    def _is_leader(self) -> bool:
        """Só o processo com o shard 0 (ou bot sem shards) envia, para não duplicar."""
        client = self.client
        shard_ids = getattr(client, "shard_ids", None)
        if shard_ids:
            return 0 in shard_ids
        shard_id = getattr(client, "shard_id", None)
        return shard_id in (None, 0)

    async def _launch(self, wait_ready: bool) -> None:
        if self._launched:
            return
        self._launched = True
        leader = self._is_leader()

        if leader:
            if self.auto_config:
                if not self._secret:
                    self._secret = generate_webhook_secret()
                self._spawn(self.setup_auto_webhook(), "AUTO_CONFIG_FAILED")
            if self.enable_webhooks:
                if not self._secret:
                    self.logger.warning(self._t["webhook_no_secret"])
                await self.init_webhook_server()

        if wait_ready:
            while True:
                try:
                    await self.client.wait_until_ready()
                    break
                except RuntimeError:
                    # discord.py ainda não fez o login (start() chamado antes do bot.start)
                    if not self.is_running:
                        return
                    await asyncio.sleep(1)
        if self.is_running:
            await self._on_ready(leader)

    async def _on_ready(self, leader: bool) -> None:
        t = self._t
        self._debug(
            t["bot_ready"].format(tag=getattr(self.client, "user", None) or "?")
        )
        if not leader:
            ids = getattr(self.client, "shard_ids", None) or [
                getattr(self.client, "shard_id", "?")
            ]
            self._debug(t["shard_initialized_skip"].format(ids=ids))
            return
        self._debug(t["shard_leader_detected"])

        await self.verify_api_key()
        if self._key_invalid or not self.is_running:
            return

        await self._post_stats_safely()
        if self._stats_task is None:
            self._start_stats_loop()

        self._emit(
            "ready",
            {
                "bot_id": self.bot_id,
                "tier": self.current_tier,
                "interval_minutes": self.update_interval,
            },
        )

    def _start_stats_loop(self) -> None:
        if self._stats_task is not None:
            self._stats_task.cancel()
        self._stats_task = self._spawn(self._stats_loop(self.update_interval), "STATS_FAILED")  # type: ignore[assignment]
        self._debug(self._t["auto_stats_enabled"].format(min=self.update_interval))

    async def _stats_loop(self, minutes: int) -> None:
        while self.is_running and not self._key_invalid:
            await asyncio.sleep(minutes * 60)
            await self._post_stats_safely()

    async def _heartbeat_loop(self) -> None:
        while self.is_running and not self._key_invalid:
            result = await self.send_heartbeat()
            if not result.get("success") and result.get("status") not in (
                401,
                403,
                429,
            ):
                self._debug(f"Heartbeat: {result.get('error')}")
            await asyncio.sleep(HEARTBEAT_SECONDS)

    def _manage_heartbeat(self) -> None:
        if (
            self.current_tier.lower() == "business"
            and self.is_running
            and not self._key_invalid
        ):
            if self._heartbeat_task is None or self._heartbeat_task.done():
                self._heartbeat_task = self._spawn(self._heartbeat_loop(), "HEARTBEAT_FAILED")  # type: ignore[assignment]
                self._debug(self._t["heartbeat_enabled"])
        elif self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
            self._heartbeat_task = None

    def _cancel_loops(self) -> None:
        for task in (self._stats_task, self._heartbeat_task):
            if task is not None and task is not _current_task():
                task.cancel()
        self._stats_task = None
        self._heartbeat_task = None

    def _handle_invalid_key(self) -> None:
        if self._key_invalid:
            return
        self._key_invalid = True
        self._cancel_loops()
        self._fail("INVALID_API_KEY", self._t["api_key_invalid"])

    def stop(self) -> None:
        """Para os envios automáticos e fecha o servidor de votos interno."""
        self.is_running = False
        self._cancel_loops()
        if self._listener_added and callable(
            getattr(self.client, "remove_listener", None)
        ):
            self.client.remove_listener(self._on_discord_ready, "on_ready")
            self._listener_added = False
        server, self._vote_server = self._vote_server, None
        if server is not None:
            self._spawn(server.close())
        self._spawn(self._http.close())
        self._launched = False
        self._debug(self._t["reporter_stopped"])

    async def close(self) -> None:
        """Igual ao ``stop()``, mas espera fechar tudo (servidor de votos e conexões)."""
        self.is_running = False
        self._cancel_loops()
        if self._listener_added and callable(
            getattr(self.client, "remove_listener", None)
        ):
            self.client.remove_listener(self._on_discord_ready, "on_ready")
            self._listener_added = False
        server, self._vote_server = self._vote_server, None
        if server is not None:
            await server.close()
        pending = [task for task in self._tasks if task is not _current_task()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await self._http.close()
        self._launched = False

    async def __aenter__(self) -> "BotGateReporter":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    # ─── Envios ─────────────────────────────────────────────────────────────

    async def _collect_stats(self) -> BotStats:
        if self.stats_provider is not None:
            raw = self.stats_provider()
            if inspect.isawaitable(raw):
                raw = await raw
            raw = dict(raw or {})

            def pick(*keys: str, default: int = 0) -> int:
                for key in keys:
                    if raw.get(key) is not None:
                        return int(raw[key])
                return default

            return {
                "bot_id": self.bot_id,
                "server_count": pick("server_count", "serverCount"),
                "user_count": pick("user_count", "userCount"),
                "shard_count": pick("shard_count", "shardCount", default=1) or 1,
                "timestamp": int(time.time() * 1000),
            }

        guilds = list(getattr(self.client, "guilds", []) or [])
        return {
            "bot_id": self.bot_id,
            "server_count": len(guilds),
            "user_count": sum(
                getattr(guild, "member_count", 0) or 0 for guild in guilds
            ),
            "shard_count": getattr(self.client, "shard_count", None) or 1,
            "timestamp": int(time.time() * 1000),
        }

    async def send_stats(self) -> BotGateResponse:
        """Envia as estatísticas agora (servidores, usuários, shards)."""
        if self.client is None or not self.client.is_ready():
            return {"success": False, "error": self._t["error_client_ready"]}
        stats = await self._collect_stats()
        result = await self._post_with_retry(
            "/api/v1/bots/stats",
            {
                "botId": stats["bot_id"],
                "serverCount": stats["server_count"],
                "userCount": stats["user_count"],
                "shardCount": stats["shard_count"],
                "lang": self.lang,
                "timestamp": stats["timestamp"],
            },
        )
        if result.get("success"):
            self._debug(
                f"Stats: {stats['server_count']} servidores, {stats['user_count']} usuários"
            )
            self._emit("posted", stats)
        return result

    async def _post_stats_safely(self) -> None:
        if self._key_invalid or self.client is None or not self.client.is_ready():
            return
        try:
            result = await self.send_stats()
        except Exception as error:
            self._fail("STATS_FAILED", self._t["stats_failed"].format(msg=error), error)
            return
        if not result.get("success") and result.get("status") not in (401, 403, 429):
            self._fail(
                "STATS_FAILED", self._t["stats_failed"].format(msg=result.get("error"))
            )

    async def send_heartbeat(self) -> BotGateResponse:
        """Envia o sinal de vida (só plano Business)."""
        return await self._post_with_retry("/api/v1/heartbeat", {"lang": self.lang})

    async def verify_api_key(self) -> bool:
        """Confere a API key e atualiza o plano. Retorna True se a chave é válida."""
        try:
            data = await self._http.request(
                "GET", "/api/v1/verify", query={"lang": self.lang}
            )
        except BotGateApiError as error:
            if error.status == 401:
                self._handle_invalid_key()
            else:
                self._debug(f"{self._t['api_key_verify_failed']}: {error}")
            return False
        if isinstance(data, dict) and data.get("success"):
            self._sync_from_response(data.get("data"))
            return True
        self._debug(self._t["api_key_verify_failed"])
        return False

    async def _post_with_retry(
        self, path: str, body: Dict[str, Any], attempt: int = 1
    ) -> BotGateResponse:
        if self._key_invalid:
            return {
                "success": False,
                "error": self._t["api_key_invalid"],
                "status": 401,
            }
        try:
            data = await self._http.request("POST", path, body=body)
        except BotGateApiError as error:
            status = error.status
            if status == 401:
                self._handle_invalid_key()
                return {
                    "success": False,
                    "error": self._t["api_key_invalid"],
                    "status": 401,
                }
            # 403 = plano não permite / 429 = cedo demais: não insiste, espera o próximo ciclo
            if status in (403, 429):
                self._debug(self._t["limit_reached"].format(status=status))
                await self.verify_api_key()
                return {
                    "success": False,
                    "error": self._t["error_rate_limit"].format(status=status),
                    "status": status,
                }
            # Rede ou erro do servidor: tenta de novo com espera crescente (5 s, 10 s)
            if (status is None or status >= 500) and attempt < RETRY_ATTEMPTS:
                await asyncio.sleep(self._retry_delay * attempt)
                return await self._post_with_retry(path, body, attempt + 1)
            result: BotGateResponse = {"success": False, "error": str(error)}
            if status is not None:
                result["status"] = status
            return result

        if isinstance(data, dict) and data.get("success"):
            self._sync_from_response(data.get("data"))
        return {"success": True, "data": data}

    # ─── Consultas ──────────────────────────────────────────────────────────

    async def get_bot_info(self, bot_id: Optional[str] = None) -> Dict[str, Any]:
        """Dados completos do bot e do plano."""
        target = str(bot_id or self.bot_id)
        data = await self._http.request(
            "GET", f"/api/v1/bots/{quote(target, safe='')}", query={"lang": self.lang}
        )
        if target == self.bot_id and isinstance(data, dict) and data.get("success"):
            self._sync_from_response(data.get("data"))
        return data

    async def get_bot_votes(
        self, limit: int = 10, bot_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Últimos votos e totais."""
        target = str(bot_id or self.bot_id)
        return await self._http.request(
            "GET",
            f"/api/v1/bots/{quote(target, safe='')}/votes",
            query={"limit": limit, "lang": self.lang},
        )

    async def get_bot_analytics(self, bot_id: Optional[str] = None) -> Dict[str, Any]:
        """Métricas e tendências (depende do plano)."""
        target = str(bot_id or self.bot_id)
        return await self._http.request(
            "GET",
            f"/api/v1/bots/{quote(target, safe='')}/analytics",
            query={"lang": self.lang},
        )

    async def get_stats_history(
        self, period: str = "all", bot_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Histórico de crescimento para gráficos (``daily``, ``weekly``, ``monthly`` ou ``all``)."""
        target = str(bot_id or self.bot_id)
        return await self._http.request(
            "GET",
            f"/api/v1/bots/{quote(target, safe='')}/stats/history",
            query={"period": period, "lang": self.lang},
        )

    async def get_api_usage(self) -> Dict[str, Any]:
        """Consumo da cota de API."""
        data = await self._http.request(
            "GET", "/api/v1/usage", query={"lang": self.lang}
        )
        if isinstance(data, dict) and data.get("success"):
            self._sync_from_response(data.get("data"))
        return data

    # ─── Plano ──────────────────────────────────────────────────────────────

    def _sync_from_response(self, data: Any) -> None:
        if not isinstance(data, dict):
            return

        # A API devolve o ID real ligado à chave; se for diferente, corrige aqui
        remote_id = data.get("botId")
        if remote_id and str(remote_id) != self.bot_id:
            self._debug(
                self._t["config_mismatch"].format(local=self.bot_id, remote=remote_id)
            )
            self.bot_id = str(remote_id)

        tier = data.get("tier")
        if isinstance(tier, dict):
            tier_name = tier.get("name") or tier.get("tier")
            tier_info: Dict[str, Any] = tier
        elif isinstance(tier, str):
            tier_name, tier_info = tier, {}
        else:
            tier_name, tier_info = None, {}

        interval = None
        for candidate in (
            tier_info.get("updateIntervalMinutes"),
            tier_info.get("updateInterval"),
            (data.get("capabilities") or {}).get("updateIntervalMinutes"),
            (data.get("updates") or {}).get("updateIntervalMinutes"),
            data.get("updateIntervalMinutes"),
        ):
            interval = _to_minutes(candidate)
            if interval:
                break
        if interval:
            self._set_interval(interval)

        if tier_name and str(tier_name) != self.current_tier:
            previous = self.current_tier
            self.current_tier = str(tier_name)
            self._debug(
                self._t["plan_change_detected"].format(
                    old=previous or "—", new=self.current_tier
                )
            )
            self._manage_heartbeat()
            self._emit(
                "tier_change",
                {
                    "from": previous,
                    "to": self.current_tier,
                    "interval_minutes": self.update_interval,
                },
            )

    def _set_interval(self, minutes: int) -> None:
        if minutes == self.update_interval:
            return
        self.update_interval = minutes
        if self.is_running and self._stats_task is not None:
            self._start_stats_loop()


def _current_task() -> Optional["asyncio.Task[Any]"]:
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None
