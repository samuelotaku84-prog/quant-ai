# Fórmulas utilizadas

Notação: barra *t* com `O_t, H_t, L_t, C_t`, volume `V_t`, volume comprador agressor `B_t` (taker buy).
Todas as séries são **causais**: o valor em *t* usa apenas barras ≤ *t* (testado em `tests/test_causality.py`).

## Indicadores (`quant_ai/features/indicators.py`)

| Nome | Fórmula |
|---|---|
| True Range | `TR_t = max(H_t − L_t, |H_t − C_{t−1}|, |L_t − C_{t−1}|)` |
| ATR (Wilder) | `ATR_t = ATR_{t−1} + (TR_t − ATR_{t−1})/n`, n = 14 |
| EMA | `EMA_t = α·C_t + (1−α)·EMA_{t−1}`, α = 2/(n+1) |
| RSI (Wilder) | `RS = média_W(ganhos)/média_W(perdas)`, `RSI = 100 − 100/(1+RS)` |
| ADX | `+DI = 100·W(+DM)/W(TR)`, `−DI` análogo, `DX = 100·|+DI − −DI|/(+DI + −DI)`, `ADX = W(DX)` |
| Bollinger | `mid = SMA_n`, `upper/lower = mid ± k·σ_n`, `largura = 2kσ/mid`, `%b = (C − lower)/(upper − lower)` |
| Z-score | `z_t = (x_t − média_n)/σ_n` (janela até t) |
| Volume anormal | `z` de `log(1 + quote_volume)` em 50 barras |
| Desequilíbrio taker | `imb_t = (B_t − (V_t − B_t)) / V_t ∈ [−1, 1]` |
| Volatilidade realizada | `σ_ann = desvio(log-retornos, n) · √(barras por ano)` |
| Efficiency Ratio (Kaufman) | `ER = |C_t − C_{t−n}| / Σ|ΔC|` |
| Donchian | máxima/mínima das **n barras anteriores** (shift de 1 → rompimento sem lookahead) |
| Volume Profile | volume por faixa de preço (preço típico); POC = faixa de maior volume; value area = 70% do volume ao redor do POC |

## Estrutura de mercado (`quant_ai/features/structure.py`)

* **Pivô** (swing high) em *i*: `H_i = max(H_{i−k} … H_{i+k})`. Só é **publicado em i+k** (quando confirmado).
* **Tendência estrutural**: +1 se as duas últimas máximas e mínimas de swing são crescentes (HH+HL); −1 se decrescentes (LH+LL).
* **BOS**: fechamento cruza a última swing high (alta) ou low (baixa) confirmada. **CHoCH**: BOS contra a tendência estrutural vigente.
* **Liquidity sweep** (alta): `L_t < nível_suporte` e `C_t > nível_suporte`, onde nível = mínima dos pivôs confirmados nas `lookback` barras anteriores. Espelho para topo.
* **Suporte/resistência**: clusters de pivôs a menos de 0,5·ATR entre si; força = nº de toques.

## Regime (`quant_ai/regime/detector.py`)

* `inclinação = (EMA100_t − EMA100_{t−20}) / (20·ATR_t)` (em ATRs por barra).
* **TREND_UP**: inclinação > 0,02, ER(30) > 0,25 e C > EMA100. **TREND_DOWN**: espelho. Caso contrário **RANGE**.
* **Volatilidade**: percentil de `ATR/C` numa janela de 500 barras: ≥ 0,8 → HIGH_VOL; ≤ 0,2 → LOW_VOL.
* **Dinâmica**: `ATR10/ATR50` ≥ 1,15 → EXPANSION; ≤ 0,85 → CONTRACTION.

## Backtest (`quant_ai/backtest/engine.py`)

* Entrada: `E = O_{t+1} + d·s`, com `s = 0,05·ATR_t` (slippage) e `d = +1` (long) ou `−1` (short).
* Risco por unidade: `r = (E − stop)·d`. Quantidade: `q = capital·risco% / r`, limitada por `alavancagem ≤ máx`.
* Liquidação (margem isolada): `P_liq = E·(1 − d·(1/L − mmr))`. Só ocorre antes do stop se o risco configurado for > 100% do capital.
* Saída: stop (com slippage; gap → preço de abertura), alvo, ou tempo (`max_bars`). Stop e alvo na mesma barra → **stop**.
* Taxas: `q·E·taxa_taker + q·S·taxa_saída`. Funding: `Σ taxa_funding × nocional × d` nos eventos dentro da posição.
* Resultado em R: `R = PnL líquido / (q·r)`.

## Métricas (`quant_ai/backtest/metrics.py`)

| Métrica | Fórmula |
|---|---|
| Win rate | `#(R > 0)/N`, IC de **Wilson** 95% |
| Profit factor | `Σ R⁺ / |Σ R⁻|` |
| Expectativa | `média(R)`, IC 95% por **bootstrap** (2 000 reamostras) |
| p-valor | t-test unicaudal, H0: `E[R] ≤ 0` |
| Drawdown máx. | `max_t (pico_t − capital_t)/pico_t`; também em R na soma acumulada |
| Sharpe / Sortino | sobre retornos **diários** do capital (dias sem trade = 0), anualizados por √365; Sortino usa desvio negativo |
| Sharpe por trade | `média(R)/desvio(R)` (usado no Deflated Sharpe) |

## Validação (`quant_ai/backtest/validation.py`)

* **Deflated Sharpe Ratio** (Bailey & López de Prado, 2014):
  `SR₀ = √V[SR] · ((1−γ)·Φ⁻¹(1 − 1/N) + γ·Φ⁻¹(1 − 1/(N·e)))`, γ = 0,5772;
  `DSR = Φ( (SR − SR₀)·√(T−1) / √(1 − γ₃·SR + (γ₄−1)/4·SR²) )`,
  com N = nº total de tentativas (estratégias × combinações de parâmetros), V[SR] = variância dos Sharpe entre as candidatas, γ₃ = assimetria e γ₄ = curtose dos R.
* **Benjamini–Hochberg**: `p_(i)·m/i`, com mínimo acumulado de trás para frente; rejeita H0 se ≤ q.
* **Monte Carlo**: 5 000 reamostragens com reposição da sequência de R → distribuição do total e do drawdown; `P(total ≤ 0)`.

## Scanner — score de atenção (`quant_ai/scanner/scanner.py`)

Soma limitada a 100: volume z > 2 (+8/TF), |retorno z| > 3 (+8/TF), rompimento Donchian (+6/TF), sweep (+6/TF), BOS (+4/TF), expansão de volatilidade (+3/TF), tendência alinhada em ≥ 3 TFs (+12), |z da variação de OI 24h| > 2 (+8), |funding| > 0,05% (+6). **Mede anomalia, não direção nem probabilidade.**

## Signal Engine — score de qualidade (`quant_ai/signals/engine.py`)

| Componente | Pontos |
|---|---|
| Expectativa OOS da estratégia | `15 · min(1, E[R]/0,3)` |
| IC 95% da expectativa acima de zero | +10 |
| Deflated Sharpe | `10 · clip((DSR − 0,9)/0,09, 0, 1)` |
| Tamanho da amostra OOS | `5 · min(1, N/300)` |
| Expectativa OOS no regime atual (≥ 20 trades) | `20 · min(1, E/0,3)`; −15 se negativa |
| Tendência do timeframe superior a favor / contra | +8 / −5 |
| Estrutura do timeframe a favor | +7 |
| Outras estratégias aprovadas concordam | +5 cada (máx. 10) |
| Histórico OOS no ativo (≥ 10 trades) | `15 · min(1, E/0,3)`; −10 se negativo |
| Funding contra a posição (> 0,03%) | −8 |

Limitado a [0, 100]. Limiar padrão para sinal qualificado: 60.

## Alpha Discovery (`quant_ai/alpha/discovery.py`)

* Alvo bruto: `y = (ln(C_{t+h}/O_{t+1})) / (ATR_t/C_t)`. Alvo líquido: `y_net = (ln(C_{t+h}/O_{t+1}) − custo) / (ATR_t/C_t)`, custo = 2×taker + 0,05%.
* Hipótese condicional: Welch t-test do `y` no quintil extremo **vs. o restante** (limiares fixados no treino), em amostras não sobrepostas (1 a cada h barras). Confirmação exige BH (q = 5%) no treino, mesmo sinal e p < 0,05 no holdout, e `y_net` positivo na direção indicada.
