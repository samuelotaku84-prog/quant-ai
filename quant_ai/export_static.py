"""Exporta o dashboard como site estático (GitHub Pages ou qualquer hospedagem de arquivos).

Chama a própria API em processo (sem servidor), salva cada resposta em data/*.json e adapta o
frontend para ler esses arquivos. Ações (POST) ficam desativadas na versão estática.

Uso:  python -m quant_ai.export_static --out site
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from quant_ai.config import ROOT

FRONT = ROOT / "frontend"
STATIC_PATHS = ["/api/overview", "/api/scanner/latest", "/api/strategies", "/api/lab/runs", "/api/backtests?limit=500",
                "/api/alpha/experiments?limit=1000", "/api/intel", "/api/correlation?top=15", "/api/copytrading",
                "/api/signals?limit=300", "/api/performance", "/api/paper", "/api/settings", "/api/audit?limit=50"]

API_SHIM = '''// Versão estática: lê data/*.json gerados por quant_ai.export_static.
const SNAP_KEY = p => p.replace(/^\\/+|\\/+$/g, "").replace(/[^A-Za-z0-9]+/g, "_");
const api = async (p, o) => {
  if (o && o.method === "POST") throw new Error("Versão estática: ações como executar scan ou gerar sinais rodam automaticamente no GitHub Actions (ou localmente com quant-ai serve).");
  const r = await fetch("data/" + SNAP_KEY(p) + ".json"); if (!r.ok) throw new Error(`${p}: não incluído na versão estática`); return r.json(); };'''


def key(p: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", p.strip("/"))


def export(out: Path) -> int:
    from quant_ai.api.app import app
    out = Path(out)
    if out.exists():
        shutil.rmtree(out)
    (out / "data").mkdir(parents=True)
    n = 0
    with TestClient(app) as c:
        def get(p):
            nonlocal n
            r = c.get(p)
            if r.status_code != 200:
                return None
            (out / "data" / f"{key(p)}.json").write_bytes(r.content)
            n += 1
            return r.json()
        res = {p: get(p) for p in STATIC_PATHS}
        for run in res["/api/lab/runs"] or []:
            get(f"/api/performance?run_id={run['id']}")
        for row in (res["/api/scanner/latest"] or {}).get("rows", []):
            get(f"/api/candles/{row['symbol']}/1h?limit=240")
    for f in ("style.css", "charts.js"):
        shutil.copy(FRONT / f, out / f)
    js = (FRONT / "app.js").read_text()
    m = re.search(r"const api = async \(p, o\) => \{.*?\};\n", js)
    if not m:
        raise RuntimeError("não encontrei a função api em frontend/app.js")
    (out / "app.js").write_text(js[: m.start()] + API_SHIM + "\n" + js[m.end():])
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    html = (FRONT / "index.html").read_text()
    html = (html.replace('href="/static/style.css"', 'href="style.css"')
                .replace('src="/static/charts.js"', 'src="charts.js"').replace('src="/static/app.js"', 'src="app.js"')
                .replace('<section id="view">',
                         f'<div class="notice" style="margin:14px 26px 0">Versão estática gerada em {stamp} '
                         'pelo GitHub Actions. Atualiza automaticamente todo dia.</div>\n  <section id="view">'))
    (out / "index.html").write_text(html)
    (out / ".nojekyll").write_text("")
    json.dump({"generated_at": stamp, "files": n}, open(out / "data" / "_meta.json", "w"))
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="site")
    a = ap.parse_args()
    print(f"{export(Path(a.out))} respostas exportadas para {a.out}/")


if __name__ == "__main__":
    main()
