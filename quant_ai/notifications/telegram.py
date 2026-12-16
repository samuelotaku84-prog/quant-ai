"""Integração com Telegram (Bot API). Token e chat id vêm de variáveis de ambiente
(QUANT_TELEGRAM_BOT_TOKEN, QUANT_TELEGRAM_CHAT_ID). Sem configuração → nada é enviado e isso é logado."""
from __future__ import annotations

import logging

import httpx

from quant_ai.config import get_settings

log = logging.getLogger(__name__)
MAX_LEN = 4000


def is_configured() -> bool:
    s = get_settings()
    return bool(s.telegram_bot_token and s.telegram_bot_token.get_secret_value() and s.telegram_chat_id)


def send_message(text: str) -> bool:
    s = get_settings()
    if not is_configured():
        log.info("Telegram não configurado; mensagem não enviada")
        return False
    url = f"https://api.telegram.org/bot{s.telegram_bot_token.get_secret_value()}/sendMessage"
    ok = True
    for i in range(0, len(text), MAX_LEN):
        try:
            r = httpx.post(url, json={"chat_id": s.telegram_chat_id, "text": text[i:i + MAX_LEN],
                                      "disable_web_page_preview": True}, timeout=15)
            if r.status_code != 200:
                log.error("Telegram respondeu %s: %s", r.status_code, r.text[:200])
                ok = False
        except httpx.HTTPError as e:
            # nunca logar a URL (contém o token)
            log.error("falha ao enviar para o Telegram: %s", type(e).__name__)
            ok = False
    return ok


def send_signal(sig) -> bool:
    from quant_ai.signals.engine import format_signal
    return send_message("🔎 QUANT AI — oportunidade qualificada\n\n" + format_signal(sig))


def send_regime_change(symbol: str, tf: str, old: str, new: str) -> bool:
    return send_message(f"⚠️ Mudança de regime {symbol} {tf}: {old} → {new}")


def send_volatility_alert(symbol: str, tf: str, detail: str) -> bool:
    return send_message(f"⚡ Alerta de volatilidade {symbol} {tf}: {detail}")


def send_daily_report(text: str) -> bool:
    return send_message("📊 Relatório diário QUANT AI\n\n" + text)
