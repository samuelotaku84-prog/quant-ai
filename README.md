# QUANT AI

Laboratório quantitativo de pesquisa para **Binance Futures USDT-M**: monitoramento de mercado, descoberta de ineficiências, desenvolvimento e validação rigorosa de estratégias, sinais e paper trading.

> **Não é um robô de trading e não promete rentabilidade.** Não existe código de execução real de ordens. Resultados históricos não garantem resultados futuros. O score dos sinais mede a qualidade da evidência, **não** a probabilidade de lucro.

## Instalação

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
