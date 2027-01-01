// QUANT AI — SPA sem build. Cada página lê a API e renderiza; nenhum dado é inventado no cliente.
const $ = s => document.querySelector(s);
// Versão estática: lê data/*.json gerados por quant_ai.export_static.
const SNAP_KEY = p => p.replace(/^\/+|\/+$/g, "").replace(/[^A-Za-z0-9]+/g, "_");
const api = async (p, o) => {
  if (o && o.method === "POST") throw new Error("Versão estática: ações como executar scan ou gerar sinais rodam automaticamente no GitHub Actions (ou localmente com quant-ai serve).");
  const r = await fetch("data/" + SNAP_KEY(p) + ".json"); if (!r.ok) throw new Error(`${p}: não incluído na versão estática`); return r.json(); };
const pct = (v, d = 1) => v == null ? "—" : (v * 100).toFixed(d) + "%";
const num = (v, d = 3) => v == null ? "—" : (+v).toFixed(d);
const cls = v => v == null ? "" : v > 0 ? "up" : v < 0 ? "down" : "";
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const card = (t, body, extra = "") => `<div class="card ${extra}"><h3>${t}</h3>${body}</div>`;
const kpi = (t, v, s = "") => `<div class="card kpi"><h3>${t}</h3><div class="v">${v}</div><div class="s">${s}</div></div>`;
const table = (cols, rows) => `<div class="scroll"><table><thead><tr>${cols.map(c => `<th class="${c.num ? "num" : ""}">${c.t}</th>`).join("")}</tr></thead><tbody>${rows.map(r => `<tr>${cols.map(c => `<td class="${c.num ? "num" : ""} ${c.cls ? c.cls(r) : ""}">${c.f(r)}</td>`).join("")}</tr>`).join("") || `<tr><td colspan="${cols.length}" class="muted">Sem dados.</td></tr>`}</tbody></table></div>`;
const TFM = { "5m": 5, "15m": 15, "1h": 60, "4h": 240, "1d": 1440, "1w": 10080 };
const tfSort = a => [...a].sort((x, y) => (TFM[x] || 0) - (TFM[y] || 0));
const tag = (txt, k = "") => `<span class="tag ${k}">${esc(txt)}</span>`;

const PAGES = {
  async dashboard(v) {
    const o = await api("/api/overview");
    const btc = o.btc?.timeframes || {};
    v.innerHTML = `
      ${o.universe_source === "archive" ? `<div class="notice">Universo obtido do arquivo oficial da Binance (data.binance.vision) — a API ao vivo não está acessível a partir deste servidor. Rode em uma rede onde a Binance é permitida para o modo em tempo real.</div>` : ""}
      <div class="grid g4">
        ${kpi("Ativos monitorados", o.assets_eligible ?? "—", `${o.assets_listed} contratos listados`)}
        ${kpi("Oportunidades hoje", o.signals_today ?? 0, "sinais qualificados LONG/SHORT")}
        ${kpi("Sinais ativos", o.active_signals.length)}
        ${kpi("Estratégias aprovadas", o.lab.approved.length, `${o.lab.candidates} candidatas · ${o.lab.tests} testes`)}
        ${kpi("Paper trading", pct(o.paper.return, 2), `saldo ${num(o.paper.balance, 2)} · ${o.paper.trades} trades`)}
      </div>
      <div class="grid g2" style="margin-top:14px">
        ${card("BTC — regime por timeframe", table(
          [{ t: "TF", f: r => r[0] }, { t: "Regime", f: r => esc(r[1].regime) }, { t: "Volatilidade", f: r => esc(r[1].volatility) },
           { t: "Dinâmica", f: r => esc(r[1].vol_dynamics) }, { t: "Fechamento", num: 1, f: r => num(r[1].close, 1) }, { t: "Barra", f: r => (r[1].bar_time || "").slice(0, 16) }],
          tfSort(Object.keys(btc)).map(k => [k, btc[k]])))}
        ${card("Maior atenção no último scan", table(
          [{ t: "Ativo", f: r => `<a href="#scanner/${r.symbol}">${r.symbol}</a>` }, { t: "Atenção", num: 1, f: r => num(r.score, 0) }, { t: "Motivos", f: r => esc(r.summary) }],
          o.top_attention) + `<div class="muted" style="margin-top:6px">Scan: ${o.scan_time ?? "nunca executado"}. Atenção ≠ sinal de entrada.</div>`)}
        ${card("Amplitude de regimes (último scan)", Charts.hbars(Object.entries(o.regime_breadth).map(([k, n]) => ({ k, v: n, label: String(n) }))).outerHTML)}
        ${card("Estratégias aprovadas", o.lab.approved.length ? o.lab.approved.map(a => tag(a, "ok")).join(" ") :
          `<p class="muted">Nenhuma estratégia passou nos critérios de validação na última execução do laboratório. O Signal Engine permanece em <b>AGUARDAR</b> até haver evidência suficiente.</p>`)}
      </div>`;
  },

  async scanner(v, arg) {
    const d = await api("/api/scanner/latest");
    const tfs = d.rows[0] ? tfSort(Object.keys(d.rows[0].timeframes)) : [];
    const sel = arg || (d.rows[0]?.symbol);
    v.innerHTML = `<div class="row"><button class="primary" id="runscan">Executar scan agora</button><span class="muted">Último: ${d.created_at ?? "—"} · ${d.rows.length} ativos</span></div>
      <div id="chartbox"></div>
      ${card("Ranking (score de atenção: anomalias + eventos + alinhamento; não é sinal)", table([
        { t: "Ativo", f: r => `<a href="#scanner/${r.symbol}">${r.symbol}</a>` },
        { t: "Atenção", num: 1, f: r => `<div class="bar"><i style="width:${r.attention_score}%"></i></div>` },
        { t: "Preço", num: 1, f: r => r.timeframes[tfs[0]]?.close ?? "—" },
        { t: "Var. 24h", num: 1, cls: r => cls(r.timeframes[tfs[0]]?.change_1d), f: r => pct(r.timeframes[tfs[0]]?.change_1d, 2) },
        ...tfs.map(tf => ({ t: `Regime ${tf}`, f: r => { const g = r.timeframes[tf]?.regime; return g ? tag(g.replace("TREND_", ""), g === "TREND_UP" ? "ok" : g === "TREND_DOWN" ? "no" : "") : "—"; } })),
        { t: "Vol z (1h)", num: 1, f: r => num(r.timeframes["1h"]?.volume_z, 1) },
        { t: "ATR% (1h)", num: 1, f: r => pct(r.timeframes["1h"]?.atr_pct, 2) },
        { t: "OI 24h", num: 1, cls: r => cls(r.derivatives?.oi_change_24h), f: r => pct(r.derivatives?.oi_change_24h, 1) },
        { t: "Funding", num: 1, f: r => r.derivatives?.funding_rate == null ? "—" : (r.derivatives.funding_rate * 100).toFixed(4) + "%" },
        { t: "β BTC", num: 1, f: r => num(r.btc?.btc_beta_30d, 2) },
        { t: "Motivos", f: r => esc(r.summary) }], d.rows))}`;
    $("#runscan").onclick = async () => { $("#runscan").textContent = "Executando…"; await api("/api/scanner/run", { method: "POST" }); route(); };
    if (sel) {
      const row = d.rows.find(r => r.symbol === sel);
      const tf = "1h";
      try {
        const c = await api(`/api/candles/${sel}/${tf}?limit=240`);
        const t = row?.timeframes?.[tf] || {};
        $("#chartbox").innerHTML = card(`${sel} · ${tf}`, Charts.candles(c).outerHTML +
          `<div class="row" style="margin-top:8px">${tag("estrutura " + (t.structure_trend ?? "—"))}${tag("RSI " + num(t.rsi, 0))}${tag("ADX " + num(t.adx, 0))}
           ${tag("suporte " + (t.nearest_support ?? "—"))}${tag("resistência " + (t.nearest_resistance ?? "—"))}
           ${t.sweep_low ? tag("sweep de fundo", "ok") : ""}${t.sweep_high ? tag("sweep de topo", "no") : ""}
           ${t.bos_up ? tag("BOS alta", "ok") : ""}${t.bos_dn ? tag("BOS baixa", "no") : ""}
           ${t.breakout_up ? tag("rompimento alta", "ok") : ""}${t.breakout_dn ? tag("rompimento baixa", "no") : ""}</div>`);
      } catch (e) { $("#chartbox").innerHTML = ""; }
    }
  },

  async lab(v) {
    const [st, runs] = await Promise.all([api("/api/strategies"), api("/api/lab/runs")]);
    v.innerHTML = `<div class="notice">Uma estratégia só é aprovada se passar em TODOS os critérios (trades e expectativa fora da amostra, profit factor, dobras walk-forward positivas, Monte Carlo, Deflated Sharpe e p-valor corrigido por Benjamini–Hochberg). Reprovadas ficam registradas.</div>
    ${st.map(s => card(`${s.name} · ${s.family} · v${s.version}`, `
      <p>${esc(s.hypothesis)}</p>${s.retired ? `<div class="notice">APOSENTADA: ${esc(s.retired)}</div>` : ""}
      <details><summary>Regras matemáticas e grade (${s.n_grid} combinações)</summary><ul>${s.rules.map(r => `<li>${esc(r)}</li>`).join("")}</ul>
      <pre class="muted">${esc(JSON.stringify(s.param_grid))}</pre></details>
      ${table([{ t: "TF", f: r => r[0] }, { t: "Status", f: r => r[1].approved ? tag("APROVADA", "ok") : tag("REPROVADA", "no") },
        { t: "Trades OOS", num: 1, f: r => r[1].out_of_sample?.trades ?? "—" },
        { t: "Expectativa", num: 1, cls: r => cls(r[1].out_of_sample?.expectancy_r), f: r => num(r[1].out_of_sample?.expectancy_r) + "R" },
        { t: "IC 95%", num: 1, f: r => (r[1].out_of_sample?.expectancy_r_ci || []).map(x => num(x, 3)).join(" … ") },
        { t: "PF", num: 1, f: r => num(r[1].out_of_sample?.profit_factor, 2) },
        { t: "Win rate", num: 1, f: r => pct(r[1].out_of_sample?.win_rate) },
        { t: "DSR", num: 1, f: r => num(r[1].deflated_sharpe, 3) }, { t: "p (BH)", num: 1, f: r => num(r[1].bh_adjusted_p, 4) },
        { t: "Motivos da reprovação", f: r => esc((r[1].rejection_reasons || []).join("; ")) }], Object.entries(s.results))}`)).join("")}
    ${card("Execuções do laboratório", table([{ t: "Run", f: r => r.id }, { t: "Data", f: r => r.created_at }, { t: "Testes", num: 1, f: r => r.n_tests }, { t: "Aprovadas", num: 1, f: r => r.n_approved },
      { t: "Config", f: r => esc((r.config.timeframes || []).join(",") + " · " + (r.config.symbols || []).length + " ativos") }], runs))}
    <div id="bt"></div>`;
    const bts = await api("/api/backtests?limit=500");
    $("#bt").innerHTML = card("Backtests por ativo (walk-forward fora da amostra)", table([
      { t: "Estratégia", f: r => r.strategy }, { t: "Ativo", f: r => r.symbol }, { t: "TF", f: r => r.timeframe },
      { t: "IS trades", num: 1, f: r => r.is?.trades ?? 0 }, { t: "IS exp", num: 1, cls: r => cls(r.is?.expectancy_r), f: r => num(r.is?.expectancy_r) },
      { t: "WF-OOS trades", num: 1, f: r => r.wf_oos?.trades ?? 0 }, { t: "WF-OOS exp", num: 1, cls: r => cls(r.wf_oos?.expectancy_r), f: r => num(r.wf_oos?.expectancy_r) },
      { t: "PF", num: 1, f: r => num(r.wf_oos?.profit_factor, 2) }, { t: "DD (R)", num: 1, f: r => num(r.wf_oos?.max_drawdown_r, 1) },
      { t: "Dobras +", num: 1, f: r => pct(r.positive_fold_frac, 0) }, { t: "MC P(≤0)", num: 1, f: r => pct(r.monte_carlo?.prob_total_r_le_0, 0) },
      { t: "Período", f: r => r.data_start.slice(0, 10) + " → " + r.data_end.slice(0, 10) }], bts));
  },

  async alpha(v) {
    const ex = await api("/api/alpha/experiments?limit=1000");
    const conf = ex.filter(e => e.oos_confirmed);
    v.innerHTML = `<div class="grid g4">${kpi("Hipóteses testadas", ex.length)}${kpi("Significativas (BH)", ex.filter(e => e.significant).length)}${kpi("Confirmadas fora da amostra", conf.length, "propostas — exigem validação no Lab")}</div>
    <div style="margin-top:14px">${card("Hipóteses confirmadas fora da amostra", table([
      { t: "Tipo", f: r => r.kind }, { t: "Hipótese", f: r => `<span style="white-space:normal">${esc(r.hypothesis)}</span>` },
      { t: "Treino média (ATR)", num: 1, f: r => num(r.result.train_mean_atr, 4) }, { t: "Teste média (ATR)", num: 1, cls: r => cls(r.result.test_mean_atr), f: r => num(r.result.test_mean_atr, 4) },
      { t: "AUC", num: 1, f: r => num(r.result.auc_mean, 3) }, { t: "p teste", num: 1, f: r => num(r.result.test_p, 4) }, { t: "n teste", num: 1, f: r => r.result.test_n }], conf))}</div>
    <div style="margin-top:14px">${card("Todos os experimentos (inclusive falhas)", table([
      { t: "Lote", f: r => r.batch_id }, { t: "Tipo", f: r => r.kind }, { t: "Hipótese", f: r => `<span style="white-space:normal">${esc(r.hypothesis.slice(0, 160))}${r.result.invalidated ? ` <span class="warn">[INVALIDADO: ${esc(r.result.invalidated)}]</span>` : ""}</span>` },
      { t: "p treino", num: 1, f: r => num(r.p_value, 4) }, { t: "p BH", num: 1, f: r => num(r.bh_adjusted_p, 4) },
      { t: "Sig.", f: r => r.significant ? tag("sim", "ok") : tag("não") }, { t: "OOS", f: r => r.oos_confirmed ? tag("confirmada", "ok") : tag("não", "no") }], ex))}</div>`;
  },

  async intel(v) {
    const [d, cor] = await Promise.all([api("/api/intel"), api("/api/correlation?top=15")]);
    v.innerHTML = `<div class="notice">${esc(d.disclaimer)}</div><div class="grid g2">
      ${card("BTC multi-timeframe", table([{ t: "TF", f: r => r[0] }, { t: "Direção", f: r => r[1].direction }, { t: "Volatilidade", f: r => r[1].volatility }, { t: "Dinâmica", f: r => r[1].vol_dynamics }, { t: "Eficiência", num: 1, f: r => num(r[1].efficiency, 2) }], Object.entries(d.btc)))}
      ${card("Correlação BTC ↔ altcoins", `<div class="grid g4">${kpi("Média 30d", num(d.btc_alt_correlation.avg_corr_30d, 2))}${kpi("Média 90d", num(d.btc_alt_correlation.avg_corr_90d, 2), d.btc_alt_correlation.n_alts + " altcoins")}</div>`)}
      ${card("Amplitude de regimes 4h", Charts.hbars(Object.entries(d.regime_breadth_4h).map(([k, n]) => ({ k, v: n, label: String(n) }))).outerHTML + Charts.hbars(Object.entries(d.volatility_breadth_4h).map(([k, n]) => ({ k, v: n, label: String(n) }))).outerHTML)}
      ${card("Movimentos anormais (24h, z > 2)", table([{ t: "Ativo", f: r => r.symbol }, { t: "Retorno 24h", num: 1, cls: r => cls(r.ret_24h), f: r => pct(r.ret_24h, 2) }, { t: "z", num: 1, f: r => num(r.z, 1) }], d.abnormal_moves))}
      ${card("Matriz de correlação (1h, 30d)", Charts.heatmap(cor.symbols, cor.matrix).outerHTML)}
      ${card("Funding agregado", `<div class="grid g4">${kpi("Média", d.funding.mean == null ? "—" : (d.funding.mean * 100).toFixed(4) + "%")}${kpi("% positivos", pct(d.funding.share_positive, 0))}</div>`)}
      ${card("Notícias (fonte · horário · confiabilidade)", d.news.length ? table([{ t: "Publicado", f: r => r.published_at?.slice(0, 16) ?? "—" }, { t: "Fonte", f: r => esc(r.source) }, { t: "Confiab.", f: r => esc(r.reliability) }, { t: "Título", f: r => `<a href="${esc(r.link)}" target="_blank" rel="noopener">${esc(r.title)}</a>` }], d.news) : `<p class="muted">Nenhuma notícia em cache. Configure feeds em configuration/news_feeds.json e execute <code>quant-ai news</code>.</p>`)}
    </div>`;
  },

  async copy(v) {
    const d = await api("/api/copytrading");
    v.innerHTML = `<div class="notice">${d.notes.map(esc).join("<br>")}</div>
    ${card("Posicionamento dos top traders da Binance (dado público oficial)", table([
      { t: "Ativo", f: r => r.symbol }, { t: "L/S posição", num: 1, f: r => num(r.top_position_ls_ratio, 2) }, { t: "L/S contas", num: 1, f: r => num(r.top_account_ls_ratio, 2) },
      { t: "Δ 24h", num: 1, cls: r => cls(r.position_ratio_change_24h), f: r => pct(r.position_ratio_change_24h, 1) }, { t: "z Δ", num: 1, f: r => num(r.position_ratio_change_z, 1) },
      { t: "Percentil 180d", num: 1, f: r => pct(r.position_ratio_pctile_180d, 0) }, { t: "Em", f: r => r.as_of?.slice(0, 16) }], d.top_trader_positioning))}
    <div style="margin-top:14px">${card("Traders acompanhados (importados de fontes públicas)", d.traders.length ? table([
      { t: "Nome", f: r => esc(r.name) }, { t: "Fonte", f: r => `<a href="${esc(r.source_url)}" target="_blank" rel="noopener">link</a>` }, { t: "Coletado", f: r => esc(r.retrieved_at) },
      { t: "Confiab.", f: r => esc(r.reliability) }, { t: "ROI", num: 1, f: r => pct(r.stats.roi_total) }, { t: "Max DD", num: 1, f: r => pct(r.stats.max_drawdown) },
      { t: "Consistência", num: 1, f: r => pct(r.stats.consistency, 0) }, { t: "Trades/sem", num: 1, f: r => r.trades_per_week ?? "—" }], d.traders) :
      `<p class="muted">Nenhum trader importado. Adicione arquivos JSON em <code>var/traders/</code> (formato em quant_ai/intel/copytrading.py).</p>`)}</div>`;
  },

  async signals(v) {
    const s = await api("/api/signals?limit=300");
    const by = k => s.filter(x => x.direction === k);
    const fmt = g => `ATIVO: ${g.symbol}   DIREÇÃO: ${g.direction}   TF: ${g.timeframe}   SCORE: ${num(g.score, 0)}/100\n` +
      (g.direction === "AGUARDAR" ? g.rationale : `ENTRADA ${g.entry}  STOP ${g.stop}  ALVO ${g.target}  R/R 1:${g.risk_reward}\nESTRATÉGIAS: ${g.strategies.join(", ")}\nCONFIRMAÇÕES: ${g.confirmations.join(" · ") || "—"}\nJUSTIFICATIVA: ${g.rationale}\nRISCOS: ${g.risks.join(" · ")}\nHISTÓRICO OOS: ${g.history.oos_trades} trades, ${num(g.history.oos_expectancy_r)}R, DSR ${num(g.history.deflated_sharpe)}`) + `\nBarra: ${g.bar_time} · status: ${g.status}`;
    v.innerHTML = `<div class="row"><button class="primary" id="gen">Gerar sinais agora</button><span class="muted" id="genout"></span></div>
    <div class="grid g4">${kpi("LONG", by("LONG").length)}${kpi("SHORT", by("SHORT").length)}${kpi("AGUARDAR", by("AGUARDAR").length)}</div>
    <div style="margin-top:14px">${s.length ? s.map(g => `<div class="sig ${g.direction === "LONG" ? "up" : g.direction === "SHORT" ? "down" : ""}">${esc(fmt(g))}</div>`).join("") :
      `<div class="notice">Nenhum sinal registrado. Sem estratégias aprovadas ou sem setups válidos, o sistema permanece em AGUARDAR — sinais nunca são fabricados para cumprir meta.</div>`}</div>`;
    $("#gen").onclick = async () => { $("#genout").textContent = "processando…"; const r = await api("/api/signals/run", { method: "POST" }); $("#genout").textContent = `${r.status} · estratégias aprovadas: ${r.approved_strategies.join(", ") || "nenhuma"} · ${r.signals.length} sinais`; };
  },

  async performance(v, arg) {
    const [p, runs] = await Promise.all([api("/api/performance" + (arg ? "?run_id=" + arg : "")), api("/api/lab/runs")]);
    v.innerHTML = `<div class="row">Execução do Lab: <select id="runsel">${runs.map(r => `<option value="${r.id}" ${r.id === p.run_id ? "selected" : ""}>${r.id} · ${r.n_tests} testes · ${(r.config.strategies || []).length} estratégias</option>`).join("")}</select></div><div class="notice">Desempenho FORA DA AMOSTRA (walk-forward) da execução ${esc(p.run_id)}, após taxas, slippage e funding. Unidade: R (múltiplos do risco inicial).</div>
    ${card("Por estratégia × timeframe (todos os ativos)", table([
      { t: "Estratégia", f: r => r.strategy }, { t: "TF", f: r => r.timeframe }, { t: "Status", f: r => r.approved ? tag("aprovada", "ok") : tag("reprovada", "no") },
      { t: "Trades", num: 1, f: r => r.trades }, { t: "Win rate", num: 1, f: r => pct(r.win_rate) }, { t: "PF", num: 1, f: r => num(r.profit_factor, 2) },
      { t: "Expectativa", num: 1, cls: r => cls(r.expectancy_r), f: r => num(r.expectancy_r) + "R" }, { t: "IC 95%", num: 1, f: r => (r.expectancy_r_ci || []).map(x => num(x)).join(" … ") },
      { t: "Ganho méd.", num: 1, f: r => num(r.avg_win_r, 2) }, { t: "Perda méd.", num: 1, f: r => num(r.avg_loss_r, 2) }, { t: "Total R", num: 1, cls: r => cls(r.total_r), f: r => num(r.total_r, 1) },
      { t: "DD máx (R)", num: 1, f: r => num(r.max_drawdown_r, 1) }, { t: "Sharpe", num: 1, f: r => num(r.sharpe, 2) }, { t: "Sortino", num: 1, f: r => num(r.sortino, 2) },
      { t: "Custos (R/trade)", num: 1, f: r => num((r.fees_r || 0) + (r.slippage_r || 0) + (r.funding_r || 0), 3) }, { t: "DSR", num: 1, f: r => num(r.dsr) }], p.by_strategy))}
    <div class="grid g2" style="margin-top:14px">
      ${card("Expectativa por ativo (R/trade, OOS)", Charts.hbars(p.by_symbol.slice(0, 30).map(r => ({ k: r.key, v: r.expectancy_r, label: `${num(r.expectancy_r)} (${r.trades})` }))).outerHTML)}
      ${card("Expectativa por timeframe (R/trade, OOS)", Charts.hbars(p.by_timeframe.map(r => ({ k: r.key, v: r.expectancy_r, label: `${num(r.expectancy_r)} (${r.trades})` }))).outerHTML)}
    </div>`;
    $("#runsel").onchange = e => location.hash = "performance/" + e.target.value;
  },

  async paper(v) {
    const p = await api("/api/paper");
    const eq = []; let acc = 0; [...p.closed].reverse().forEach(x => { acc += x.net_r || 0; eq.push(acc); });
    v.innerHTML = `<div class="row"><button class="primary" id="step">Avançar simulação</button><span class="muted">Dados reais; nenhuma ordem real é enviada.</span></div>
    <div class="grid g4">${kpi("Saldo virtual", num(p.balance, 2), "inicial " + num(p.initial_balance, 0))}${kpi("Resultado", pct(p.return, 2))}${kpi("Posições abertas", p.open.length)}${kpi("Trades encerrados", p.stats.trades, "win rate " + pct(p.stats.win_rate) + " · exp " + num(p.stats.expectancy_r) + "R")}</div>
    <div class="grid g2" style="margin-top:14px">${card("Resultado acumulado (R)", eq.length > 1 ? Charts.line(eq).outerHTML : `<p class="muted">Sem trades encerrados ainda.</p>`)}
    ${card("Posições abertas", table([{ t: "Ativo", f: r => r.symbol }, { t: "TF", f: r => r.timeframe }, { t: "Lado", f: r => r.direction > 0 ? tag("LONG", "ok") : tag("SHORT", "no") }, { t: "Entrada", num: 1, f: r => r.entry }, { t: "Stop", num: 1, f: r => r.stop }, { t: "Alvo", num: 1, f: r => r.target }, { t: "Aberta", f: r => r.opened_at }], p.open))}</div>
    <div style="margin-top:14px">${card("Histórico", table([{ t: "Ativo", f: r => r.symbol }, { t: "Lado", f: r => r.direction > 0 ? "LONG" : "SHORT" }, { t: "Entrada", num: 1, f: r => r.entry }, { t: "Saída", num: 1, f: r => r.exit }, { t: "Motivo", f: r => r.exit_reason }, { t: "Taxas", num: 1, f: r => num(r.fees, 2) }, { t: "PnL", num: 1, cls: r => cls(r.pnl), f: r => num(r.pnl, 2) }, { t: "R", num: 1, cls: r => cls(r.net_r), f: r => num(r.net_r, 2) }, { t: "Fechada", f: r => r.closed_at }], p.closed))}</div>`;
    $("#step").onclick = async () => { await api("/api/paper/step", { method: "POST" }); route(); };
  },

  async settings(v) {
    const [s, a] = await Promise.all([api("/api/settings"), api("/api/audit?limit=50")]);
    v.innerHTML = `<div class="grid g2">
      ${card("Segurança", `<p>Execução real: ${tag("DESABILITADA", "no")}</p><p class="muted">${esc(s.security)}</p>`)}
      ${card("Integrações", `<p>Banco: <code>${esc(s.database)}</code></p><p>Binance REST: <code>${esc(s.binance_rest_url)}</code></p><p>Data lake: <code>${esc(s.lake_dir)}</code></p><p>Telegram: ${s.telegram_configured ? tag("configurado", "ok") : tag("não configurado (defina QUANT_TELEGRAM_BOT_TOKEN e QUANT_TELEGRAM_CHAT_ID no .env)", "w")}</p>`)}
      ${card("Custos simulados", `<pre>${esc(JSON.stringify(s.costs, null, 2))}</pre>`)}
      ${card("Critérios de aprovação (configuration/approval_criteria.json)", `<pre>${esc(JSON.stringify(s.approval_criteria, null, 2))}</pre>`)}
      ${card("Paper trading", `<pre>${esc(JSON.stringify(s.paper, null, 2))}</pre><p class="muted">Liquidez mínima do universo: ${s.min_quote_volume_24h.toLocaleString()} USDT/24h</p>`)}
      ${card("Log de auditoria", table([{ t: "Quando", f: r => r.created_at.slice(0, 19) }, { t: "Ator", f: r => r.actor }, { t: "Ação", f: r => r.action }, { t: "Entidade", f: r => esc(r.entity) }], a))}
    </div>`;
  },
};

const TITLES = { dashboard: "Dashboard", scanner: "Market Scanner", lab: "Strategy Lab", alpha: "Alpha Discovery", intel: "Market Intelligence", copy: "Copy Trading Intelligence", signals: "Signals", performance: "Performance", paper: "Paper Trading", settings: "Settings" };

async function route() {
  const [page, arg] = (location.hash.slice(1) || "dashboard").split("/");
  const fn = PAGES[page] || PAGES.dashboard;
  document.querySelectorAll("nav a").forEach(a => a.classList.toggle("on", a.getAttribute("href") === "#" + page));
  $("#title").textContent = TITLES[page] || "Dashboard";
  const v = $("#view"); v.innerHTML = `<div class="loading">Carregando…</div>`;
  try { await fn(v, arg); } catch (e) { v.innerHTML = `<div class="notice">Erro ao carregar: ${esc(e.message)}</div>`; console.error(e); }
}
window.addEventListener("hashchange", route);
$("#refresh").onclick = route;
setInterval(() => $("#clock").textContent = new Date().toISOString().slice(0, 19).replace("T", " ") + " UTC", 1000);
route();
