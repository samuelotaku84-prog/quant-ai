"""Testes de scanner, store, alpha discovery (mecânica anti-leakage), signal format, RSS e regime."""
import numpy as np
import pandas as pd
import pytest

from quant_ai.alpha.discovery import _nonoverlap, build_features, conditional_hypotheses, forward_target
from quant_ai.data.rest import klines_to_frame
from quant_ai.data.store import DataStore, find_gaps, resample_ohlcv
from quant_ai.data.vision import parse_klines_csv
from quant_ai.intel.copytrading import trader_stats
from quant_ai.intel.market import parse_rss
from quant_ai.regime.detector import classify
from quant_ai.scanner.scanner import analyze_timeframe, attention_score
from quant_ai.signals.engine import SignalOut, format_signal
from quant_ai.strategies.base import htf_trend
from tests.conftest import make_ohlcv


def test_store_roundtrip_dedup_and_resample(tmp_path, ohlcv):
    st = DataStore(tmp_path)
    st.write("klines", "TEST", "1h", ohlcv.iloc[:100])
    st.write("klines", "TEST", "1h", ohlcv.iloc[50:200])  # sobreposição
    back = st.read("klines", "TEST", "1h")
    assert len(back) == 200 and back.index.is_unique
    h4 = resample_ohlcv(back, "4h", 60)
    assert h4["high"].iloc[0] == back["high"].iloc[:4].max()
    assert h4["volume"].iloc[0] == pytest.approx(back["volume"].iloc[:4].sum())
    # barra 4h incompleta no final é descartada
    part = resample_ohlcv(back.iloc[:6], "4h", 60)
    assert len(part) == 1


def test_find_gaps(ohlcv):
    df = ohlcv.drop(ohlcv.index[10:13])
    g = find_gaps(df, "1h")
    assert len(g) == 1 and g["missing_bars"].iloc[0] == 3


def test_parse_kline_formats():
    raw = (b"open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore\n"
           b"1797206400000,1,2,0.5,1.5,10,1797209999999,15,3,4,6,0\n")
    df = parse_klines_csv(raw)
    assert df["close"].iloc[0] == 1.5 and str(df.index[0].tz) == "UTC"
    df2 = parse_klines_csv(raw.split(b"\n", 1)[1])  # sem cabeçalho
    assert df2.equals(df)
    rest = klines_to_frame([[1797206400000, "1", "2", "0.5", "1.5", "10", 1797209999999, "15", 3, "4", "6", "0"]])
    assert rest["taker_buy_base"].iloc[0] == 4.0


def test_htf_alignment_no_lookahead(ohlcv):
    """O valor 4h usado na barra 1h t deve vir de uma barra 4h já FECHADA."""
    ht = htf_trend(ohlcv, "1h", "4h")
    # perturba o futuro: mudar barras depois de t não pode alterar ht até t
    t = 1500
    mod = ohlcv.copy()
    mod.iloc[t + 1:, :4] *= 3
    ht2 = htf_trend(mod, "1h", "4h")
    pd.testing.assert_series_equal(ht.iloc[:t + 1], ht2.iloc[:t + 1])


def test_scanner_snapshot(ohlcv):
    snap = analyze_timeframe(ohlcv, "1h")
    assert snap["close"] == pytest.approx(ohlcv["close"].iloc[-1])
    assert snap["regime"] in ("TREND_UP", "TREND_DOWN", "RANGE")
    score, why = attention_score({"1h": snap}, {"oi_change_z": 3.0})
    assert 0 <= score <= 100 and any("open interest" in w for w in why)


def test_regime_labels_trend():
    up = make_ohlcv(n=1500, drift=0.003, vol=0.005)
    r = classify(up)
    assert (r["direction"].iloc[-300:] == "TREND_UP").mean() > 0.6


def test_forward_target_is_future_only(ohlcv):
    y = forward_target(ohlcv, 4, 0.0)
    assert y.iloc[-4:].isna().all()  # sem futuro → NaN, nunca preenchido
    f = build_features(ohlcv)
    assert "y" not in f.columns


def test_alpha_finds_planted_effect_and_rejects_noise():
    """Planta efeito real (vol_z alto → alta futura) e verifica que só ele é confirmado."""
    rng = np.random.default_rng(3)
    parts = []
    for k in range(4):
        df = make_ohlcv(n=6000, seed=10 + k)
        f = build_features(df)
        f["y"] = rng.normal(0, 1, len(f))
        f.loc[f["vol_z"] > f["vol_z"].quantile(0.8), "y"] += 0.6
        f["symbol"] = f"S{k}"
        parts.append(f)
    res = conditional_hypotheses(pd.concat(parts), 4, 1.0)
    conf = {(r["feature"], r["side"]) for r in res if r["oos_confirmed"]}
    assert ("vol_z", "high") in conf
    assert len(conf) <= 3  # ruído raramente sobrevive a BH + holdout


def test_nonoverlap_sampling():
    idx = pd.date_range("2024", periods=20, freq="1h", tz="UTC")
    df = pd.DataFrame({"y": range(20), "symbol": "A"}, index=idx)
    assert len(_nonoverlap(df, 4)) == 5


def test_signal_format_contains_required_fields():
    s = SignalOut("ETHUSDT", "15m", "LONG", "2026-12-15T10:00:00+00:00", 100.0, 98.0, 104.0, 2.0, 87.0,
                  ["structure_bos"], ["tendência 1h a favor"], "explicação", ["risco"],
                  {"oos_trades": 120, "oos_expectancy_r": 0.12, "oos_win_rate": 0.4, "oos_profit_factor": 1.3})
    txt = format_signal(s)
    for k in ("ATIVO: ETHUSDT", "DIREÇÃO: LONG", "STOP LOSS", "TAKE PROFIT", "RISCO/RETORNO", "SCORE: 87/100",
              "ESTRATÉGIAS ENVOLVIDAS", "CONFIRMAÇÕES", "JUSTIFICATIVA", "RISCOS", "HISTÓRICO", "não probabilidade"):
        assert k in txt


def test_rss_parser():
    xml = """<rss><channel><item><title>BTC ETF</title><link>http://x</link>
             <pubDate>Tue, 15 Dec 2026 10:00:00 GMT</pubDate></item></channel></rss>"""
    it = parse_rss(xml, "Fonte", "alta")[0]
    assert it["title"] == "BTC ETF" and it["published_at"].startswith("2026-12-15T10:00") and it["reliability"] == "alta"


def test_trader_stats():
    s = pd.Series([0.0, 0.1, -0.05, 0.2], index=pd.date_range("2026", periods=4))
    st = trader_stats(s)
    assert st["roi_total"] == 0.2 and st["max_drawdown"] == pytest.approx((1.1 - 0.95) / 1.1)


def test_telegram_unconfigured_does_not_send(monkeypatch):
    from quant_ai.notifications import telegram
    monkeypatch.setattr(telegram, "is_configured", lambda: False)
    assert telegram.send_message("x") is False


def test_no_order_execution_code_exists():
    """Garantia de segurança: nenhum endpoint de ordem/saque da Binance aparece no código."""
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent / "quant_ai"
    src = "\n".join(p.read_text() for p in root.rglob("*.py"))
    for forbidden in ("/fapi/v1/order", "/fapi/v1/batchOrders", "/sapi/v1/capital/withdraw", "X-MBX-APIKEY", "signature="):
        assert forbidden not in src


def test_sqlite_signals_tiers_and_dedup(tmp_path, monkeypatch):
    """Fluxo completo em SQLite: estratégia EM TESTE gera sinal, sinal repetido não é reenviado,
    kill switch desliga estratégia com resultado ao vivo ruim."""
    import json
    from datetime import datetime, timezone

    from quant_ai.db import session as S
    from quant_ai.db.models import BacktestRecord, LabRun, PaperPosition, Signal, Strategy
    from quant_ai.signals import engine as E
    url = f"sqlite:///{tmp_path}/t.db"
    S.get_engine.cache_clear()
    monkeypatch.setattr(S, "get_engine", lambda u=None, _f=S.get_engine: _f(url))
    S.init_db()
    now = datetime.now(timezone.utc)
    with S.session_scope() as s:
        s.add(LabRun(id="r1", config={}))
        st = Strategy(name="donchian_breakout", version="1.0", family="x", hypothesis="h", rules=[],
                      default_params={}, param_grid={})
        s.add(st); s.flush()
        s.add(BacktestRecord(lab_run_id="r1", strategy_id=st.id, symbol="*", timeframe="4h", data_start=now,
                             data_end=now, data_hash="p", in_sample={}, walk_forward={}, monte_carlo={}, regimes={},
                             out_of_sample={"trades": 600, "expectancy_r": 0.18, "expectancy_r_ci": [0.06, 0.3]},
                             bh_adjusted_p=0.03, approved=False, rejection_reasons=["dsr"], assumptions={}))
    monkeypatch.setattr(E, "signal_policy", lambda: {**json.loads(
        (__import__("quant_ai.config", fromlist=["ROOT"]).ROOT / "configuration" / "signal_policy.json").read_text()),
        "observation_enabled": True})
    strat = E.load_strategies()
    assert strat[("donchian_breakout", "4h")]["tier"] == "EM TESTE"
    sig = E.SignalOut("ETHUSDT", "4h", "LONG", now.isoformat(), 100, 95, 110, 2.0, 50, ["donchian_breakout"],
                      [], "r", [], {"strategy": "donchian_breakout"}, 48, "EM TESTE")
    assert len(E._persist([sig])) == 1
    assert len(E._persist([sig])) == 0  # duplicado → não reenviado
    assert "EM TESTE" in E.format_signal(sig) and "TAMANHO" in E.format_signal(sig)
    with S.session_scope() as s:
        sid = s.query(Signal.id).first()[0]
        for _ in range(16):
            s.add(PaperPosition(signal_id=sid, symbol="ETHUSDT", timeframe="4h", direction=1, qty=1, entry=100,
                                stop=95, target=110, opened_at=now, status="closed", net_r=-1.0))
    assert ("donchian_breakout", "4h") not in E.load_strategies()  # kill switch


def test_retired_strategies_excluded():
    from quant_ai.strategies.library import REGISTRY, active_strategies
    assert REGISTRY["ema_extension_momentum"].spec.retired
    assert "ema_extension_momentum" not in active_strategies()
    assert "donchian_breakout" in active_strategies()


async def test_top_up_recent_appends_only_closed_bars(tmp_path, monkeypatch):
    """Atualização ao vivo: pede só as barras faltantes e descarta a barra ainda em formação."""
    from quant_ai.data import backfill as BF
    from quant_ai.data.store import DataStore
    now = pd.Timestamp.now(tz="UTC").floor("1h")
    st = DataStore(tmp_path)
    hist = make_ohlcv(n=50, start=str(now - pd.Timedelta(hours=53)))
    hist["close_time"] = hist.index + pd.Timedelta(hours=1) - pd.Timedelta(milliseconds=1)
    st.write("klines", "TESTUSDT", "1h", hist)
    calls = []

    class FakeClient:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def ping(self): return True
        async def klines(self, sym, tf, limit, start_ms=None):
            calls.append(limit)
            idx = pd.date_range(now - pd.Timedelta(hours=3), now, freq="1h", tz="UTC")  # inclui a barra em formação
            df = make_ohlcv(n=len(idx), start=str(idx[0]))
            df["close_time"] = df.index + pd.Timedelta(hours=1) - pd.Timedelta(milliseconds=1)
            return df
    monkeypatch.setattr(BF, "BinanceRestClient", FakeClient)
    await BF.top_up_recent(["TESTUSDT"], ["1h"], st)
    out = st.read("klines", "TESTUSDT", "1h")
    assert calls[0] < 10                               # pediu só o necessário (peso mínimo)
    assert out.index.max() == now - pd.Timedelta(hours=1)  # barra em formação descartada
    assert out.index.is_unique
