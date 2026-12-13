# botgate-stats-reporter-py

[![pypi version](https://img.shields.io/pypi/v/botgate-stats-reporter-py.svg)](https://pypi.org/project/botgate-stats-reporter-py/)
[![python](https://img.shields.io/pypi/pyversions/botgate-stats-reporter-py.svg)](https://pypi.org/project/botgate-stats-reporter-py/)
[![license](https://img.shields.io/pypi/l/botgate-stats-reporter-py.svg)](https://github.com/nathan-lucca/botgate-stats-reporter-py/blob/main/LICENSE)

Módulo oficial da **[BotGate List](https://list.botgate.com.br)** para bots do Discord em Python (discord.py 2.x):

- 📊 envia as estatísticas do bot (servidores, usuários, shards) no ritmo do seu plano;
- 🗳️ recebe os **votos em tempo real**, com senha conferida em cada voto;
- 🔄 acompanha o plano sozinho (upgrade/downgrade sem reiniciar);
- 💓 envia o sinal de vida no plano Business.

Nunca derruba o bot, tem tipos (`py.typed`) e só depende do `aiohttp`. Requer **Python 3.9+**.

## 📦 Instalação

```bash
pip install botgate-stats-reporter-py
```

Usa o `discord.py` (2.x) que o seu bot já tem instalado. Forks com a mesma API (py-cord, disnake) também servem.

## 🚀 Uso básico (só estatísticas)

```python
import os

import discord
from discord.ext import commands
from botgate_reporter import BotGateReporter

reporter = BotGateReporter(
    bot_id="ID_DO_SEU_BOT",
    api_key=os.environ["BOTGATE_API_KEY"],  # painel do bot na BotGate List
)


class MeuBot(commands.Bot):
    async def setup_hook(self):
        reporter.start(self)  # começa a enviar assim que o bot ficar pronto


bot = MeuBot(command_prefix="!", intents=discord.Intents.default())
bot.run(os.environ["DISCORD_TOKEN"])
```

`start()` também funciona dentro do `on_ready` ou antes do `bot.run()` (com `commands.Bot`). Ele **não** toma o lugar do seu `on_ready`.

## 🗳️ Receber votos

### Opção 1 — servidor interno (mais simples)

```python
reporter = BotGateReporter(
    bot_id="ID_DO_SEU_BOT",
    api_key=os.environ["BOTGATE_API_KEY"],
    enable_webhooks=True,  # abre um servidor na porta 8080 (rota /webhook)
    webhook_url="https://meubot.exemplo.com/webhook",  # recomendado: endereço público do bot
)


@reporter.on("vote")
async def on_vote(vote):
    print(f"🎁 {vote['username']} ({vote['user_id']}) votou!")
    # dê o cargo, as moedas etc.
```

Ao iniciar, a biblioteca gera uma **senha forte**, cadastra o endereço + senha na BotGate e **recusa qualquer voto sem essa senha**.
Sem `webhook_url`, ela tenta descobrir o endereço (Cloud Run, localhost ou IP público na porta 8080).

> Bot hospedado na **BotGate Hosting**? Use o endereço do seu app (ex.: `https://meubot.botgate.com.br/webhook`) em `webhook_url`.

### Opção 2 — no servidor que o bot já tem

```python
reporter = BotGateReporter(
    bot_id="ID_DO_SEU_BOT",
    api_key=os.environ["BOTGATE_API_KEY"],
    webhook_url="https://meubot.exemplo.com/botgate/votos",
    auto_config=True,  # cadastra o endereço + senha na BotGate
)

# aiohttp
app.router.add_post("/botgate/votos", reporter.webhook_handler())


# FastAPI (ou Flask, Quart...): qualquer framework
@app.post("/botgate/votos")
async def votos(request: Request):
    status, body = reporter.process_webhook(request.headers.get("X-BotGate-Token"), await request.body())
    return JSONResponse(body, status_code=status)
```

Quer uma senha fixa (ex.: vários processos)? Passe `webhook_secret=os.environ["BOTGATE_WEBHOOK_SECRET"]`.

### Opção 3 — bots em vários processos (clusters)

Com `AutoShardedBot` num processo só, nada muda: a biblioteca já manda o total. Com vários processos, só o processo que tem o **shard 0** envia. Use `stats_provider` para ele mandar o total do cluster, e repasse os votos com `handle_shard_message`:

```python
async def total_do_cluster():
    # some do seu jeito (Redis, IPC...)
    return {"server_count": 12000, "user_count": 900000, "shard_count": 16}


reporter = BotGateReporter(bot_id="...", api_key="...", stats_provider=total_do_cluster)

# no processo que recebe o voto de outro processo:
reporter.handle_shard_message({"type": "BOTGATE_VOTE", "data": vote})
```

Também dá para subir só o servidor de votos, sem o reporter: `await create_vote_server(port=8080, secret=..., on_vote=...)`.

## ⚙️ Opções

| Opção             | Tipo                 | Padrão                            | O que faz                                                         |
| :---------------- | :------------------- | :-------------------------------- | :---------------------------------------------------------------- |
| `bot_id`          | `str`                | **obrigatório**                   | ID do bot no Discord.                                             |
| `api_key`         | `str`                | **obrigatório**                   | Chave do bot no painel da BotGate List.                           |
| `lang`            | `"pt-BR" \| "en-US"` | `"pt-BR"`                         | Idioma dos logs e respostas.                                      |
| `debug`           | `bool`               | `False`                           | Logs detalhados. Avisos importantes aparecem sempre.              |
| `enable_webhooks` | `bool`               | `False`                           | Abre o servidor interno de votos.                                 |
| `webhook_port`    | `int`                | `8080`                            | Porta do servidor de votos.                                       |
| `webhook_path`    | `str`                | `"/webhook"`                      | Caminho do servidor de votos.                                     |
| `webhook_url`     | `str`                | descoberto                        | Endereço público onde a BotGate entrega os votos.                 |
| `webhook_secret`  | `str`                | gerada                            | Senha dos votos (`X-BotGate-Token`). Sem ela, gera uma forte a cada início. |
| `auto_config`     | `bool`               | `True` com `enable_webhooks`      | Cadastra endereço + senha na BotGate ao iniciar.                  |
| `stats_provider`  | função (sync/async)  | —                                 | Devolve `server_count`, `user_count`, `shard_count` (clusters).   |
| `logger`          | `logging.Logger`     | `botgate_reporter`                | Use o seu logger.                                                 |
| `timeout`         | `float`              | `10.0`                            | Tempo máximo (segundos) de cada chamada à API.                    |
| `api_url`         | `str`                | `https://api-bot.botgate.com.br`  | Só para testes (ou variável `BOTGATE_API_URL`).                   |

## 📡 Eventos

```python
@reporter.on("error")
def on_error(error):
    print(error.code, error)  # INVALID_API_KEY, STATS_FAILED, WEBHOOK_SERVER_FAILED...
```

| Evento        | Quando                                             | Dados                                                         |
| :------------ | :------------------------------------------------- | :------------------------------------------------------------ |
| `ready`       | chave conferida e primeiro envio feito             | `{"bot_id", "tier", "interval_minutes"}`                      |
| `posted`      | estatísticas enviadas                              | `{"server_count", "user_count", "shard_count", ...}`          |
| `vote`        | voto recebido                                      | `{"user_id", "username", "bot_id", "bot_name", "timestamp", "is_test"}` |
| `tier_change` | o plano mudou (intervalo ajustado sozinho)         | `{"from", "to", "interval_minutes"}`                          |
| `error`       | algo falhou (a biblioteca **nunca derruba o bot**) | `BotGateError` com `.code`                                    |

Os ouvintes podem ser `def` ou `async def`. Sem ouvinte de `error`, o problema só aparece no log. Também dá para registrar sem decorator: `reporter.on("vote", minha_funcao)`.

## 🛠️ Métodos

| Método                                   | O que faz                                                      |
| :--------------------------------------- | :------------------------------------------------------------- |
| `start(client)` / `stop()`               | Liga/desliga o envio automático (e o servidor de votos).       |
| `await close()`                          | Igual ao `stop()`, esperando fechar tudo (use no `close` do bot). |
| `await send_stats()`                     | Envia as estatísticas agora.                                   |
| `await send_heartbeat()`                 | Sinal de vida manual (plano Business).                         |
| `await verify_api_key()`                 | Confere a chave e atualiza o plano.                            |
| `await get_bot_info(bot_id=None)`        | Dados do bot e do plano.                                       |
| `await get_bot_votes(limit=10, bot_id=None)` | Últimos votos e totais.                                    |
| `await get_bot_analytics(bot_id=None)`   | Métricas e tendências (depende do plano).                      |
| `await get_stats_history(period="all", bot_id=None)` | Histórico para gráficos (`daily`, `weekly`, `monthly`, `all`). |
| `await get_api_usage()`                  | Consumo da cota de API.                                        |
| `webhook_handler()`                      | Handler de votos para o seu app aiohttp.                       |
| `process_webhook(token, body)`           | Confere um voto recebido em qualquer framework.                |
| `handle_shard_message(msg)`              | Repassa votos vindos de outro processo.                        |

As consultas (`get_*`) lançam `BotGateApiError` em caso de erro, com `.status` e `.data`.

Também exportados: `create_vote_server`, `create_webhook_handler`, `process_vote_request`, `generate_webhook_secret`, `BotGateError`, `BotGateApiError`, `VERSION` e os tipos (`VoteEvent`, `BotStats`...).

## 🔄 Plano sincronizado

A cada resposta da API a biblioteca lê o seu plano: ao fazer upgrade, o intervalo de envio acelera sozinho; em `403`/`429` ela não insiste e espera o próximo ciclo; com chave inválida (`401`) o envio para e avisa uma vez.

## 🔗 Links

- [Documentação](https://docs.botgate.com.br/docs/sdk/python)
- [BotGate List](https://list.botgate.com.br) · [Status](https://status.botgate.com.br)
- [Suporte no Discord](https://www.discord.gg/xK4r9HqKKf)
- [Changelog](https://github.com/nathan-lucca/botgate-stats-reporter-py/blob/main/CHANGELOG.md)

## 📄 Licença

MIT. Veja `LICENSE`.
