"""Biblioteca inicial de estratégias. Cada uma começa como HIPÓTESE e só vira candidata
após passar na validação do laboratório. Grades de parâmetros são pequenas de propósito
(menos testes → menos falsos positivos)."""
from __future__ import annotations

import numpy as np
import pandas as pd

from quant_ai.features.indicators import (adx, atr, bollinger, donchian, ema, rolling_percentile, rsi,
                                          taker_imbalance, volume_zscore)
from quant_ai.features.structure import liquidity_sweeps, market_structure
from quant_ai.strategies.base import Strategy, StrategySpec, atr_stop, htf_trend


def _tf(df: pd.DataFrame) -> str:
    m = int((df.index[1] - df.index[0]).total_seconds() // 60)
    return {5: "5m", 15: "15m", 60: "1h", 240: "4h", 1440: "1d"}.get(m, "1h")


HTF_OF = {"5m": "1h", "15m": "1h", "1h": "4h", "4h": "1d", "1d": "1w"}


class TrendPullback(Strategy):
    spec = StrategySpec(
        name="trend_pullback", family="Tendência / Momentum",
        hypothesis="Em tendência confirmada (EMA rápida > lenta, ADX alto, HTF alinhado), recuos até a EMA "
                   "rápida seguidos de retomada têm expectativa positiva.",
        rules=["LONG: EMA20>EMA50, ADX>adx_min, tendência HTF=+1, mínima toca EMA20 e fecha acima dela",
               "SHORT: espelho", "STOP: stop_atr×ATR", "ALVO: rr×risco", "SAÍDA POR TEMPO: max_bars"],
        default_params={"fast": 20, "slow": 50, "adx_min": 20, "stop_atr": 1.5, "rr": 2.0, "max_bars": 48},
        param_grid={"adx_min": [20, 25], "stop_atr": [1.5, 2.0], "rr": [1.5, 2.5]})

    def generate(self, df):
        p = self.params
        c = df["close"]
        ef, es = ema(c, p["fast"]), ema(c, p["slow"])
        ax = adx(df)["adx"]
        ht = htf_trend(df, _tf(df), HTF_OF[_tf(df)])
        long_ = (ef > es) & (ax > p["adx_min"]) & (ht == 1) & (df["low"] <= ef) & (c > ef) & (c > df["open"])
        short = (ef < es) & (ax > p["adx_min"]) & (ht == -1) & (df["high"] >= ef) & (c < ef) & (c < df["open"])
        ls, ss = atr_stop(df, p["stop_atr"])
        return self._frame(df, long_, short, ls, ss, p["rr"], "pullback em tendência de alta",
                           "pullback em tendência de baixa")


class DonchianBreakout(Strategy):
    spec = StrategySpec(
        name="donchian_breakout", family="Rompimento",
        hypothesis="Rompimentos do canal de n barras com volume anormal indicam continuação.",
        rules=["LONG: close > máxima das n barras anteriores e z-score de volume > vol_z",
               "SHORT: close < mínima das n barras anteriores e z-score de volume > vol_z",
               "STOP: stop_atr×ATR", "ALVO: rr×risco"],
        default_params={"n": 48, "vol_z": 1.5, "stop_atr": 2.0, "rr": 2.0, "max_bars": 72},
        param_grid={"n": [24, 72], "vol_z": [1.0, 2.0], "rr": [1.5, 3.0]})

    def generate(self, df):
        p = self.params
        ch = donchian(df, p["n"])
        vz = volume_zscore(df)
        long_ = (df["close"] > ch["upper"]) & (vz > p["vol_z"])
        short = (df["close"] < ch["lower"]) & (vz > p["vol_z"])
        ls, ss = atr_stop(df, p["stop_atr"])
        return self._frame(df, long_, short, ls, ss, p["rr"], "rompimento de canal com volume",
                           "rompimento de canal para baixo com volume")


class LiquiditySweepReversal(Strategy):
    spec = StrategySpec(
        name="liquidity_sweep", family="Smart Money Concepts / Liquidez",
        hypothesis="Varredura de liquidez (pavio além do extremo de swing e fechamento de volta) com "
                   "agressão contrária no fechamento antecede reversão de curto prazo.",
        rules=["LONG: low < suporte de swing e close > suporte, desequilíbrio taker > imb_min",
               "SHORT: high > resistência de swing e close < resistência, desequilíbrio taker < −imb_min",
               "STOP: além do pavio + stop_buf×ATR", "ALVO: rr×risco"],
        default_params={"lookback": 30, "imb_min": 0.0, "stop_buf": 0.25, "rr": 2.0, "max_bars": 48},
        param_grid={"lookback": [20, 50], "imb_min": [0.0, 0.1], "rr": [1.5, 2.5]})

    def generate(self, df):
        p = self.params
        sw = liquidity_sweeps(df, p["lookback"])
        imb = taker_imbalance(df)
        a = atr(df)
        long_ = sw["sweep_low"] & (imb > p["imb_min"])
        short = sw["sweep_high"] & (imb < -p["imb_min"])
        ls = df["low"] - p["stop_buf"] * a
        ss = df["high"] + p["stop_buf"] * a
        return self._frame(df, long_, short, ls, ss, p["rr"], "sweep de liquidez abaixo do suporte",
                           "sweep de liquidez acima da resistência")


class BollingerMeanReversion(Strategy):
    spec = StrategySpec(
        name="bb_mean_reversion", family="Reversão à média",
        hypothesis="Em mercado sem tendência (ADX baixo), fechamentos fora da banda de Bollinger com RSI "
                   "extremo tendem a retornar à média.",
        rules=["LONG: ADX<adx_max, close<banda inferior, RSI<rsi_lo", "SHORT: ADX<adx_max, close>banda superior, RSI>100−rsi_lo",
               "STOP: stop_atr×ATR", "ALVO: média móvel (banda central)"],
        default_params={"n": 20, "k": 2.0, "adx_max": 20, "rsi_lo": 30, "stop_atr": 1.5, "max_bars": 24, "rr": 0},
        param_grid={"k": [2.0, 2.5], "adx_max": [20, 25], "stop_atr": [1.0, 2.0]})

    def generate(self, df):
        p = self.params
        bb = bollinger(df["close"], p["n"], p["k"])
        r = rsi(df["close"])
        ax = adx(df)["adx"]
        long_ = (ax < p["adx_max"]) & (df["close"] < bb["lower"]) & (r < p["rsi_lo"])
        short = (ax < p["adx_max"]) & (df["close"] > bb["upper"]) & (r > 100 - p["rsi_lo"])
        ls, ss = atr_stop(df, p["stop_atr"])
        return self._frame(df, long_, short, ls, ss, 0, "excesso abaixo da banda inferior",
                           "excesso acima da banda superior", long_target=bb["mid"], short_target=bb["mid"])


class StructureBreak(Strategy):
    spec = StrategySpec(
        name="structure_bos", family="Market Structure",
        hypothesis="Break of Structure a favor da estrutura vigente (HH/HL) e do HTF tende a continuar.",
        rules=["LONG: BOS de alta com estrutura=+1 e HTF=+1", "SHORT: BOS de baixa com estrutura=−1 e HTF=−1",
               "STOP: abaixo/acima da última swing oposta (mín. 1 ATR)", "ALVO: rr×risco"],
        default_params={"k": 3, "rr": 2.0, "max_bars": 72},
        param_grid={"k": [2, 4], "rr": [1.5, 2.5]})

    def generate(self, df):
        p = self.params
        ms = market_structure(df, p["k"])
        ht = htf_trend(df, _tf(df), HTF_OF[_tf(df)])
        a = atr(df)
        long_ = ms["bos_up"] & (ms["trend"] == 1) & (ht == 1)
        short = ms["bos_dn"] & (ms["trend"] == -1) & (ht == -1)
        ls = np.minimum(ms["swing_low"], df["close"] - a)
        ss = np.maximum(ms["swing_high"], df["close"] + a)
        return self._frame(df, long_, short, ls, ss, p["rr"], "BOS de alta alinhado", "BOS de baixa alinhado")


class VolatilitySqueeze(Strategy):
    spec = StrategySpec(
        name="vol_squeeze", family="Volatilidade",
        hypothesis="Após compressão de volatilidade (largura de Bollinger no percentil baixo), o "
                   "rompimento da banda inicia expansão direcional.",
        rules=["Compressão: percentil da largura BB (janela 200) < sq_pct nas últimas 5 barras",
               "LONG: close > banda superior; SHORT: close < banda inferior", "STOP: banda central ± 0.5 ATR",
               "ALVO: rr×risco"],
        default_params={"sq_pct": 0.15, "rr": 2.0, "max_bars": 48},
        param_grid={"sq_pct": [0.10, 0.20], "rr": [1.5, 2.5]})

    def generate(self, df):
        p = self.params
        bb = bollinger(df["close"], 20, 2.0)
        pct = rolling_percentile(bb["width"], 200)
        squeezed = (pct < p["sq_pct"]).rolling(5).max().shift(1).fillna(0).astype(bool)
        a = atr(df)
        long_ = squeezed & (df["close"] > bb["upper"])
        short = squeezed & (df["close"] < bb["lower"])
        ls = bb["mid"] - 0.5 * a
        ss = bb["mid"] + 0.5 * a
        return self._frame(df, long_, short, ls, ss, p["rr"], "rompimento após compressão",
                           "rompimento para baixo após compressão")


class EmaExtensionMomentum(Strategy):
    """Origem: Alpha Discovery, lote 0b137cbe1111 (1h, 30 ativos mais líquidos): ema_dist no quintil superior
    (limiar de treino 1.983 ATR) → retorno em 24 barras maior que no restante (holdout p=0.027).
    Parâmetros PRÉ-REGISTRADOS (grade de 1 combinação): nenhum ajuste após ver resultados."""
    spec = StrategySpec(
        name="ema_extension_momentum", family="Momentum (proposta pelo Alpha Discovery)", version="0.1",
        hypothesis="Preço esticado mais de 2 ATR acima da EMA100 indica momentum que persiste por ~24 barras.",
        rules=["LONG: (close − EMA100)/ATR cruza acima de 2.0",
               "SHORT: não aplicável (o lado inferior não foi confirmado fora da amostra)",
               "STOP: 3×ATR (proteção); ALVO: 4×risco (raramente atingido)", "SAÍDA PRINCIPAL: tempo, 24 barras"],
        default_params={"thr": 2.0, "stop_atr": 3.0, "rr": 4.0, "max_bars": 24},
        param_grid={},
        retired="Reprovada em 30 ativos de holdout independentes (Lab run 20261216181013-ab210b): "
                "−0,110R/trade em 2 193 trades, IC 95% [−0,156; −0,062]. Resultados positivos nos ativos "
                "usados na descoberta são contaminados (mesmos dados que geraram a hipótese).")

    def generate(self, df):
        p = self.params
        a = atr(df)
        dist = (df["close"] - ema(df["close"], 100)) / a
        long_ = (dist > p["thr"]) & (dist.shift(1) <= p["thr"])
        short = pd.Series(False, index=df.index)
        ls, ss = atr_stop(df, p["stop_atr"])
        return self._frame(df, long_, short, ls, ss, p["rr"], "extensão acima da EMA100 (momentum)", "")


def active_strategies() -> list[str]:
    return [n for n, c in REGISTRY.items() if not c.spec.retired]


REGISTRY: dict[str, type[Strategy]] = {cls.spec.name: cls for cls in
                                       (TrendPullback, DonchianBreakout, LiquiditySweepReversal,
                                        BollingerMeanReversion, StructureBreak, VolatilitySqueeze,
                                        EmaExtensionMomentum)}
