// Gráficos SVG minimalistas, sem dependências externas.
const Charts = (() => {
  const NS = "http://www.w3.org/2000/svg";
  const el = (t, a = {}) => { const e = document.createElementNS(NS, t); for (const k in a) e.setAttribute(k, a[k]); return e; };
  const fmt = v => Math.abs(v) >= 1000 ? v.toFixed(0) : Math.abs(v) >= 1 ? v.toFixed(2) : v.toPrecision(4);

  function candles(c, w = 900, h = 320) {
    const svg = el("svg", { viewBox: `0 0 ${w} ${h}`, width: "100%" });
    const n = c.close.length; if (!n) return svg;
    const pad = { l: 8, r: 62, t: 10, b: 18 };
    const hi = Math.max(...c.high), lo = Math.min(...c.low);
    const y = v => pad.t + (hi - v) / (hi - lo || 1) * (h - pad.t - pad.b);
    const cw = (w - pad.l - pad.r) / n;
    for (let k = 0; k <= 4; k++) {
      const v = lo + (hi - lo) * k / 4, yy = y(v);
      svg.append(el("line", { x1: pad.l, x2: w - pad.r, y1: yy, y2: yy, stroke: "#1c2333" }));
      const t = el("text", { x: w - pad.r + 4, y: yy + 3 }); t.textContent = fmt(v); svg.append(t);
    }
    for (let i = 0; i < n; i++) {
      const x = pad.l + i * cw + cw / 2, up = c.close[i] >= c.open[i], col = up ? "#2ecc8f" : "#ff5c6c";
      svg.append(el("line", { x1: x, x2: x, y1: y(c.high[i]), y2: y(c.low[i]), stroke: col, "stroke-width": 1 }));
      const top = y(Math.max(c.open[i], c.close[i])), bh = Math.max(1, Math.abs(y(c.open[i]) - y(c.close[i])));
      svg.append(el("rect", { x: x - cw * 0.35, y: top, width: Math.max(1, cw * 0.7), height: bh, fill: col }));
    }
    [0, Math.floor(n / 2), n - 1].forEach(i => { const t = el("text", { x: pad.l + i * cw, y: h - 4 }); t.textContent = c.t[i].slice(0, 16).replace("T", " "); svg.append(t); });
    return svg;
  }

  // barras horizontais com eixo no zero (valores positivos/negativos)
  function hbars(items, w = 520, rowH = 20) {
    const h = items.length * rowH + 10, svg = el("svg", { viewBox: `0 0 ${w} ${h}`, width: "100%" });
    const max = Math.max(1e-9, ...items.map(d => Math.abs(d.v)));
    const lw = 150, zero = lw + (w - lw - 60) / 2, half = (w - lw - 60) / 2;
    svg.append(el("line", { x1: zero, x2: zero, y1: 0, y2: h, stroke: "#2a3346" }));
    items.forEach((d, i) => {
      const yy = 5 + i * rowH, len = Math.abs(d.v) / max * half;
      const t = el("text", { x: 0, y: yy + 13 }); t.textContent = d.k; svg.append(t);
      svg.append(el("rect", { x: d.v >= 0 ? zero : zero - len, y: yy + 3, width: len, height: rowH - 8, fill: d.v >= 0 ? "#2ecc8f" : "#ff5c6c", rx: 2 }));
      const v = el("text", { x: w - 56, y: yy + 13 }); v.textContent = (d.label ?? d.v.toFixed(3)); svg.append(v);
    });
    return svg;
  }

  function line(vals, w = 520, h = 160, color = "#4cc2ff") {
    const svg = el("svg", { viewBox: `0 0 ${w} ${h}`, width: "100%" });
    if (vals.length < 2) return svg;
    const mx = Math.max(...vals), mn = Math.min(...vals, 0);
    const y = v => 8 + (mx - v) / (mx - mn || 1) * (h - 20), x = i => 4 + i / (vals.length - 1) * (w - 60);
    svg.append(el("line", { x1: 4, x2: w - 56, y1: y(0), y2: y(0), stroke: "#2a3346", "stroke-dasharray": "3 3" }));
    svg.append(el("polyline", { points: vals.map((v, i) => `${x(i)},${y(v)}`).join(" "), fill: "none", stroke: color, "stroke-width": 1.5 }));
    [mx, mn].forEach(v => { const t = el("text", { x: w - 52, y: y(v) + 3 }); t.textContent = v.toFixed(1); svg.append(t); });
    return svg;
  }

  function heatmap(labels, m, size = 440) {
    const n = labels.length, cell = (size - 70) / n, svg = el("svg", { viewBox: `0 0 ${size} ${size}`, width: "100%" });
    for (let i = 0; i < n; i++) {
      const t = el("text", { x: 0, y: 70 + i * cell + cell * 0.7 }); t.textContent = labels[i].replace("USDT", ""); svg.append(t);
      const t2 = el("text", { x: 70 + i * cell + 2, y: 62, transform: `rotate(-60 ${70 + i * cell + 2} 62)` }); t2.textContent = labels[i].replace("USDT", ""); svg.append(t2);
      for (let j = 0; j < n; j++) {
        const v = m[i][j] ?? 0, a = Math.min(1, Math.abs(v));
        const r = el("rect", { x: 70 + j * cell, y: 70 + i * cell, width: cell - 1, height: cell - 1, fill: v >= 0 ? `rgba(76,194,255,${a})` : `rgba(255,92,108,${a})` });
        const ti = el("title"); ti.textContent = `${labels[i]} × ${labels[j]}: ${v?.toFixed?.(2)}`; r.append(ti); svg.append(r);
      }
    }
    return svg;
  }
  return { candles, hbars, line, heatmap };
})();
