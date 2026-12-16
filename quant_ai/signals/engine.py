"""Signal Engine — combina estratégias APROVADAS, regime, confirmações multi-timeframe e contexto.

Regras de honestidade:
* Somente estratégias com registro aprovado no Strategy Lab geram LONG/SHORT.
* Sem estratégia aprovada ou sem setup na última barra fechada → AGUARDAR. Nunca se fabrica sinal
  para cumprir meta diária.
* O score (0–100) mede QUALIDADE DA EVIDÊNCIA e do contexto. NÃO é probabilidade de lucro.

Composição do score (detalhes em docs/FORMULAS.md):
  evidência estatística da estratégia (OOS) ........ até 40
  desempenho OOS no regime atual .................. até 20
  confirmações multi-timeframe .................... até 15
  confluência entre estratégias aprovadas ......... até 10
  histórico OOS da estratégia neste ativo ......... até 15
  penalidades (funding contra, alta vol, amostra) . negativas
"""
from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from quant_ai.data.store import DataStore
from quant_ai.features.indicators import atr
from quant_ai.features.structure import market_structure
from quant_ai.regime.detector import classify
from quant_ai.strategies.base import htf_trend
from quant_ai.strategies.library import HTF_OF, REGISTRY

log = logging.getLogger(__name__)
MIN_SCORE = 60.0


@dataclass
class SignalOut:
    symbol: str
    timeframe: str
    direction: str
    bar_time: str
    entry: float | None = None
    stop: float | None = None
    target: float | None = None
    risk_reward: float | None = None
    score: float = 0.0
    strategies: list = field(default_factory=list)
    confirmations: list = field(default_factory=list)
    rationale: str = ""
    risks: list = field(default_factory=list)
    history: dict = field(default_factory=dict)
    max_bars: int = 96
    tier: str = "APROVADA"  # APROVADA | EM TESTE

    def dict(self):
        return asdict(self)


def signal_policy() -> dict:
    import json
    from quant_ai.config import ROOT
    p = ROOT / "configuration" / "signal_policy.json"
    d = {"observation_enabled": False, "min_oos_trades": 100, "min_oos_expectancy_r": 0.10,
         "require_ci_lower_above_zero": True, "max_bh_adjusted_p": 0.10, "min_score_approved": MIN_SCORE,
         "min_score_observation": 40.0, "kill_switch_min_trades": 15, "kill_switch_max_expectancy_r": -0.15}
    if p.exists():
        d.update({k: v for k, v in json.loads(p.read_text()).items() if not k.startswith("_")})
    return d


def live_results() -> dict:
    """Resultado REAL (paper trading ao vivo) por (estratégia, tf): {key: [R, ...]}."""
    from quant_ai.db.models import PaperPosition, Signal
    from quant_ai.db.session import session_scope
    out: dict = {}
    with session_scope() as s:
        for pos, sig in (s.query(PaperPosition, Signal).join(Signal, PaperPosition.signal_id == Signal.id)
                         .filter(PaperPosition.status == "closed")):
            name = (sig.history or {}).get("strategy")
            if name and pos.net_r is not None:
                out.setdefault((name, sig.timeframe), []).append(float(pos.net_r))
    return out


def load_strategies() -> dict:
    """Estratégias que podem gerar sinais:
    * APROVADA: passou em todos os critérios do Lab.
    * EM TESTE: não passou em tudo, mas tem evidência fora da amostra mínima (signal_policy.json);
      só é usada se observation_enabled=true, e o sinal é marcado como NÃO validado.
    Kill switch: estratégia com resultado ao vivo ruim (paper) é desligada automaticamente."""
    from quant_ai.db.models import BacktestRecord
    from quant_ai.db.models import Strategy as StrategyRow
    from quant_ai.db.session import session_scope
    pol = signal_policy()
    live = live_results()
    out = {}
    with session_scope() as s:
        rows = (s.query(BacktestRecord, StrategyRow).join(StrategyRow, BacktestRecord.strategy_id == StrategyRow.id)
                .filter(BacktestRecord.symbol == "*").order_by(BacktestRecord.created_at.desc()).all())
        seen = set()
        for rec, st in rows:
            key = (st.name, rec.timeframe)
            if key in seen or st.name not in REGISTRY or REGISTRY[st.name].spec.retired:
                continue
            seen.add(key)
            o = rec.out_of_sample or {}
            tier = None
            if rec.approved:
                tier = "APROVADA"
            elif pol["observation_enabled"]:
                lo = (o.get("expectancy_r_ci") or [None])[0]
                ok = ((o.get("trades") or 0) >= pol["min_oos_trades"]
                      and (o.get("expectancy_r") or -9) >= pol["min_oos_expectancy_r"]
                      and (not pol["require_ci_lower_above_zero"] or (lo is not None and lo > 0))
                      and (rec.bh_adjusted_p if rec.bh_adjusted_p is not None else 1) <= pol["max_bh_adjusted_p"])
                tier = "EM TESTE" if ok else None
            if not tier:
                continue
            r = live.get(key, [])
            if len(r) >= pol["kill_switch_min_trades"] and np.mean(r) <= pol["kill_switch_max_expectancy_r"]:
                log.warning("kill switch: %s@%s desligada (ao vivo: %d trades, %.2fR médio)", *key, len(r), np.mean(r))
                continue
            out[key] = {"out_of_sample": o, "regimes": rec.regimes, "walk_forward": rec.walk_forward,
                        "deflated_sharpe": rec.deflated_sharpe, "bh_adjusted_p": rec.bh_adjusted_p,
                        "lab_run_id": rec.lab_run_id, "tier": tier,
                        "live": {"trades": len(r), "expectancy_r": float(np.mean(r)) if r else None,
                                 "total_r": float(np.sum(r)) if r else 0.0}}
    return out


def load_approved(session=None) -> dict:
    """{(estratégia, tf): registro agregado mais recente aprovado}."""
    from quant_ai.db.models import BacktestRecord
    from quant_ai.db.models import Strategy as StrategyRow
    from quant_ai.db.session import session_scope
    out = {}
    with session_scope() as s:
        rows = (s.query(BacktestRecord, StrategyRow).join(StrategyRow, BacktestRecord.strategy_id == StrategyRow.id)
                .filter(BacktestRecord.symbol == "*").order_by(BacktestRecord.created_at.desc()).all())
        seen = set()
        for rec, st in rows:
            key = (st.name, rec.timeframe)
            if key in seen:
                continue
            seen.add(key)  # só o resultado MAIS RECENTE vale (reprovação recente anula aprovação antiga)
            if rec.approved:
                out[key] = {"out_of_sample": rec.out_of_sample, "regimes": rec.regimes,
                            "walk_forward": rec.walk_forward, "deflated_sharpe": rec.deflated_sharpe,
                            "bh_adjusted_p": rec.bh_adjusted_p, "lab_run_id": rec.lab_run_id}
    return out


def _evidence_points(ev: dict) -> float:
    s = ev["out_of_sample"]
    pts = 0.0
    lo = (s.get("expectancy_r_ci") or [None])[0]
    pts += 15 * min(1.0, max(0.0, (s.get("expectancy_r") or 0) / 0.3))
    pts += 10 if (lo is not None and lo > 0) else 0
    pts += 10 * min(1.0, max(0.0, ((ev.get("deflated_sharpe") or 0) - 0.9) / 0.09))
    pts += 5 * min(1.0, (s.get("trades") or 0) / 300)
    return pts


def evaluate_symbol(store: DataStore, symbol: str, tf: str, approved: dict) -> SignalOut | None:
    df = store.candles(symbol, tf)
    if len(df) < 300:
        return None
    bar_time = df.index[-1]
    hits = []
    for (name, a_tf), ev in approved.items():
        if a_tf != tf:
            continue
        strat = REGISTRY[name](**_best_params(ev, name))
        sig = strat.generate(df).iloc[-1]
        if sig["signal"] != 0 and np.isfinite(sig["stop"]) and np.isfinite(sig["target"]):
            hits.append((name, strat, sig, ev))
    if not hits:
        return None
    dirs = {int(h[2]["signal"]) for h in hits}
    if len(dirs) > 1:
        return SignalOut(symbol, tf, "AGUARDAR", bar_time.isoformat(),
                         rationale="Estratégias aprovadas em conflito (LONG e SHORT ao mesmo tempo).",
                         strategies=[h[0] for h in hits])
    d = dirs.pop()
    # aprovadas primeiro; depois a de maior evidência define os níveis de preço
    hits.sort(key=lambda h: (h[3].get("tier", "APROVADA") != "APROVADA", -_evidence_points(h[3])))
    name, strat, sig, ev = hits[0]
    last = float(df["close"].iloc[-1])
    stop, target = float(sig["stop"]), float(sig["target"])
    rr = abs(target - last) / abs(last - stop) if last != stop else None
    if rr is None or (target - last) * d <= 0 or (last - stop) * d <= 0:
        return None

    score, conf, risks = 0.0, [], []
    score += _evidence_points(ev)
    reg = classify(df).iloc[-1]
    rkey = f"{reg['direction']}|{reg['volatility']}"
    rstat = (ev.get("regimes") or {}).get(rkey)
    if rstat and rstat["trades"] >= 20:
        if rstat["expectancy_r"] > 0:
            score += 20 * min(1.0, rstat["expectancy_r"] / 0.3)
            conf.append(f"regime atual {rkey}: OOS {rstat['expectancy_r']:+.2f}R em {rstat['trades']} trades")
        else:
            score -= 15
            risks.append(f"no regime atual ({rkey}) a estratégia teve {rstat['expectancy_r']:+.2f}R OOS")
    else:
        risks.append(f"amostra pequena no regime atual ({rkey})")

    htf = HTF_OF.get(tf)
    if htf:
        ht = htf_trend(df, tf, htf).iloc[-1]
        if ht == d:
            score += 8; conf.append(f"tendência {htf} a favor")
        elif ht == -d:
            score -= 5; risks.append(f"tendência {htf} contra a operação")
    ms = market_structure(df).iloc[-1]
    if int(ms["trend"]) == d:
        score += 7; conf.append(f"estrutura {tf} a favor ({'HH/HL' if d == 1 else 'LH/LL'})")
    if len(hits) > 1:
        score += min(10, 5 * (len(hits) - 1)); conf.append(f"{len(hits)} estratégias aprovadas concordam")

    sym_hist = (ev.get("walk_forward") or {}).get("per_symbol", {}).get(symbol)
    if sym_hist and sym_hist["trades"] >= 10:
        score += 15 * min(1.0, max(0.0, sym_hist["expectancy_r"] / 0.3))
        if sym_hist["expectancy_r"] < 0:
            score -= 10; risks.append(f"neste ativo a estratégia teve {sym_hist['expectancy_r']:+.2f}R OOS")

    f = store.read("funding", symbol, "8h")
    if not f.empty:
        fr = float(f["funding_rate"].iloc[-1])
        if fr * d > 0.0003:
            score -= 8; risks.append(f"funding de {fr:.4%} contra a posição (custo de carregamento)")
    if reg["volatility"] == "HIGH_VOL":
        risks.append("volatilidade no percentil alto: maior risco de slippage e stops por ruído")
    a = float(atr(df).iloc[-1])
    risks.append(f"invalidação: fechamento além do stop {stop:.6g} ({abs(last - stop) / a:.1f} ATR)")
    score = float(np.clip(score, 0, 100))

    s = ev["out_of_sample"]
    hist = {"strategy": name, "lab_run_id": ev["lab_run_id"], "oos_trades": s.get("trades"),
            "oos_expectancy_r": s.get("expectancy_r"), "oos_expectancy_r_ci95": s.get("expectancy_r_ci"),
            "oos_win_rate": s.get("win_rate"), "oos_profit_factor": s.get("profit_factor"),
            "oos_max_drawdown_r": s.get("max_drawdown_r"), "deflated_sharpe": ev.get("deflated_sharpe"),
            "bh_adjusted_p": ev.get("bh_adjusted_p"), "regime_stats": rstat, "symbol_stats": sym_hist,
            "live": ev.get("live")}
    rationale = (f"{strat.spec.family}: {sig['reason']}. Regra: {strat.spec.rules[0 if d == 1 else 1]}. "
                 f"Entrada de referência = fechamento {last:.6g}; stop {stop:.6g}; alvo {target:.6g} "
                 f"(risco {abs(last - stop) / last:.2%}, R/R {rr:.2f}). "
                 f"Fora da amostra: {s.get('trades')} trades, expectativa {s.get('expectancy_r', 0):+.3f}R "
                 f"(IC95% {[round(x, 3) for x in s.get('expectancy_r_ci', [])]}), após taxas, slippage e funding.")
    return SignalOut(symbol, tf, "LONG" if d == 1 else "SHORT", bar_time.isoformat(), last, stop, target,
                     round(rr, 2), round(score, 1), [h[0] for h in hits], conf, rationale, risks, hist,
                     strat.max_bars(), ev.get("tier", "APROVADA"))


def _best_params(ev: dict, name: str) -> dict:
    return {}  # parâmetros padrão; a seleção por walk-forward é registrada no Lab


def generate_signals(symbols: list[str], timeframes: list[str], persist: bool = True, notify: bool = False,
                     min_score: float | None = None, store: DataStore | None = None) -> list[SignalOut]:
    store = store or DataStore()
    pol = signal_policy()
    strategies = load_strategies()
    if not strategies:
        log.warning("nenhuma estratégia aprovada (nem em teste) → todos os ativos em AGUARDAR")
        return []
    out = []
    for tf in timeframes:
        for sym in symbols:
            try:
                s = evaluate_symbol(store, sym, tf, strategies)
            except Exception:
                log.exception("signal engine falhou em %s %s", sym, tf)
                continue
            if not s:
                continue
            thr = min_score if min_score is not None else (
                pol["min_score_approved"] if s.tier == "APROVADA" else pol["min_score_observation"])
            if s.direction == "AGUARDAR" or s.score >= thr:
                out.append(s)
    new = _persist(out) if persist else out
    if notify:
        from quant_ai.notifications.telegram import send_signal
        for s in new:  # só sinais NOVOS são enviados (sem repetição a cada ciclo)
            if s.direction != "AGUARDAR":
                send_signal(s)
    return sorted(out, key=lambda s: -s.score)


def _persist(sigs: list[SignalOut]) -> list[SignalOut]:
    """Grava os sinais e devolve apenas os que ainda não existiam."""
    from quant_ai.backtest.metrics import clean
    from quant_ai.db.models import Signal
    from quant_ai.db.session import session_scope
    new = []
    with session_scope() as sess:
        for s in sigs:
            bt = pd.Timestamp(s.bar_time).to_pydatetime()
            exists = sess.query(Signal.id).filter_by(symbol=s.symbol, timeframe=s.timeframe, bar_time=bt,
                                                     direction=s.direction).first()
            if exists:
                continue
            row = clean(s.dict())
            row.pop("max_bars")
            row["bar_time"] = bt
            sess.add(Signal(**row))
            sess.flush()
            new.append(s)
    return new


def format_signal(s) -> str:
    g = s if isinstance(s, dict) else s.dict()
    if g["direction"] == "AGUARDAR":
        return f"ATIVO: {g['symbol']}\nDIREÇÃO: AGUARDAR\nTIMEFRAME: {g['timeframe'].upper()}\nMOTIVO: {g['rationale']}"
    h = g.get("history") or {}
    lines = [
        f"ATIVO: {g['symbol']}", f"DIREÇÃO: {g['direction']}", f"TIMEFRAME: {g['timeframe'].upper()}",
        f"BARRA: {g['bar_time']}",
        f"ENTRADA (ref.): {g['entry']:.6g}", f"STOP LOSS: {g['stop']:.6g}", f"TAKE PROFIT: {g['target']:.6g}",
        f"RISCO/RETORNO: 1:{g['risk_reward']}", f"SCORE: {g['score']:.0f}/100 (qualidade da evidência, não probabilidade)",
        *([f"⚠️ CONFIANÇA: EM TESTE — estratégia NÃO aprovada em todos os testes de validação. "
           f"Use risco mínimo. Resultado ao vivo até agora: {((g.get('history') or {}).get('live') or {}).get('trades', 0)} "
           f"sinais, {(((g.get('history') or {}).get('live') or {}).get('total_r') or 0):+.1f}R."]
          if g.get("tier") == "EM TESTE" else ["✅ CONFIANÇA: estratégia APROVADA na validação"]),
        *([f"TAMANHO: o stop está a {abs(g['entry'] - g['stop']) / g['entry']:.2%} da entrada. "
           f"Posição = valor que você aceita perder ÷ {abs(g['entry'] - g['stop']) / g['entry']:.4f} "
           f"(ex.: arriscar 10 USDT → posição de {10 / (abs(g['entry'] - g['stop']) / g['entry']):.0f} USDT). "
           f"Alavancagem alta aproxima a liquidação do stop."] if g.get("entry") and g.get("stop") else []),
        "", "ESTRATÉGIAS ENVOLVIDAS:", *[f"* {x}" for x in g["strategies"]],
        "", "CONFIRMAÇÕES:", *([f"* {x}" for x in g["confirmations"]] or ["* nenhuma adicional"]),
        "", "JUSTIFICATIVA:", g["rationale"],
        "", "RISCOS:", *[f"* {x}" for x in g["risks"]],
        "", "HISTÓRICO (fora da amostra, walk-forward):",
        f"* trades: {h.get('oos_trades')} | expectativa: {(h.get('oos_expectancy_r') or 0):+.3f}R | "
        f"win rate: {(h.get('oos_win_rate') or 0):.1%} | PF: {(h.get('oos_profit_factor') or 0):.2f}",
        f"* Deflated Sharpe: {h.get('deflated_sharpe')} | p ajustado (BH): {h.get('bh_adjusted_p')}",
        "Resultados passados não garantem resultados futuros.",
    ]
    return "\n".join(lines)
