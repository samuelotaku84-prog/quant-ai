"""Linha de comando do QUANT AI.

Exemplos:
  quant-ai initdb
  quant-ai universe
  quant-ai backfill --top 40 --timeframes 5m --days 365
  quant-ai scan --timeframes 15m 1h 4h
  quant-ai lab --top 20 --timeframes 1h 4h
  quant-ai signals
  quant-ai paper-step
  quant-ai serve
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys

from quant_ai.config import ROOT, get_settings


def _setup_logging(verbose: bool):
    s = get_settings()
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.StreamHandler(sys.stderr),
                                  logging.FileHandler(s.log_dir / "quant_ai.log")])
    logging.getLogger("httpx").setLevel(logging.WARNING)


def cmd_initdb(a):
    from quant_ai.db.session import init_db
    init_db()
    print("tabelas criadas/atualizadas")


def cmd_universe(a):
    from quant_ai.data.universe import resolve_universe
    from quant_ai.db.models import Asset
    from quant_ai.db.session import audit, session_scope
    assets, src = asyncio.run(resolve_universe(a.min_volume))
    (ROOT / "var").mkdir(exist_ok=True)
    (ROOT / "var" / "universe.json").write_text(json.dumps([x.dict() for x in assets]))
    with session_scope() as s:
        for x in assets:
            s.merge(Asset(symbol=x.symbol, base_asset=x.base_asset, status=x.status, eligible=x.eligible,
                          reason=x.reason, quote_volume_24h=x.quote_volume_24h, tick_size=x.tick_size, source=x.source))
        audit(s, "cli", "universe_refresh", "assets", source=src, total=len(assets),
              eligible=sum(x.eligible for x in assets))
    el = sorted([x for x in assets if x.eligible], key=lambda x: -(x.quote_volume_24h or 0))
    print(f"fonte={src} total={len(assets)} elegíveis={len(el)}")
    print(" ".join(x.symbol for x in el[:50]))


def eligible_symbols(top: int | None = None) -> list[str]:
    p = ROOT / "var" / "universe.json"
    if not p.exists():
        raise SystemExit("execute 'quant-ai universe' primeiro")
    u = [x for x in json.loads(p.read_text()) if x["eligible"]]
    u.sort(key=lambda x: -(x["quote_volume_24h"] or 0))
    syms = [x["symbol"] for x in u]
    return syms[:top] if top else syms


def cmd_backfill(a):
    from quant_ai.data.backfill import backfill
    syms = a.symbols or eligible_symbols(a.top)
    reps = asyncio.run(backfill(syms, a.timeframes, a.days, with_metrics=not a.no_metrics,
                                with_funding=not a.no_funding))
    errs = [r for r in reps if "error" in r]
    print(f"backfill concluído: {len(reps) - len(errs)} ok, {len(errs)} com erro")
    for e in errs:
        print("  erro", e)


def cmd_scan(a):
    from quant_ai.scanner.scanner import run_scan
    res = run_scan(a.symbols or eligible_symbols(a.top), a.timeframes, persist=not a.no_db)
    for row in res["ranking"][: a.show]:
        print(f"{row['symbol']:<14} score={row['attention_score']:5.1f}  {row['summary']}")
    print(f"ativos analisados: {res['n_symbols']}  tempo: {res['elapsed_s']:.1f}s")


def cmd_lab(a):
    from quant_ai.lab.runner import run_lab
    out = run_lab(a.symbols or eligible_symbols(a.top), a.timeframes, a.strategies or None, a.folds)
    print(json.dumps(out["summary"], indent=2, ensure_ascii=False, default=str))


def cmd_signals(a):
    from quant_ai.signals.engine import generate_signals
    sigs = generate_signals(a.symbols or eligible_symbols(a.top), a.timeframes, persist=not a.no_db,
                            notify=a.notify)
    from quant_ai.signals.engine import format_signal
    for s in sigs:
        print(format_signal(s))
        print("-" * 60)
    if not sigs:
        print("Nenhuma oportunidade qualificada → AGUARDAR")


def cmd_paper(a):
    from quant_ai.paper.broker import paper_step
    print(json.dumps(paper_step(), indent=2, ensure_ascii=False, default=str))


def cmd_alpha(a):
    from quant_ai.alpha.discovery import run_discovery
    out = run_discovery(a.symbols or eligible_symbols(a.top), a.timeframe)
    print(json.dumps(out["summary"], indent=2, ensure_ascii=False, default=str))


def cmd_news(a):
    from quant_ai.intel.market import fetch_news
    items = fetch_news()
    print(f"{len(items)} notícias coletadas")
    for it in items[:15]:
        print(f"{it['published_at']}  [{it['source']} · {it['reliability']}]  {it['title']}")


def cmd_live(a):
    """Loop em tempo real (requer acesso à API da Binance): atualiza dados, gera sinais, simula."""
    from quant_ai.paper.broker import live_loop
    asyncio.run(live_loop(a.symbols or eligible_symbols(a.top), a.timeframes or None, a.interval))


def cmd_report(a):
    """Relatório diário: estratégias, sinais das últimas 24h e paper trading. Envia ao Telegram com --send."""
    from datetime import datetime, timedelta, timezone
    from quant_ai.db import models as M
    from quant_ai.db.session import session_scope
    from quant_ai.paper.broker import paper_summary
    from quant_ai.signals.engine import load_approved
    since = datetime.now(timezone.utc) - timedelta(days=1)
    with session_scope() as s:
        sigs = s.query(M.Signal).filter(M.Signal.created_at >= since).all()
        lines = [f"Sinais 24h: {sum(x.direction == 'LONG' for x in sigs)} LONG, "
                 f"{sum(x.direction == 'SHORT' for x in sigs)} SHORT, {sum(x.direction == 'AGUARDAR' for x in sigs)} AGUARDAR"]
    appr = load_approved()
    lines.append("Estratégias aprovadas: " + (", ".join(f"{a}@{b}" for a, b in appr) or "nenhuma (sistema em AGUARDAR)"))
    for (n, tf), ev in appr.items():
        o = ev["out_of_sample"]
        lines.append(f"  {n}@{tf}: {o.get('trades')} trades OOS, {o.get('expectancy_r', 0):+.3f}R/trade")
    p = paper_summary()
    lines.append(f"Paper: saldo {p['balance']:.2f} ({p['return']:+.2%}), {len(p['open'])} abertas, "
                 f"{p['stats']['trades']} encerradas")
    text = "\n".join(lines)
    print(text)
    if a.send:
        from quant_ai.notifications.telegram import send_daily_report
        print("enviado" if send_daily_report(text) else "não enviado (Telegram não configurado ou indisponível)")


def _set_env(updates: dict) -> None:
    """Atualiza/insere variáveis no .env preservando as demais linhas."""
    p = ROOT / ".env"
    lines = p.read_text().splitlines() if p.exists() else []
    keys = set(updates)
    out = [ln for ln in lines if ln.split("=", 1)[0].strip() not in keys]
    out += [f"{k}={v}" for k, v in updates.items()]
    p.write_text("\n".join(out) + "\n")


def cmd_telegram(a):
    """Assistente: configura o bot do Telegram e descobre o chat_id sozinho."""
    import time

    import httpx
    print("1) No Telegram, abra @BotFather, envie /newbot e siga as instruções.")
    print("2) Ele vai te dar um TOKEN parecido com 123456789:ABCdef... — cole abaixo.\n")
    token = (a.token or input("Token do bot: ")).strip()
    base = f"https://api.telegram.org/bot{token}"
    try:
        me = httpx.get(f"{base}/getMe", timeout=15).json()
    except httpx.HTTPError as e:
        raise SystemExit(f"Não consegui falar com o Telegram ({type(e).__name__}). Verifique a internet.")
    if not me.get("ok"):
        raise SystemExit("Token inválido. Confira e tente de novo.")
    bot = me["result"]["username"]
    print(f"\n3) Agora abra https://t.me/{bot} no Telegram e envie qualquer mensagem (ex.: oi).")
    print("   Aguardando sua mensagem (até 3 minutos)...")
    chat_id = None
    for _ in range(36):
        upd = httpx.get(f"{base}/getUpdates", timeout=15).json().get("result", [])
        for u in reversed(upd):
            msg = u.get("message") or u.get("channel_post") or {}
            if msg.get("chat", {}).get("id"):
                chat_id = msg["chat"]["id"]
                break
        if chat_id:
            break
        time.sleep(5)
    if not chat_id:
        raise SystemExit("Não recebi mensagem. Rode 'quant-ai telegram' de novo e mande um 'oi' para o bot.")
    _set_env({"QUANT_TELEGRAM_BOT_TOKEN": token, "QUANT_TELEGRAM_CHAT_ID": str(chat_id)})
    httpx.post(f"{base}/sendMessage", json={"chat_id": chat_id, "text": "✅ QUANT AI conectado! Os sinais vão chegar aqui."},
               timeout=15)
    print("\nPronto! Você deve ter recebido uma mensagem de confirmação no Telegram.")


def cmd_start(a):
    """Tudo em um: prepara dados, avalia estratégias (1ª vez), inicia tempo real + dashboard."""
    import time
    import webbrowser

    import uvicorn

    from quant_ai.data.backfill import backfill
    from quant_ai.db.session import init_db
    from quant_ai.notifications.telegram import is_configured
    from quant_ai.paper.broker import live_loop
    from quant_ai.signals.engine import load_strategies
    init_db()
    uni = ROOT / "var" / "universe.json"
    if not uni.exists() or time.time() - uni.stat().st_mtime > 86400:
        print("» Atualizando a lista de criptomoedas elegíveis...")
        cmd_universe(argparse.Namespace(min_volume=None))
    syms = eligible_symbols(a.top)
    print(f"» Atualizando dados históricos de {len(syms)} ativos (a 1ª vez leva alguns minutos)...")
    asyncio.run(backfill(syms, ["1h"], 730, with_metrics=False, with_funding=True))
    from quant_ai.db import models as M
    from quant_ai.db.session import session_scope
    with session_scope() as s:
        has_lab = s.query(M.BacktestRecord).filter(M.BacktestRecord.symbol == "*").first() is not None
    if not has_lab:
        print("» Primeira avaliação das estratégias (Strategy Lab, ~5–15 min). Só acontece na 1ª vez...")
        from quant_ai.lab.runner import run_lab
        run_lab(syms, ["4h"])
    from quant_ai.data.rest import BinanceRestClient, BinanceRestError

    async def _ping():
        async with BinanceRestClient() as c:
            await c.ping()
    try:
        asyncio.run(_ping())
        print("» Conexão ao vivo com a Binance: OK")
    except BinanceRestError as e:
        print(f"\n✖ A Binance recusou a conexão ao vivo a partir desta rede ({str(e)[:80]}...).\n"
              "  O modo em tempo real precisa de uma rede onde a Binance é permitida. "
              "Verifique VPN/proxy e tente de novo.")
        raise SystemExit(1)
    strat = load_strategies()
    print("» Estratégias habilitadas para sinais:",
          ", ".join(f"{n}@{tf} [{v['tier']}]" for (n, tf), v in strat.items()) or "nenhuma (AGUARDAR)")
    if not is_configured():
        print("» Telegram NÃO configurado: rode 'quant-ai telegram' para receber os sinais no celular.")
    import socket
    port = a.port
    for cand in range(a.port, a.port + 20):  # porta ocupada → usa a próxima livre
        with socket.socket() as sk:
            if sk.connect_ex(("127.0.0.1", cand)) != 0:
                port = cand
                break
    a.port = port
    url = f"http://127.0.0.1:{a.port}"
    print(f"» Dashboard: {url}   |   Para parar: Ctrl+C")

    async def main():
        server = uvicorn.Server(uvicorn.Config("quant_ai.api.app:app", host="127.0.0.1", port=a.port, log_level="warning"))
        if not a.no_browser:
            asyncio.get_running_loop().call_later(3, lambda: webbrowser.open(url))
        await asyncio.gather(server.serve(), live_loop(syms, None, a.interval))
    asyncio.run(main())


def cmd_serve(a):
    import uvicorn
    uvicorn.run("quant_ai.api.app:app", host=a.host, port=a.port, reload=False)


def main(argv=None):
    p = argparse.ArgumentParser(prog="quant-ai", description="QUANT AI — laboratório quantitativo")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, tfs=("1h",)):
        sp.add_argument("--symbols", nargs="*")
        sp.add_argument("--top", type=int, default=30)
        sp.add_argument("--timeframes", nargs="*", default=list(tfs))

    sub.add_parser("initdb").set_defaults(fn=cmd_initdb)
    sp = sub.add_parser("universe")
    sp.add_argument("--min-volume", type=float, default=None)
    sp.set_defaults(fn=cmd_universe)
    sp = sub.add_parser("backfill")
    common(sp, ("5m",))
    sp.add_argument("--days", type=int, default=365)
    sp.add_argument("--no-metrics", action="store_true")
    sp.add_argument("--no-funding", action="store_true")
    sp.set_defaults(fn=cmd_backfill)
    sp = sub.add_parser("scan")
    common(sp, ("15m", "1h", "4h", "1d"))
    sp.add_argument("--show", type=int, default=20)
    sp.add_argument("--no-db", action="store_true")
    sp.set_defaults(fn=cmd_scan)
    sp = sub.add_parser("lab")
    common(sp, ("1h",))
    sp.add_argument("--strategies", nargs="*")
    sp.add_argument("--folds", type=int, default=5)
    sp.set_defaults(fn=cmd_lab)
    sp = sub.add_parser("signals")
    common(sp, ("15m", "1h", "4h"))
    sp.add_argument("--no-db", action="store_true")
    sp.add_argument("--notify", action="store_true")
    sp.set_defaults(fn=cmd_signals)
    sub.add_parser("paper-step").set_defaults(fn=cmd_paper)
    sp = sub.add_parser("alpha")
    sp.add_argument("--symbols", nargs="*")
    sp.add_argument("--top", type=int, default=30)
    sp.add_argument("--timeframe", default="1h")
    sp.set_defaults(fn=cmd_alpha)
    sub.add_parser("news").set_defaults(fn=cmd_news)
    sp = sub.add_parser("live")
    common(sp, ())  # sem --timeframes: usa os timeframes das estratégias habilitadas
    sp.add_argument("--interval", type=int, default=60)
    sp.set_defaults(fn=cmd_live)
    sp = sub.add_parser("report")
    sp.add_argument("--send", action="store_true")
    sp.set_defaults(fn=cmd_report)
    sp = sub.add_parser("telegram", help="configura o bot do Telegram")
    sp.add_argument("--token")
    sp.set_defaults(fn=cmd_telegram)
    sp = sub.add_parser("start", help="tudo em um: dados + tempo real + dashboard")
    sp.add_argument("--top", type=int, default=30)
    sp.add_argument("--port", type=int, default=8000)
    sp.add_argument("--interval", type=int, default=60)
    sp.add_argument("--no-browser", action="store_true")
    sp.set_defaults(fn=cmd_start)
    sp = sub.add_parser("serve")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8000)
    sp.set_defaults(fn=cmd_serve)
    a = p.parse_args(argv)
    _setup_logging(a.verbose)
    a.fn(a)


if __name__ == "__main__":
    main()
