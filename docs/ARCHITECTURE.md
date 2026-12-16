# QUANT AI — Análise técnica e arquitetura

> Laboratório quantitativo de pesquisa para Binance Futures USDT-M.
> **Não é um robô de execução.** Nenhuma ordem real é enviada nesta versão.
> Nenhum resultado histórico é garantia de resultado futuro.

## 1. Diagnóstico do ambiente (realizado em 2026-12-16)

| Item | Encontrado | Consequência |
|---|---|---|
| Python | 3.13 | Linguagem principal |
| PostgreSQL | 16 (local) | Banco relacional de metadados, resultados, sinais, paper trading |
| Node | 22 | Não necessário: o frontend é estático (sem etapa de build) |
| CPU / RAM / disco | 4 vCPU / 15 GB / ~60 GB livres | Suficiente para ~300 ativos × 6 timeframes em Parquet |
| `fapi.binance.com` | **HTTP 451/“restricted location”** a partir do servidor de nuvem | A API ao vivo só funciona onde a Binance permite (ex.: o computador do usuário) |
| `data.binance.vision` | **Acessível** | Arquivo oficial da Binance: klines, métricas (OI, long/short), funding, aggTrades — inclui ativos deslistados |

Por isso o sistema tem **dois provedores de dados reais** com a mesma interface:

1. `BinanceRestClient` + `BinanceStream` — API REST/WebSocket ao vivo (scanner em tempo real, paper trading).
2. `BinanceVisionClient` — arquivo histórico oficial (backfill em massa, sem consumir rate limit, e com ativos deslistados → reduz *survivorship bias*).

Nenhum dado é sintético. Os testes automatizados usam séries sintéticas **somente** para verificar fórmulas, e isso fica explícito nos testes.

## 2. Arquitetura recomendada

```
                     ┌─────────────────────────── Fontes ─────────────────────────────┐
                     │ data.binance.vision (histórico)   fapi REST   fstream WebSocket │
                     └───────────────┬────────────────────────┬──────────────┬────────┘
                                     │                        │              │
                              ┌──────▼──────┐          ┌──────▼──────┐ ┌─────▼──────┐
                              │ data/vision │          │ data/rest   │ │ data/ws    │
                              └──────┬──────┘          │ (rate limit)│ └─────┬──────┘
                                     │                 └──────┬──────┘       │
                              ┌──────▼────────────────────────▼──────────────▼──────┐
                              │ data/store  — Parquet por ativo/timeframe (data lake) │
                              └──────┬───────────────────────────────────────────────┘
                                     │
     ┌───────────────┬───────────────┼────────────────┬────────────────┬──────────────┐
┌────▼─────┐   ┌─────▼─────┐   ┌─────▼──────┐   ┌─────▼──────┐   ┌─────▼─────┐  ┌─────▼─────┐
│ features │   │  regime   │   │  scanner   │   │ strategies │   │  alpha    │  │  market   │
│indicadores│  │ detector  │   │  ranking   │   │ (regras)   │   │ discovery │  │  intel.   │
└────┬─────┘   └─────┬─────┘   └─────┬──────┘   └─────┬──────┘   └─────┬─────┘  └─────┬─────┘
     └───────────────┴───────────────┴─────┬──────────┴────────────────┴──────────────┘
                                    ┌──────▼──────┐     ┌──────────────┐
                                    │  backtest   │◄────│ lab (runner, │
                                    │ + validação │     │ aprovação)   │
                                    └──────┬──────┘     └──────────────┘
                                    ┌──────▼──────┐
                                    │  signals    │──► notifications (Telegram)
                                    └──────┬──────┘
                                    ┌──────▼──────┐
                                    │   paper     │
                                    └──────┬──────┘
                     ┌─────────────────────▼──────────────────────┐
                     │ db (PostgreSQL)  ◄──── api (FastAPI) ◄──── frontend (SPA) │
                     └────────────────────────────────────────────┘
```

Princípios:

* **Módulos independentes** com dependências em uma só direção (`data → features → strategies → backtest → lab → signals → paper`). Nenhum módulo de análise conhece o banco; a persistência fica em `lab`, `signals`, `paper` e `api`.
* **Funções puras** para indicadores, estrutura de mercado, regime e métricas → fáceis de testar e sem estado escondido.
* **Causalidade obrigatória:** toda feature no instante *t* usa apenas dados até o fechamento de *t*. Entradas acontecem na abertura de *t+1*. Há testes que verificam isso (truncar a série não pode mudar valores passados).
* **Execução real inexistente:** não há código que assine ordens. As chaves de API não são necessárias (todos os endpoints usados são públicos).

## 3. Tecnologias

| Camada | Escolha | Motivo |
|---|---|---|
| Dados tabulares | pandas, numpy, pyarrow (Parquet) | Séries temporais colunares, compressão ~10× |
| Estatística | scipy | Testes, bootstrap, distribuições |
| ML | scikit-learn, xgboost/lightgbm | Só quando superarem *baselines* fora da amostra |
| Rede | httpx (async), websockets | Concorrência com controle de peso de requisições |
| Banco | PostgreSQL 16 + SQLAlchemy 2 | Relacional, transações, JSONB para parâmetros |
| API | FastAPI + uvicorn | Async, tipagem, OpenAPI automático |
| Frontend | HTML/CSS/JS sem build, gráficos SVG próprios | Funciona offline, sem CDN, fácil de manter |
| Testes | pytest | |
| Configuração | pydantic-settings + `.env` | Segredos fora do código |

## 4. Estrutura de diretórios

```
quant_ai/
├── quant_ai/
│   ├── config.py            # configurações via variáveis de ambiente
│   ├── data/                # rest.py, ws.py, vision.py, store.py, universe.py, ratelimit.py
│   ├── db/                  # modelos SQLAlchemy e sessão
│   ├── features/            # indicators.py, structure.py
│   ├── regime/              # detector.py
│   ├── scanner/             # scanner.py
│   ├── strategies/          # base.py + biblioteca de estratégias
│   ├── backtest/            # engine.py, metrics.py, validation.py
│   ├── lab/                 # runner.py (pesquisa em grade + aprovação)
│   ├── alpha/               # descoberta de ineficiências (fase 2)
│   ├── signals/             # engine.py (score 0–100, LONG/SHORT/AGUARDAR)
│   ├── paper/               # broker.py (simulação)
│   ├── notifications/       # telegram.py
│   ├── api/                 # app.py (FastAPI)
│   └── cli.py               # linha de comando
├── frontend/                # dashboard
├── tests/
├── docs/                    # ARCHITECTURE, FORMULAS, VALIDATION, PROGRESS
├── configuration/           # critérios de validação (YAML/JSON)
└── var/                     # data lake Parquet e logs (fora do git)
```

## 5. Recursos computacionais

Estimativa para 300 ativos:

| Timeframe | Barras/ano/ativo | Total 1 ano (300 ativos) | Parquet (~25 B/linha compactado) |
|---|---|---|---|
| 5m | 105 120 | 31,5 M | ~0,8 GB |
| 15m | 35 040 | 10,5 M | ~0,3 GB |
| 1h | 8 760 | 2,6 M | ~70 MB |
| 4h/1d/1w | < 2 200 | < 0,7 M | < 20 MB |

* 1h/4h/1d/1w são **reamostrados** do 1h/15m locais → menos downloads.
* RAM: o scanner processa um ativo por vez (streaming) → < 2 GB.
* Rate limit Binance REST: 2 400 de peso/minuto por IP. O cliente usa um *token bucket* com margem de 20% e lê `X-MBX-USED-WEIGHT-1M` para se ajustar; em HTTP 429/418 faz *backoff* e respeita `Retry-After`.
* Scanner ao vivo: WebSocket `!miniTicker@arr` (todos os ativos em um stream) + klines via REST apenas para quem passa no filtro de liquidez.

## 6. Estratégia de armazenamento

* **Dados de mercado (volumosos, imutáveis):** Parquet em `var/lake/{fonte}/{símbolo}/{timeframe}.parquet`, ordenado por `open_time`, sem duplicatas. Leitura colunar rápida e barata.
* **Dados de pesquisa (relacionais, mutáveis):** PostgreSQL — universo de ativos, estratégias e versões, hipóteses, execuções de backtest, trades de backtest, aprovações, sinais, posições de paper trading, snapshots do scanner, log de auditoria.
* Todas as linhas de resultado guardam **hash dos parâmetros + hash do intervalo de dados**, garantindo reprodutibilidade.

## 7. Plano de implementação

| Fase | Conteúdo | Status |
|---|---|---|
| 1 | Configuração, cliente REST com rate limit, WebSocket, arquivo Vision, universo de ativos | ver PROGRESS.md |
| 2 | Data lake Parquet + backfill | |
| 3 | Indicadores, estrutura de mercado, regime | |
| 4 | Market Scanner | |
| 5 | Banco de dados (PostgreSQL) | |
| 6 | Biblioteca de estratégias (primeiro motor) | |
| 7 | Backtesting com custos + validação (IS/OOS, walk-forward, Monte Carlo, IC bootstrap, correção de múltiplos testes) | |
| 8 | Strategy Lab (grade símbolo × timeframe × parâmetro, aprovação configurável) | |
| 9 | Signal Engine + Paper Trading + Telegram | |
| 10 | API + Dashboard | |
| 11 | Alpha Discovery (estatística condicional + ML com validação purgada) | |
| 12 | Self-learning (monitoramento de deterioração, nova validação obrigatória) | |
| 13 | Copy-trading intelligence e Market Intelligence (fontes públicas) | |

## 8. Principais riscos

### Técnicos
* **Bloqueio geográfico** da API ao vivo (confirmado neste servidor) → provedor histórico alternativo; rodar a parte ao vivo onde a Binance é permitida.
* **Rate limits / banimento de IP** (HTTP 418) → token bucket, leitura de cabeçalhos de peso, backoff exponencial, WebSocket para dados em massa.
* **Lacunas e duplicatas** em dados → deduplicação por `open_time`, verificação de gaps no data lake.
* **Arquivos diários do Vision têm atraso de ~1 dia** → completar o trecho recente pela REST quando disponível.
* **Leaderboard/copy-trading da Binance não tem API pública documentada** → o módulo só usará fontes públicas e estáveis; nada de *scraping* frágil apresentado como dado confiável.

### Estatísticos
* **Overfitting / data snooping:** testar centenas de combinações gera “vencedores” por acaso → correção de Benjamini–Hochberg, Deflated Sharpe Ratio, exigência de desempenho OOS e walk-forward.
* **Lookahead bias:** testes automatizados de causalidade; entrada sempre na barra seguinte; em barras onde stop e alvo são tocados, assume-se o **stop** (pior caso).
* **Survivorship bias:** universo histórico inclui ativos deslistados presentes no arquivo Vision.
* **Data leakage em ML:** validação *purged + embargo* (López de Prado); nenhum *scaler* ajustado em dados de teste.
* **Não estacionariedade:** regimes mudam → métricas por regime e monitoramento de deterioração.
* **Custos subestimados:** taxas taker, slippage proporcional à volatilidade e funding são sempre aplicados.
* **Amostras pequenas:** mínimo configurável de trades; intervalos de confiança exibidos junto de cada métrica.
