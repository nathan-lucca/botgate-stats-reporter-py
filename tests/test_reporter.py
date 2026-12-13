import asyncio
import logging
import re
import socket
import unittest
from pathlib import Path

import aiohttp

import botgate_reporter
from botgate_reporter import BotGateApiError, BotGateError, BotGateReporter

from .helpers import BOT_ID, FakeApi, FakeBot, FakeClient, wait_for

ROOT = Path(__file__).resolve().parent.parent


def make(api: FakeApi, **kwargs) -> BotGateReporter:
    reporter = BotGateReporter(bot_id=BOT_ID, api_key="chave", api_url=api.url, **kwargs)
    reporter._retry_delay = 0
    return reporter


class BasicTests(unittest.TestCase):
    def test_versao_igual_ao_pyproject(self) -> None:
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        version = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M).group(1)
        self.assertEqual(botgate_reporter.__version__, version)
        self.assertEqual(botgate_reporter.VERSION, version)

    def test_exige_bot_id_e_api_key(self) -> None:
        with self.assertRaises(ValueError):
            BotGateReporter(bot_id="", api_key="x")
        with self.assertRaises(ValueError):
            BotGateReporter(bot_id="1", api_key="")

    def test_evento_desconhecido_e_alias(self) -> None:
        reporter = BotGateReporter(bot_id="1", api_key="x")
        with self.assertRaises(ValueError):
            reporter.on("votes")
        func = reporter.on("tierChange", lambda e: None)
        self.assertIn(func, reporter._listeners["tier_change"])
        reporter.off("tier_change", func)
        self.assertNotIn(func, reporter._listeners["tier_change"])

    def test_auto_config_so_com_servidor_de_votos(self) -> None:
        self.assertFalse(BotGateReporter(bot_id="1", api_key="x").auto_config)
        self.assertTrue(BotGateReporter(bot_id="1", api_key="x", enable_webhooks=True).auto_config)
        self.assertTrue(BotGateReporter(bot_id="1", api_key="x", auto_config=True).auto_config)

    def test_start_fora_do_loop_com_commands_bot_nao_toma_o_on_ready(self) -> None:
        discord = __import__("discord")
        from discord.ext import commands

        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        reporter = BotGateReporter(bot_id="1", api_key="x")
        reporter.start(bot)
        self.assertIn(reporter._on_discord_ready, bot.extra_events.get("on_ready", []))
        self.assertFalse(hasattr(bot, "on_ready"))  # o on_ready do dev continua livre
        reporter.stop()
        self.assertNotIn(reporter._on_discord_ready, bot.extra_events.get("on_ready", []))


class ReporterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.api = await FakeApi().start()
        self.reporters = []

    async def asyncTearDown(self) -> None:
        for reporter in self.reporters:
            await reporter.close()
        await self.api.close()

    def reporter(self, **kwargs) -> BotGateReporter:
        reporter = make(self.api, **kwargs)
        self.reporters.append(reporter)
        return reporter

    async def test_sem_servidor_de_votos_nao_cadastra_endereco(self) -> None:
        reporter = self.reporter()
        reporter.start(FakeClient())
        await wait_for(lambda: self.api.calls("POST", "/api/v1/bots/stats"))
        await asyncio.sleep(0.05)
        self.assertEqual(self.api.calls("POST", "/api/v1/settings/webhook"), [])
        self.assertIsNone(reporter._vote_server)

    async def test_start_envia_stats_ajusta_plano_e_emite_eventos_na_ordem(self) -> None:
        reporter = self.reporter()
        order, posted, ready = [], [], []
        reporter.on("tier_change", lambda e: order.append(("tier_change", e)))

        @reporter.on("posted")
        def on_posted(stats):
            order.append(("posted", stats))
            posted.append(stats)

        reporter.on("ready", lambda e: (order.append(("ready", e)), ready.append(e)))
        reporter.start(FakeClient(guilds=3, members=10))
        await wait_for(lambda: ready and posted)

        self.assertEqual([name for name, _ in order], ["tier_change", "posted", "ready"])
        self.assertEqual(order[0][1], {"from": "", "to": "pro", "interval_minutes": 5})
        self.assertEqual(ready[0], {"bot_id": BOT_ID, "tier": "pro", "interval_minutes": 5})
        self.assertEqual(posted[0]["server_count"], 4)
        self.assertEqual(posted[0]["user_count"], 30)

        call = self.api.calls("POST", "/api/v1/bots/stats")[0]
        self.assertEqual(call["body"]["serverCount"], 4)
        self.assertEqual(call["body"]["userCount"], 30)
        self.assertEqual(call["body"]["shardCount"], 1)
        self.assertEqual(call["body"]["botId"], BOT_ID)
        self.assertEqual(call["headers"]["Authorization"], "Bearer chave")
        self.assertEqual(
            call["headers"]["User-Agent"], f"BotGate-Stats-Reporter-Py/{botgate_reporter.__version__} (Bot: {BOT_ID})"
        )
        self.assertEqual(reporter.update_interval, 5)
        self.assertIsNotNone(reporter._stats_task)

    async def test_com_webhook_url_cadastra_senha_forte_e_o_servidor_aceita(self) -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        reporter = self.reporter(enable_webhooks=True, webhook_port=port, webhook_url="https://meubot.exemplo.com/webhook")
        votes = []
        reporter.on("vote", votes.append)
        reporter.start(FakeClient())
        await wait_for(lambda: self.api.calls("POST", "/api/v1/settings/webhook") and reporter._vote_server)

        body = self.api.calls("POST", "/api/v1/settings/webhook")[0]["body"]
        self.assertEqual(body["url"], "https://meubot.exemplo.com/webhook")
        self.assertTrue(body["isReporter"])
        self.assertRegex(body["secret"], r"^[0-9a-f]{48}$")
        self.assertEqual(body["secret"], reporter.webhook_secret)

        async with aiohttp.ClientSession() as http:
            url = f"http://127.0.0.1:{port}/webhook"
            async with http.post(url, json={"user_id": "1", "username": "x"}, headers={"X-BotGate-Token": "errada"}) as r:
                self.assertEqual(r.status, 401)
            async with http.post(url, json={"user_id": "1", "username": "x"}, headers={"X-BotGate-Token": body["secret"]}) as r:
                self.assertEqual(r.status, 200)
        await wait_for(lambda: votes)
        self.assertEqual(votes[0]["username"], "x")

        await reporter.close()
        with socket.socket() as s:  # porta liberada no close()
            s.bind(("127.0.0.1", port))

    async def test_chave_invalida_para_o_envio_e_avisa_uma_vez(self) -> None:
        self.api.routes[("GET", "/api/v1/verify")] = (401, {"success": False, "error": "Invalid API key"})
        reporter = self.reporter()
        errors = []
        reporter.on("error", errors.append)
        reporter.start(FakeClient())
        await wait_for(lambda: errors)
        await asyncio.sleep(0.05)
        result = await reporter.send_stats()

        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], BotGateError)
        self.assertEqual(errors[0].code, "INVALID_API_KEY")
        self.assertEqual(result["status"], 401)
        self.assertEqual(self.api.calls("POST", "/api/v1/bots/stats"), [])
        self.assertIsNone(reporter._stats_task)

    async def test_falha_na_coleta_nao_derruba_o_bot(self) -> None:
        def quebra():
            raise RuntimeError("coleta falhou")

        reporter = self.reporter(stats_provider=quebra)
        with self.assertLogs("botgate_reporter", level="WARNING") as logs:
            reporter.start(FakeClient())
            await wait_for(lambda: any("coleta falhou" in line for line in logs.output))
        self.assertTrue(reporter.is_running)

    async def test_stats_provider_para_clusters(self) -> None:
        async def total():
            return {"server_count": 1000, "userCount": 50000, "shard_count": 8}

        reporter = self.reporter(stats_provider=total)
        reporter.start(FakeClient())
        await wait_for(lambda: self.api.calls("POST", "/api/v1/bots/stats"))
        body = self.api.calls("POST", "/api/v1/bots/stats")[0]["body"]
        self.assertEqual((body["serverCount"], body["userCount"], body["shardCount"]), (1000, 50000, 8))

    async def test_429_nao_insiste_e_confere_o_plano(self) -> None:
        self.api.routes[("POST", "/api/v1/bots/stats")] = (429, {"success": False, "error": "Too soon"})
        reporter = self.reporter()
        errors = []
        reporter.on("error", errors.append)
        reporter.client = FakeClient()
        result = await reporter.send_stats()
        self.assertFalse(result["success"])
        self.assertEqual(result["status"], 429)
        self.assertEqual(len(self.api.calls("POST", "/api/v1/bots/stats")), 1)
        self.assertEqual(len(self.api.calls("GET", "/api/v1/verify")), 1)
        await reporter._post_stats_safely()
        self.assertEqual(errors, [])  # limite do plano não é erro

    async def test_erro_500_tenta_de_novo_3_vezes_e_avisa(self) -> None:
        self.api.routes[("POST", "/api/v1/bots/stats")] = (502, "<html>Bad Gateway</html>")
        reporter = self.reporter()
        errors = []
        reporter.on("error", errors.append)
        reporter.client = FakeClient()
        await reporter._post_stats_safely()
        self.assertEqual(len(self.api.calls("POST", "/api/v1/bots/stats")), 3)
        self.assertEqual(errors[0].code, "STATS_FAILED")

    async def test_consultas_erro_vira_bot_gate_api_error(self) -> None:
        self.api.routes[("GET", f"/api/v1/bots/{BOT_ID}/analytics")] = (403, {"success": False, "message": "Plano Free"})
        reporter = self.reporter()
        with self.assertRaises(BotGateApiError) as ctx:
            await reporter.get_bot_analytics()
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(ctx.exception.response["status"], 403)
        self.assertEqual(ctx.exception.data["message"], "Plano Free")
        self.assertIn("Plano Free", str(ctx.exception))

        self.api.routes[("GET", f"/api/v1/bots/{BOT_ID}/votes")] = lambda req: (200, {"success": True, "data": req["query"]})
        res = await reporter.get_bot_votes(5)
        self.assertEqual(res["data"]["limit"], "5")

    async def test_get_bot_info_nao_troca_o_plano_pelo_nome_do_bot(self) -> None:
        self.api.routes[("GET", f"/api/v1/bots/{BOT_ID}")] = (
            200,
            {"success": True, "data": {"id": BOT_ID, "name": "Meu Bot", "tier": "business"}},
        )
        self.api.routes[("GET", "/api/v1/bots/999")] = (
            200,
            {"success": True, "data": {"id": "999", "name": "Outro", "tier": "free"}},
        )
        reporter = self.reporter()
        await reporter.get_bot_info("999")
        self.assertEqual(reporter.current_tier, "")  # bot de outra pessoa não mexe no plano
        await reporter.get_bot_info()
        self.assertEqual(reporter.current_tier, "business")

    async def test_verify_le_o_intervalo_em_texto(self) -> None:
        reporter = self.reporter()
        self.assertTrue(await reporter.verify_api_key())
        self.assertEqual(reporter.current_tier, "pro")
        self.assertEqual(reporter.update_interval, 5)

    async def test_business_liga_o_sinal_de_vida_e_desliga_ao_mudar(self) -> None:
        self.api.routes[("GET", "/api/v1/verify")] = (
            200,
            {"success": True, "data": {"botId": BOT_ID, "tier": {"name": "business", "updateInterval": "1 minutes"}}},
        )
        self.api.routes[("POST", "/api/v1/bots/stats")] = (
            200,
            {"success": True, "data": {"botId": BOT_ID, "tier": {"name": "business", "updateIntervalMinutes": 1}}},
        )
        reporter = self.reporter()
        reporter.start(FakeClient())
        await wait_for(lambda: self.api.calls("POST", "/api/v1/heartbeat"))
        self.assertIsNotNone(reporter._heartbeat_task)
        reporter._sync_from_response({"tier": {"name": "free", "updateIntervalMinutes": 30}})
        self.assertIsNone(reporter._heartbeat_task)
        self.assertEqual(reporter.update_interval, 30)

    async def test_handle_shard_message_emite_o_voto(self) -> None:
        reporter = self.reporter()
        votes = []
        reporter.on("vote", votes.append)
        reporter.handle_shard_message({"type": "BOTGATE_VOTE", "data": {"user_id": "9", "username": "z"}})
        reporter.handle_shard_message({"type": "OUTRA"})
        self.assertEqual(len(votes), 1)
        self.assertEqual(votes[0]["user_id"], "9")

    async def test_process_webhook_para_fastapi_flask(self) -> None:
        reporter = self.reporter(webhook_secret="s3nha")
        votes = []
        reporter.on("vote", votes.append)
        self.assertEqual(reporter.process_webhook("s3nha", b'{"user_id": "3"}')[0], 200)
        self.assertEqual(reporter.process_webhook("x", b'{"user_id": "3"}')[0], 401)
        self.assertEqual(len(votes), 1)

    async def test_porta_ocupada_vira_evento_error(self) -> None:
        busy = socket.socket()
        busy.bind(("0.0.0.0", 0))
        busy.listen()
        try:
            reporter = self.reporter(enable_webhooks=True, webhook_port=busy.getsockname()[1], auto_config=False, webhook_secret="s")
            errors = []
            reporter.on("error", errors.append)
            reporter.start(FakeClient())
            await wait_for(lambda: errors)
            self.assertEqual(errors[0].code, "WEBHOOK_SERVER_FAILED")
            await wait_for(lambda: self.api.calls("POST", "/api/v1/bots/stats"))  # o resto segue normal
        finally:
            busy.close()

    async def test_erro_no_ouvinte_do_dev_nao_derruba(self) -> None:
        reporter = self.reporter()

        @reporter.on("ready")
        async def quebra_async(event):
            raise RuntimeError("bug async")

        @reporter.on("ready")
        def quebra_sync(event):
            raise RuntimeError("bug sync")

        with self.assertLogs("botgate_reporter", level="WARNING") as logs:
            reporter.start(FakeClient())
            await wait_for(lambda: sum("bug" in line for line in logs.output) >= 2)
        self.assertIsNotNone(reporter._stats_task)

    async def test_shard_que_nao_e_o_0_nao_envia(self) -> None:
        reporter = self.reporter(enable_webhooks=True, webhook_port=0)
        reporter.start(FakeClient(shard_ids=[1, 2], shard_count=4))
        await asyncio.sleep(0.2)
        self.assertEqual(self.api.requests, [])
        self.assertIsNone(reporter._vote_server)

    async def test_auto_sharded_envia_total_de_shards(self) -> None:
        reporter = self.reporter()
        reporter.start(FakeClient(shard_ids=[0, 1], shard_count=2))
        await wait_for(lambda: self.api.calls("POST", "/api/v1/bots/stats"))
        self.assertEqual(self.api.calls("POST", "/api/v1/bots/stats")[0]["body"]["shardCount"], 2)

    async def test_commands_bot_comeca_no_on_ready(self) -> None:
        bot = FakeBot(ready=False)
        reporter = self.reporter()
        # imita o start() chamado fora do event loop (ex.: no __init__ do bot)
        reporter.client = None
        reporter.is_running = False
        loop_free = asyncio.get_running_loop
        try:
            asyncio.get_running_loop = lambda: (_ for _ in ()).throw(RuntimeError())  # type: ignore[assignment]
            reporter.start(bot)
        finally:
            asyncio.get_running_loop = loop_free  # type: ignore[assignment]
        self.assertEqual(self.api.requests, [])
        await bot.dispatch_ready()
        await bot.dispatch_ready()  # reconectar não começa de novo
        await wait_for(lambda: self.api.calls("POST", "/api/v1/bots/stats"))
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.api.calls("POST", "/api/v1/bots/stats")), 1)

    async def test_espera_o_bot_ficar_pronto(self) -> None:
        client = FakeClient(ready=False)
        reporter = self.reporter()
        reporter.start(client)
        await asyncio.sleep(0.1)
        self.assertEqual(self.api.requests, [])
        client.set_ready()
        await wait_for(lambda: self.api.calls("POST", "/api/v1/bots/stats"))

    async def test_start_antes_do_login_do_discord_py(self) -> None:
        import discord

        client = discord.Client(intents=discord.Intents.none())
        if not hasattr(client, "_async_setup_hook"):
            self.skipTest("discord.py sem _async_setup_hook")
        reporter = self.reporter()
        reporter.start(client)  # loop rodando, mas o login ainda não aconteceu
        await asyncio.sleep(0.05)
        await client._async_setup_hook()
        client._ready.set()
        await wait_for(lambda: self.api.calls("POST", "/api/v1/bots/stats"), timeout=4)
        await reporter.close()
        await client.close()

    async def test_discord_py_de_verdade_no_setup_hook(self) -> None:
        import discord

        client = discord.Client(intents=discord.Intents.none())
        if not hasattr(client, "_async_setup_hook"):
            self.skipTest("discord.py sem _async_setup_hook")
        await client._async_setup_hook()  # o que o login() faz antes de chamar setup_hook
        reporter = self.reporter()
        reporter.start(client)
        await asyncio.sleep(0.05)
        self.assertEqual(self.api.requests, [])
        client._ready.set()
        await wait_for(lambda: self.api.calls("POST", "/api/v1/bots/stats"))
        self.assertEqual(self.api.calls("POST", "/api/v1/bots/stats")[0]["body"]["serverCount"], 0)
        await reporter.close()
        await client.close()


if __name__ == "__main__":
    logging.basicConfig()
    unittest.main()
