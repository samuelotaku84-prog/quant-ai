# Metodologia de validação e proteções estatísticas

| Risco | Proteção implementada | Onde |
|---|---|---|
| **Lookahead bias** | Indicadores causais; pivôs publicados só após confirmação; Donchian exclui a barra atual; timeframe superior alinhado por `merge_asof` só após o fechamento da barra HTF; entrada na abertura seguinte. Testes truncam a série e exigem valores passados idênticos. | `features/*`, `strategies/base.py::htf_feature`, `tests/test_causality.py` |
| **Barras parciais** | Reamostragem descarta barras incompletas; WebSocket só usa klines com `x=true`; REST descarta a barra em formação. | `data/store.py`, `data/ws.py`, `data/backfill.py` |
| **Execução otimista** | Stop antes do alvo na mesma barra; gaps executados na abertura; slippage proporcional ao ATR; taxas taker; funding real. | `backtest/engine.py` |
| **Overfitting de parâmetros** | Grades pequenas; walk-forward ancorado (parâmetros escolhidos só no treino de cada dobra); estabilidade de parâmetros reportada. | `backtest/validation.py::walk_forward` |
| **Múltiplos testes** | Benjamini–Hochberg sobre todas as candidatas da execução; Deflated Sharpe com N = total de tentativas. | `lab/runner.py`, `alpha/discovery.py` |
| **Seleção por lucro histórico** | Aprovação exige TODOS os critérios (OOS, PF, dobras positivas, Monte Carlo, DSR, BH), não o maior lucro. | `configuration/approval_criteria.json` |
| **Ajuste a um ativo específico** | Aprovação no nível (estratégia, timeframe) agregando os trades OOS de todos os ativos. | `lab/runner.py` |
| **Survivorship bias** | Arquivo Vision inclui ativos deslistados; o universo histórico pode ser montado a partir dele. | `data/vision.py`, `data/universe.py` |
| **Data leakage (ML)** | Walk-forward purgado com embargo de h barras; imputação/escalonamento com estatísticas do treino; features sem cobertura no treino são removidas na dobra. | `alpha/discovery.py::ml_experiment` |
| **Autocorrelação de alvos sobrepostos** | Testes de significância em amostras não sobrepostas. | `alpha/discovery.py::_nonoverlap` |
| **Artefatos de custo** | Efeito preditivo testado no retorno bruto; negociabilidade no líquido (ver incidente abaixo). | `alpha/discovery.py` |
| **Reuso de dados para validar descobertas** | Hipóteses do Alpha Discovery são validadas em **ativos de holdout** que não participaram da descoberta, com parâmetros pré-registrados. | fluxo descrito abaixo |
| **Viés de publicação** | Todas as hipóteses e estratégias, inclusive as reprovadas, ficam registradas no banco; nada é apagado (lotes inválidos são marcados). | tabelas `experiments`, `backtests`, `audit_log` |

## Critérios de aprovação (padrão)

```json
{"min_oos_trades": 30, "min_oos_expectancy_r": 0.05, "min_oos_profit_factor": 1.1,
 "min_positive_fold_frac": 0.6, "max_mc_prob_loss": 0.2, "min_deflated_sharpe": 0.9,
 "max_bh_adjusted_p": 0.1, "max_liquidations": 0}
```

## Fluxo de uma ideia até produção (paper trading)

1. Hipótese (manual ou do Alpha Discovery) → regras matemáticas em `strategies/library.py`, com a origem documentada.
2. Strategy Lab: walk-forward em ≥ 2 anos, todos os ativos do universo de pesquisa.
3. Para ideias vindas do Alpha Discovery: validação em ativos de holdout, com parâmetros pré-registrados.
4. Aprovada → o Signal Engine passa a considerá-la; o paper trading compara o resultado ao backtest.
5. Cada nova execução do Lab reavalia a estratégia; reprovação recente anula aprovação antiga (o Signal Engine usa apenas o resultado mais recente).

## Incidente registrado: artefato de custo (2026-12-16)

O primeiro lote do Alpha Discovery (`5c21909e505a`) usava um alvo **líquido de custos em unidades de ATR**. Com ATR baixo o custo fixo pesa mais em ATRs, e por isso "volatilidade baixa → retorno menor" aparecia como descoberta (7 hipóteses "confirmadas"). Após a correção (efeito bruto e negociabilidade líquida), restou 1 hipótese, que foi **reprovada** em 30 ativos de holdout (−0,11R/trade, IC 95% [−0,156; −0,062]). O lote antigo foi marcado como invalidado, não apagado.
