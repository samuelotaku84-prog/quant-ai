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
    asyncio.run(live_loop(a.symbols or eligible_symbols(a.top), a.timeframes, a.interval))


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
    common(sp, ("15m", "1h", "4h"))
    sp.add_argument("--interval", type=int, default=60)
    sp.set_defaults(fn=cmd_live)
    sp = sub.add_parser("report")
    sp.add_argument("--send", action="store_true")
    sp.set_defaults(fn=cmd_report)
    sp = sub.add_parser("serve")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8000)
    sp.set_defaults(fn=cmd_serve)
    a = p.parse_args(argv)
    _setup_logging(a.verbose)
    a.fn(a)


if __name__ == "__main__":
    main()
