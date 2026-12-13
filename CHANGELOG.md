# Changelog

## 1.4.0 — 2026-12-13

A numeração passa a seguir a lib JavaScript (`@botgate/botgate-stats-reporter` 1.4.0): as duas fazem a mesma coisa.

### Correções graves
- **A 1.0.3, a 1.0.4 e a 1.0.5 não abriam:** `import botgate_reporter` dava `ImportError` (importação circular da versão). Corrigido.
- **O envio automático nunca começava** ao chamar `start()` no `setup_hook` (como o README mandava): a lib registrava o `on_ready` com o nome errado e o discord.py nunca chamava. Agora ela espera o bot ficar pronto (`wait_until_ready`) e, com `commands.Bot`, usa `add_listener`, sem tomar o lugar do `on_ready` do seu bot.

### Segurança
- **Votos com senha conferida.** O servidor de votos confere o cabeçalho `X-BotGate-Token` em todo voto (comparação segura). Antes, qualquer pessoa podia mandar um voto falso para `/webhook`.
- **Senha forte** (`secrets.token_hex(24)`), cadastrada na BotGate e guardada para conferir os votos. Antes era fraca e jogada fora.
- Limite de 64 KB no corpo dos votos.

### Estabilidade
- A configuração automática só roda com o servidor de votos ligado (`enable_webhooks=True`) ou se você pedir (`auto_config=True`). Antes ela cadastrava `http://IP:8080/webhook` em todo início, mesmo sem servidor.
- Nenhum erro derruba o bot: falhas no envio, na porta do servidor de votos ou no seu código dos eventos viram o evento `error` (ou um aviso no log).
- API key inválida (401): o envio automático para e avisa uma vez.
- `403`/`429`: não insiste e confere o plano. Erro de rede ou `5xx`: tenta de novo (5 s, 10 s).
- Tempo máximo de 10 s por chamada (antes, até 5 minutos).
- O plano não é mais trocado pelo nome do bot ao chamar `get_bot_info()`, e consultar outro bot não mexe no seu plano.
- O intervalo de envio também é lido da resposta do `/verify` (`"5 minutes"`).
- `stop()` também fecha o servidor de votos; `await close()` espera fechar tudo.

### Novidades
- Eventos `ready`, `posted`, `tier_change` e `error` (além do `vote`). Ouvintes `def` ou `async def`, com decorator ou `reporter.on("vote", funcao)`.
- Opções `webhook_url`, `webhook_secret`, `webhook_path`, `logger`, `stats_provider` e `timeout`.
- `reporter.webhook_handler()` (aiohttp) e `reporter.process_webhook(token, body)` (FastAPI, Flask...): votos no seu próprio servidor.
- `create_vote_server()`: servidor de votos independente.
- `BotGateError` (com `.code`), `BotGateApiError` (com `.status` e `.data`), `VERSION` e tipos (`VoteEvent`, `BotStats`...) exportados; pacote com `py.typed`.
- `get_bot_info`, `get_bot_votes`, `get_bot_analytics` e `get_stats_history` aceitam `bot_id`.

### Compatibilidade
- Os nomes e a ordem dos argumentos da 1.0.x continuam iguais.
- **Mudou:** `auto_config` agora vem desligado sem `enable_webhooks`; as consultas `get_*` lançam `BotGateApiError` em erro (antes devolviam o JSON de erro); `on()` com evento desconhecido dá `ValueError`.
- O `discord.py` não é mais instalado junto (use o que o seu bot já tem; para instalar junto: `pip install "botgate-stats-reporter-py[discord]"`). Assim, quem usa py-cord/nextcord/disnake não tem o pacote trocado.
- Requer Python 3.9+.

## 1.0.5 e anteriores
Veja o histórico de commits no GitHub.
