# Registro de progresso

## 2026-12-16 — Sessão 1: fundação + primeiros resultados reais

### Ambiente
* Python 3.13, PostgreSQL 16, 4 vCPU / 15 GB RAM.
* `fapi.binance.com` responde **"Service unavailable from a restricted location"** a partir do servidor de nuvem: a API ao vivo foi implementada, mas aqui não pôde ser exercitada contra a Binance. O sistema detecta isso e passa automaticamente a usar o arquivo oficial `data.binance.vision`.
* `api.telegram.org` e os feeds RSS não estão liberados neste servidor: a integração foi implementada e testada com unit tests, mas não houve envio real.

### Implementado e testado
| Módulo | Status | Verificação |
|---|---|---|
| Configuração (.env, segredos fora do código) | ✅ | — |
| Cliente REST (rate limit por peso, backoff, 429/418, cache, detecção de bloqueio geográfico) | ✅ | Bloqueio detectado e tratado em execução real |
| WebSocket (streams combinados, reconexão, só barras fechadas) | ✅ implementado | Não exercitado (host bloqueado aqui) |
| Arquivo Vision (klines, metrics/OI, funding, SHA-256) | ✅ | 60 ativos baixados, 0 erros |
| Universo (942 contratos listados; filtro de liquidez; exclusão não-cripto) | ✅ | 73 elegíveis ≥ US$ 20 M/24h |
| Data lake Parquet (idempotente, reamostragem sem barra parcial, gaps) | ✅ | BTC 1h: 17 520 barras, 0 lacunas |
| Indicadores, estrutura (pivôs/BOS/CHoCH/sweeps/S-R), regime | ✅ | Testes de causalidade |
| Market Scanner multi-TF (15m/1h/4h/1d) + OI + funding + correlação/beta BTC | ✅ | 30 ativos × 4 TFs em 4,6 s |
| Backtesting (taxas, slippage, funding real, gaps, liquidação, alavancagem) | ✅ | 10 testes de mecânica |
| Validação (IS/OOS, walk-forward, Monte Carlo, DSR, BH, regimes) | ✅ | Testes |
| Strategy Lab (7 estratégias, aprovação configurável, persistência) | ✅ | 336 + 29 testes reais |
| Alpha Discovery (condicional, clusters, anomalias, ML purgado) | ✅ | Teste com efeito plantado + execução real |
| Signal Engine (score 0–100, LONG/SHORT/AGUARDAR, formato pedido) | ✅ | Em AGUARDAR (nenhuma aprovada) |
| Paper trading (mesmo modelo de execução do backtest) | ✅ implementado | Sem sinais aprovados ainda → sem trades |
| Telegram | ✅ implementado | Sem envio real (não configurado/host bloqueado) |
| Market Intelligence (regimes, correlação, amplitude, funding, anomalias, RSS) | ✅ | Dados reais; RSS não exercitado aqui |
| Copy Trading Intelligence (posicionamento oficial dos top traders + importação pública) | ✅ | Dados reais de top traders |
| API FastAPI + dashboard (10 páginas) | ✅ | Todas as rotas 200; 0 erros de JS |
| Testes automatizados | ✅ | 45 testes passando |

### Resultados de pesquisa (dados reais, 2 anos de 1h, 30 ativos mais líquidos)
* **Strategy Lab, run `20261216175454-3f0de2`:** 336 testes, 12 candidatas (estratégia × TF), **0 aprovadas**.
  * Melhor candidata: `donchian_breakout@4h` — 621 trades OOS, +0,184R/trade, IC 95% [0,062; 0,310], PF 1,30, p(BH) 0,029; reprovada por Deflated Sharpe 0,11 (< 0,9) e só 56% das dobras walk-forward positivas.
  * `liquidity_sweep@1h`, `bb_mean_reversion@1h/4h`, `donchian_breakout@1h`, `trend_pullback@1h`: expectativa OOS **negativa com IC inteiramente abaixo de zero** após custos.
* **Alpha Discovery, lote `0b137cbe1111`:** 86 hipóteses, 29 significativas pós-BH no treino, 1 confirmada no holdout temporal. Modelos de ML: AUC 0,52–0,54, mas spread long/short líquido negativo na maioria das dobras → **rejeitados** (sem utilidade econômica; os modelos complexos não superaram a baseline logística).
* **Hipótese confirmada → estratégia `ema_extension_momentum`**, validada em 30 ativos de holdout com parâmetros pré-registrados: **reprovada** (−0,110R/trade, 2 193 trades, IC 95% inteiramente negativo).

**Conclusão honesta:** com os custos reais da Binance, nenhuma das estratégias clássicas testadas mostrou vantagem robusta em 1h/4h. O sistema permanece em **AGUARDAR**.

### Próximos passos
1. Rodar `quant-ai live` numa rede onde a Binance é permitida (paper trading em tempo real + WebSocket).
2. Pesquisar `donchian_breakout@4h` com mais histórico (4–5 anos) e em mais ativos, sem alterar parâmetros (teste de confirmação, não de otimização).
3. Execução com ordens limitadas (maker) no modelo de custos; muitas estratégias falham principalmente pelo custo.
4. Features de order flow com aggTrades (CVD) e de open interest em histórico mais longo.
5. Self-learning: job periódico que reexecuta o Lab, compara o paper trading com o backtest (teste de deterioração) e registra versões.
6. Agendamento (cron/systemd) de universe → backfill → scan → signals → paper → relatório diário.

## 2026-12-16 — Sessão 1 (cont.): sinais em tempo real no PC do usuário

* **GitHub Actions + Pages:** pipeline diário/semanal rodando; dashboard em https://samuelotaku84-prog.github.io/quant-ai/ (dados com ~1 dia de atraso, pois o GitHub fica nos EUA).
* **Modo de sinais "EM TESTE"** (`configuration/signal_policy.json`): libera sinais de estratégias que não passaram em todos os critérios, mas têm evidência mínima fora da amostra (≥ 100 trades, expectativa ≥ 0,10R, IC 95% acima de zero, p(BH) ≤ 0,10). Cada sinal sai marcado como **não validado**. Hoje só `donchian_breakout@4h` se qualifica. No replay dos últimos 30 dias, deu ~3,5 sinais/dia com score ≥ 35.
* **Kill switch:** se o resultado ao vivo (paper) de uma estratégia somar ≥ 15 trades com média ≤ −0,15R, ela é desligada automaticamente.
* **Telegram sem repetição:** só sinais novos são enviados; cada sinal traz sugestão de tamanho de posição.
* **Estratégias aposentadas:** `ema_extension_momentum` foi aposentada (reprovada em ativos de holdout). Reavaliá-la nos ativos da descoberta dava +0,16R, um resultado contaminado: exatamente o tipo de falso positivo que a aposentadoria evita.
* **Uso no PC:** SQLite como padrão (sem instalar banco); `quant-ai start` faz tudo; `quant-ai telegram` configura o bot e descobre o chat_id; instaladores de uma linha para Windows e Linux.
* **Bug encontrado e corrigido:** chaves BigInteger não autoincrementam no SQLite.
* **Verificado:** instalação do zero a partir do GitHub, preparação de dados e Strategy Lab em SQLite (resultados idênticos aos do PostgreSQL). A conexão ao vivo com a Binance não pôde ser exercitada aqui (bloqueio geográfico); a atualização de candles ao vivo foi testada com uma API simulada.
