import asyncio
import json
import unittest

import aiohttp

from botgate_reporter import (
    create_vote_server,
    generate_webhook_secret,
    is_valid_token,
    process_vote_request,
)

VOTE = {
    "type": "vote",
    "bot_id": "1",
    "bot_name": "Bot",
    "user_id": "42",
    "username": "nathan",
    "timestamp": "2026-12-13T00:00:00.000Z",
    "is_test": True,
}


class SecretTests(unittest.TestCase):
    def test_senha_forte_e_comparacao(self) -> None:
        secret = generate_webhook_secret()
        self.assertEqual(len(secret), 48)
        self.assertNotEqual(secret, generate_webhook_secret())
        self.assertTrue(is_valid_token(secret, secret))
        self.assertFalse(is_valid_token("errada", secret))
        self.assertFalse(is_valid_token(None, secret))
        self.assertFalse(is_valid_token(secret, None))

    def test_process_vote_request_para_outros_frameworks(self) -> None:
        votes = []
        status, body = process_vote_request("s3nha", json.dumps(VOTE).encode(), secret="s3nha", on_vote=votes.append)
        self.assertEqual((status, body), (200, {"success": True}))
        self.assertEqual(votes[0]["user_id"], "42")

        rejected = []
        status, _ = process_vote_request("x", VOTE, secret="s3nha", on_vote=votes.append, on_rejected=rejected.append)
        self.assertEqual(status, 401)
        self.assertEqual(rejected, ["unauthorized"])
        self.assertEqual(process_vote_request("s3nha", b"{oops", secret="s3nha", on_vote=votes.append)[0], 400)
        self.assertEqual(process_vote_request("s3nha", {"x": 1}, secret="s3nha", on_vote=votes.append)[0], 200)
        self.assertEqual(process_vote_request("s3nha", "[]", secret="s3nha", on_vote=votes.append)[0], 400)


class VoteServerTests(unittest.IsolatedAsyncioTestCase):
    async def test_servidor_so_aceita_com_a_senha_certa(self) -> None:
        votes, rejected = [], []
        server = await create_vote_server(
            port=0, secret="s3nha", on_vote=votes.append, on_rejected=rejected.append, host="127.0.0.1"
        )
        url = f"http://127.0.0.1:{server.port}/webhook"
        try:
            async with aiohttp.ClientSession() as http:
                async with http.post(url, json=VOTE) as r:
                    self.assertEqual(r.status, 401)
                async with http.post(url, json=VOTE, headers={"X-BotGate-Token": "errada"}) as r:
                    self.assertEqual(r.status, 401)
                async with http.post(url, data=b"{oops", headers={"X-BotGate-Token": "s3nha"}) as r:
                    self.assertEqual(r.status, 400)
                async with http.post(url, data=b"x" * (65 * 1024), headers={"X-BotGate-Token": "s3nha"}) as r:
                    self.assertEqual(r.status, 413)
                async with http.post(f"http://127.0.0.1:{server.port}/outro", json=VOTE) as r:
                    self.assertEqual(r.status, 404)
                async with http.post(url, json=VOTE, headers={"X-BotGate-Token": "s3nha"}) as r:
                    self.assertEqual(r.status, 200)
                    self.assertEqual(await r.json(), {"success": True})
                # formato antigo { details: {...} }
                async with http.post(url, json={"details": {"userId": "7", "username": "old"}}, headers={"X-BotGate-Token": "s3nha"}) as r:
                    self.assertEqual(r.status, 200)
        finally:
            await server.close()

        self.assertEqual(len(votes), 2)
        self.assertEqual(votes[0]["username"], "nathan")
        self.assertTrue(votes[0]["is_test"])
        self.assertEqual(votes[1]["user_id"], "7")
        self.assertEqual(votes[1]["type"], "vote")
        self.assertIn("unauthorized", rejected)
        self.assertIn("too_large", rejected)

    async def test_erro_no_codigo_do_dev_nao_derruba_o_servidor(self) -> None:
        async def quebra(vote):
            raise RuntimeError("bug do dev")

        def quebra_sync(vote):
            raise RuntimeError("bug do dev")

        for callback in (quebra, quebra_sync):
            server = await create_vote_server(port=0, secret="s", on_vote=callback, host="127.0.0.1")
            try:
                async with aiohttp.ClientSession() as http:
                    for _ in range(2):
                        async with http.post(
                            f"http://127.0.0.1:{server.port}/webhook", json=VOTE, headers={"X-BotGate-Token": "s"}
                        ) as r:
                            self.assertEqual(r.status, 200)
                await asyncio.sleep(0.05)
            finally:
                await server.close()

    async def test_senha_por_funcao_pode_mudar(self) -> None:
        current = {"secret": "a"}
        votes = []
        server = await create_vote_server(port=0, secret=lambda: current["secret"], on_vote=votes.append, host="127.0.0.1")
        try:
            async with aiohttp.ClientSession() as http:
                current["secret"] = "b"
                url = f"http://127.0.0.1:{server.port}/webhook"
                async with http.post(url, json=VOTE, headers={"X-BotGate-Token": "a"}) as r:
                    self.assertEqual(r.status, 401)
                async with http.post(url, json=VOTE, headers={"X-BotGate-Token": "b"}) as r:
                    self.assertEqual(r.status, 200)
        finally:
            await server.close()
        self.assertEqual(len(votes), 1)


if __name__ == "__main__":
    unittest.main()
