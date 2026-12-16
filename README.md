# QUANT AI

Laboratório quantitativo de pesquisa para **Binance Futures USDT-M**: monitoramento de mercado, descoberta de ineficiências, desenvolvimento e validação rigorosa de estratégias, sinais e paper trading.

> **Não é um robô de trading e não promete rentabilidade.** Não existe código de execução real de ordens. Resultados históricos não garantem resultados futuros. O score dos sinais mede a qualidade da evidência, **não** a probabilidade de lucro.

## Instalação rápida (seu computador, sinais em tempo real)

**Windows:** abra o PowerShell e cole:
```powershell
irm https://raw.githubusercontent.com/samuelotaku84-prog/quant-ai/main/scripts/install_windows.ps1 | iex
```

**Linux / macOS:** abra o terminal e cole:
```bash
curl -fsSL https://raw.githubusercontent.com/samuelotaku84-prog/quant-ai/main/scripts/install_linux.sh | bash
```

O instalador baixa tudo, configura o Telegram (opcional) e inicia. Depois, para ligar de novo, use o atalho **INICIAR QUANT AI** (Windows) ou `~/quant-ai/iniciar.sh`. Deixe a janela aberta: enquanto ela estiver aberta, os sinais chegam no Telegram na hora em que o candle fecha. O dashboard abre em http://127.0.0.1:8000.

Comandos úteis: `quant-ai telegram` (configura o bot) e `quant-ai start` (tudo em um).

## Instalação manual

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,ml]"
cp .env.example .env            # ajuste o banco e, se quiser, o Telegram
```

PostgreSQL:

```bash
sudo -u postgres psql -c "CREATE USER quant WITH PASSWORD 'troque-esta-senha';"
sudo -u postgres psql -c "CREATE DATABASE quant_ai OWNER quant;"
quant-ai initdb
```

## Uso

```bash
quant-ai universe                                    # ativos elegíveis (API ao vivo; se bloqueada, arquivo oficial)
quant-ai backfill --top 30 --timeframes 1h --days 730 --no-metrics
quant-ai backfill --top 30 --timeframes 5m --days 180 # inclui open interest (metrics)
quant-ai scan --top 30 --timeframes 15m 1h 4h 1d     # Market Scanner
quant-ai lab --top 30 --timeframes 1h 4h             # Strategy Lab (validação completa)
quant-ai alpha --top 30 --timeframe 1h               # Alpha Discovery
quant-ai signals --timeframes 1h 4h                  # Signal Engine (LONG/SHORT/AGUARDAR)
quant-ai paper-step                                  # avança o paper trading
quant-ai live --timeframes 15m 1h 4h                 # tempo real (requer acesso à API da Binance)
quant-ai report --send                               # relatório diário (Telegram)
quant-ai serve                                       # dashboard em http://127.0.0.1:8000
pytest                                               # testes
```

## Rodando automaticamente no GitHub (sem computador ligado)

O workflow `.github/workflows/quant-ai.yml` roda no GitHub Actions:

* **Todo dia (06:23 UTC):** universo → dados → scanner → sinais → paper trading → relatório no Telegram → dashboard.
* **Domingo (07:41 UTC):** também Strategy Lab e Alpha Discovery.
* O dashboard é publicado no GitHub Pages: `https://<usuário>.github.io/quant-ai/`.
* O data lake e o banco ficam guardados no cache do Actions entre as execuções.
* Para rodar na hora: aba **Actions → QUANT AI pipeline → Run workflow**.

Configuração única:
1. O dashboard é publicado na branch `gh-pages`. Se o site não aparecer, vá em **Settings → Pages → Source: Deploy from a branch → gh-pages / (root)**.
2. (Opcional) Telegram: **Settings → Secrets and variables → Actions → New repository secret**, com `QUANT_TELEGRAM_BOT_TOKEN` e `QUANT_TELEGRAM_CHAT_ID`.

Limitação: os servidores do GitHub ficam nos EUA, onde a API de futuros da Binance é bloqueada. O pipeline usa o arquivo oficial `data.binance.vision`, com cerca de 1 dia de atraso. Isso serve para pesquisa, backtests e relatório diário, mas não para sinais intradiários. Para tempo real, rode em um servidor numa região permitida.

## Documentação

* [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): análise técnica, arquitetura, recursos, plano e riscos
* [docs/FORMULAS.md](docs/FORMULAS.md): todas as fórmulas
* [docs/VALIDATION.md](docs/VALIDATION.md): proteções contra overfitting, leakage e vieses
* [docs/PROGRESS.md](docs/PROGRESS.md): o que foi feito, resultados reais e próximos passos

## Segurança

* Somente endpoints públicos da Binance; nenhuma chave de API é necessária ou armazenada.
* Não há rotas de ordens nem de saque (um teste automatizado garante isso).
* Segredos (Telegram, banco) apenas em `.env`, que não é versionado.
* Todas as alterações relevantes ficam registradas em `audit_log`.
