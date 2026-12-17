/* TradeFlow front end.
   The browser only draws. Every figure (P&L, Sharpe, XIRR, risk scores,
   rebalance maths) is computed by the Python backend.

   Percent convention: the API sends percentages as plain numbers
   (1.23 means 1.23%). fmtPct() converts to a decimal before handing the
   value to Intl.NumberFormat's percent style. */
(() => {
  'use strict';

  /* ------------------------------------------------------------------ *
   * Constants and state
   * ------------------------------------------------------------------ */
  const C = {
    gain: '#10B981', loss: '#F43F5E', warn: '#F59E0B', accent: '#22D3EE',
    muted: '#7A869A', line: 'rgba(148,163,184,0.13)', ink: '#090D16',
    tile: '#1d2638',
  };
  const state = {
    summary: null, ticker: null, period: '1Y',
    area: null, candle: null, treemap: null, radar: null,
    sort: { key: 'current_value', dir: -1 }, filter: '',
    firstPaint: true, detailSymbol: null, detailPeriod: '6mo',
    loading: 0, rbNetWorth: 0,
  };

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
  const num = (v) => { const n = Number(v); return Number.isFinite(n) ? n : 0; };
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const shortSym = (s) => String(s).replace(/\.(NS|BO)$/, '');
  const exchOf = (s) => (String(s).endsWith('.BO') ? 'BSE' : 'NSE');
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  /* ------------------------------------------------------------------ *
   * Formatting (Indian numbering throughout)
   * ------------------------------------------------------------------ */
  const inr0 = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 });
  const inr2 = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const pctFmt = new Intl.NumberFormat('en-IN', { style: 'percent', maximumFractionDigits: 2 });
  const plain2 = new Intl.NumberFormat('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const qtyFmt = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 4 });

  const formatINR = (n) => inr0.format(num(n));
  const formatPrice = (n) => inr2.format(num(n));
  const formatCompactINR = (n) => {
    const v = num(n), a = Math.abs(v), sign = v < 0 ? '-' : '';
    if (a >= 1e7) return `${sign}₹${(a / 1e7).toFixed(2)} Cr`;
    if (a >= 1e5) return `${sign}₹${(a / 1e5).toFixed(2)} L`;
    return formatINR(v);
  };
  const fmtPct = (p) => pctFmt.format(num(p) / 100);
  const signed = (v, text) => (num(v) > 0 ? '+' : '') + text;
  const signedINR = (n) => signed(n, formatINR(n));
  const signedCompact = (n) => signed(n, formatCompactINR(n));
  const signedPct = (p) => signed(p, fmtPct(p));
  const tone = (v) => (num(v) > 0 ? 'text-gain' : num(v) < 0 ? 'text-loss' : 'text-slate-400');
  const fmtDate = (d) => {
    const dt = d instanceof Date ? d : new Date(d);
    return Number.isNaN(dt.getTime()) ? '—'
      : dt.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
  };
  const fmtTime = (d) => d.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', second: '2-digit' });

  /* ------------------------------------------------------------------ *
   * Toasts, loading bar, API helper
   * ------------------------------------------------------------------ */
  function toast(message, kind = 'ok') {
    let host = $('.toast-host');
    if (!host) {
      host = document.createElement('div');
      host.className = 'toast-host';
      host.setAttribute('role', 'status');
      document.body.appendChild(host);
    }
    const el = document.createElement('div');
    el.className = `toast ${kind === 'error' ? 'toast-error' : 'toast-ok'}`;
    el.textContent = message;
    host.appendChild(el);
    requestAnimationFrame(() => el.classList.add('show'));
    setTimeout(() => { el.classList.remove('show'); setTimeout(() => el.remove(), 250); }, 3000);
  }

  function setLoading(on) {
    state.loading = Math.max(0, state.loading + (on ? 1 : -1));
    $('#loadbar')?.classList.toggle('on', state.loading > 0);
  }

  function errorText(body, status) {
    const d = body && body.detail;
    if (typeof d === 'string') return d;
    if (Array.isArray(d) && d.length) return d.map((x) => String(x.msg || '').replace(/^Value error, /, '')).join('. ');
    return `Request failed (${status})`;
  }

  async function api(path, { silent = false, ...opts } = {}) {
    try {
      const res = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...opts });
      if (!res.ok) {
        let body = null;
        try { body = await res.json(); } catch (_) { /* not JSON */ }
        throw new Error(errorText(body, res.status));
      }
      return await res.json();
    } catch (err) {
      if (!silent) toast(err.message || 'Could not reach the server. Is uvicorn running?', 'error');
      throw err;
    }
  }

  const stamp = () => {
    const t = fmtTime(new Date());
    $('#lastUpdated').textContent = t;
    $('#footerUpdated').textContent = `${fmtDate(new Date())}, ${t}`;
  };

  /* ------------------------------------------------------------------ *
   * Market badge and marquee
   * ------------------------------------------------------------------ */
  function renderMarket() {
    const ms = window.BOOTSTRAP.market_state || {};
    const badge = $('#marketBadge');
    badge.dataset.open = String(!!ms.is_open);
    const label = String(ms.label || 'MARKET CLOSED').toLowerCase();
    $('#marketLabel').textContent = label.charAt(0).toUpperCase() + label.slice(1);
    $('#marketDetail').textContent = ms.detail || '';
  }

  const tickItem = (name, price, pct, isIndex) =>
    `<span class="tick"><span class="tick-name">${esc(name)}</span>` +
    `<span class="mono">${isIndex ? plain2.format(num(price)) : formatPrice(price)}</span>` +
    `<span class="mono ${tone(pct)}">${signedPct(pct)}</span></span>`;

  function renderMarquee() {
    const host = $('#marquee');
    const indices = (state.ticker && state.ticker.indices) || window.BOOTSTRAP.indices || [];
    const held = (state.ticker && state.ticker.holding_quotes)
      || (state.summary ? state.summary.holdings.map((h) => ({ symbol: h.symbol, price: h.cmp, change_pct: h.day_change_pct })) : []);
    const html = indices.map((i) => tickItem(i.name, i.price, i.change_pct, true)).join('')
      + held.map((h) => tickItem(shortSym(h.symbol), h.price, h.change_pct, false)).join('');
    if (!html) { host.innerHTML = ''; return; }

    // Repeat one half until it is wider than the screen, then duplicate it
    // so translateX(-50%) loops with no visible seam.
    const half = document.createElement('div');
    half.className = 'marquee-half';
    half.innerHTML = html;
    host.innerHTML = '';
    host.appendChild(half);
    let guard = 0;
    while (half.scrollWidth < window.innerWidth && guard++ < 8) half.innerHTML += html;
    host.appendChild(half.cloneNode(true));
    host.style.animationDuration = `${Math.max(30, Math.round(half.scrollWidth / 55))}s`;
  }

  /* ------------------------------------------------------------------ *
   * Hero and vitals
   * ------------------------------------------------------------------ */
  function countUp(el, to, format) {
    if (reduceMotion || !state.firstPaint) { el.textContent = format(to); return; }
    const start = performance.now(), dur = 900;
    const step = (now) => {
      const t = Math.min(1, (now - start) / dur);
      el.textContent = format(to * (1 - Math.pow(1 - t, 3)));
      if (t < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  function renderKPIs(summary) {
    const k = summary.kpis;
    const hasData = summary.holdings.length > 0;
    $('#heroSentence').classList.toggle('hidden', !hasData);
    $('#heroEmpty').classList.toggle('hidden', hasData);

    const nw = $('#kpi-networth');
    nw.title = formatINR(k.net_worth);
    countUp(nw, num(k.net_worth), formatCompactINR);

    const day = $('#kpi-daygain');
    day.className = `mono ${tone(k.day_gain)}`;
    day.textContent = `${signedCompact(k.day_gain)} (${signedPct(k.day_gain_pct)})`;

    const pnl = $('#kpi-pnl');
    pnl.className = `mono ${tone(k.total_pnl)}`;
    pnl.textContent = `${signedCompact(k.total_pnl)} (${signedPct(k.total_pnl_pct)})`;
    $('#kpi-invested').textContent = formatCompactINR(k.total_invested);

    const sharpe = num(k.sharpe);
    $('#kpi-sharpe').textContent = sharpe.toFixed(2);
    const ring = $('#ring');
    ring.style.setProperty('--p', String(Math.max(0, Math.min(100, (sharpe / 3) * 100))));
    ring.style.setProperty('--c', sharpe >= 1 ? C.gain : sharpe >= 0 ? C.warn : C.loss);

    $('#kpi-vol').textContent = `${num(k.volatility).toFixed(1)}%`;
    const x = $('#kpi-xirr');
    x.className = `big ${hasData ? tone(k.xirr) : ''}`;
    x.textContent = hasData ? signedPct(k.xirr) : '—';
  }

  /* ------------------------------------------------------------------ *
   * Charts: shared helpers
   * ------------------------------------------------------------------ */
  function observeResize(el, fn) {
    const ro = new ResizeObserver(() => fn());
    ro.observe(el);
    return ro;
  }

  function lwOptions(el, height) {
    return {
      width: el.clientWidth, height,
      layout: { background: { type: 'solid', color: 'transparent' }, textColor: C.muted, fontFamily: 'JetBrains Mono, monospace', fontSize: 11 },
      grid: { vertLines: { visible: false }, horzLines: { color: C.line } },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderVisible: false, timeVisible: false, fixLeftEdge: true, fixRightEdge: true },
      crosshair: { vertLine: { color: 'rgba(148,163,184,.4)', labelBackgroundColor: '#1d2638' }, horzLine: { visible: false, labelVisible: false } },
      localization: { dateFormat: 'dd MMM yyyy' },
    };
  }

  function toDate(t) {
    if (t && typeof t === 'object') return new Date(t.year, t.month - 1, t.day);
    if (typeof t === 'number') return new Date(t * 1000);
    return new Date(t);
  }

  /* ------------------------------------------------------------------ *
   * Portfolio vs NIFTY (Lightweight Charts area + line)
   * ------------------------------------------------------------------ */
  function ensureAreaChart() {
    if (state.area) return state.area;
    const el = $('#areaChart');
    const chart = LightweightCharts.createChart(el, {
      ...lwOptions(el, el.clientHeight || 320),
      localization: { dateFormat: 'dd MMM yyyy', priceFormatter: (v) => v.toFixed(1) },
    });
    const portfolio = chart.addAreaSeries({
      lineColor: C.gain, topColor: 'rgba(16,185,129,0.4)', bottomColor: 'rgba(16,185,129,0)',
      lineWidth: 2, priceLineVisible: false,
    });
    const nifty = chart.addLineSeries({ color: C.accent, lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
    const ro = observeResize(el, () => chart.applyOptions({ width: el.clientWidth }));
    state.area = { chart, portfolio, nifty, ro, last: null };

    chart.subscribeCrosshairMove((p) => {
      if (!p.time || !p.seriesData || !p.seriesData.size) { showReadout(state.area.last); return; }
      const a = p.seriesData.get(portfolio), b = p.seriesData.get(nifty);
      showReadout({ time: p.time, p: a && a.value, n: b && b.value });
    });
    return state.area;
  }

  function showReadout(r) {
    const el = $('#chartReadout');
    if (!r) { el.innerHTML = '&nbsp;'; return; }
    el.innerHTML =
      `<span style="color:${C.gain}">Portfolio ${num(r.p).toFixed(1)}</span>` +
      `<span style="color:${C.accent}">NIFTY 50 ${num(r.n).toFixed(1)}</span>` +
      `<span>${fmtDate(toDate(r.time))}</span>`;
  }

  function renderAreaChart(series) {
    const a = ensureAreaChart();
    const has = series && series.dates && series.dates.length > 1;
    const empty = $('#areaEmpty');
    empty.classList.toggle('hidden', has);
    if (!has) {
      empty.innerHTML = state.summary && state.summary.holdings.length
        ? 'No index history came back. Try Refresh in a minute.'
        : '<span>Add a trade to compare your portfolio with <b>NIFTY 50</b>.</span>';
      a.portfolio.setData([]); a.nifty.setData([]); a.last = null; showReadout(null);
      const chip = $('#alphaChip'); chip.textContent = 'Alpha —'; chip.className = 'chip text-slate-400';
      return;
    }
    a.portfolio.setData(series.dates.map((d, i) => ({ time: d, value: series.portfolio[i] })));
    a.nifty.setData(series.dates.map((d, i) => ({ time: d, value: series.nifty[i] })));
    a.chart.timeScale().fitContent();
    const n = series.dates.length - 1;
    a.last = { time: series.dates[n], p: series.portfolio[n], n: series.nifty[n] };
    showReadout(a.last);

    const alpha = num(series.alpha_pct);
    const chip = $('#alphaChip');
    chip.textContent = `Alpha: ${signedPct(alpha)}`;
    chip.className = `chip ${tone(alpha)}`;
    chip.title = `Portfolio ${signedPct(series.portfolio_return_pct)} against NIFTY 50 ${signedPct(series.nifty_return_pct)} over this range`;
  }

  async function loadBenchmark(period) {
    state.period = period;
    $$('#periodTabs button').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.period === period)));
    setLoading(true);
    try {
      const data = await api(`/api/benchmark?period=${encodeURIComponent(period)}`);
      if (state.period === period) renderAreaChart(data);
    } catch (_) { /* toast shown */ } finally { setLoading(false); }
  }

  /* ------------------------------------------------------------------ *
   * Heat map (ECharts treemap)
   * ------------------------------------------------------------------ */
  const mix = (a, b, t) => a.map((v, i) => Math.round(v + (b[i] - v) * t));
  function dayColor(p) {
    const t = Math.max(-1, Math.min(1, num(p) / 3));
    const base = [29, 38, 56], up = [20, 112, 90], down = [127, 42, 61];
    const [r, g, b] = t >= 0 ? mix(base, up, t) : mix(base, down, -t);
    return `rgb(${r},${g},${b})`;
  }

  function renderTreemap(holdings) {
    const el = $('#treemap');
    $('#treemapEmpty').classList.toggle('hidden', holdings.length > 0);
    if (!state.treemap) {
      state.treemap = echarts.init(el);
      observeResize(el, () => state.treemap.resize());
    }
    const data = holdings.map((h) => ({
      name: shortSym(h.symbol), value: h.current_value, dayPct: h.day_change_pct,
      dayRupees: h.day_change, itemStyle: { color: dayColor(h.day_change_pct) },
    }));
    state.treemap.setOption({
      animationDuration: 500,
      tooltip: {
        backgroundColor: '#0E1424', borderColor: 'rgba(148,163,184,.26)', textStyle: { color: '#E6EAF2', fontSize: 12 },
        formatter: (p) => `<b>${esc(p.name)}</b><br>Value ${formatINR(p.value)}<br>Today <span style="color:${num(p.data.dayPct) >= 0 ? C.gain : C.loss}">${signedPct(p.data.dayPct)}</span> (${signedINR(p.data.dayRupees)})`,
      },
      series: [{
        type: 'treemap', roam: false, nodeClick: false, breadcrumb: { show: false },
        left: 0, top: 0, right: 0, bottom: 0,
        itemStyle: { borderColor: C.ink, borderWidth: 3, gapWidth: 2, borderRadius: 3 },
        label: {
          show: true, position: 'insideTopLeft', padding: [8, 10],
          formatter: (p) => `{s|${p.name}}\n{d|${signedPct(p.data.dayPct)}}`,
          rich: { s: { color: '#fff', fontWeight: 600, fontSize: 13, lineHeight: 18 }, d: { color: 'rgba(255,255,255,.72)', fontSize: 11.5 } },
        },
        data,
      }],
    }, true);
  }

  /* ------------------------------------------------------------------ *
   * Risk shape (ECharts radar). Scores come from Python.
   * ------------------------------------------------------------------ */
  function renderRadar(summary) {
    const dna = summary.risk_dna || [];
    const has = summary.holdings.length > 0 && dna.length;
    $('#radarEmpty').classList.toggle('hidden', !!has);
    const el = $('#radar');
    if (!state.radar) {
      state.radar = echarts.init(el);
      observeResize(el, () => state.radar.resize());
    }
    if (!has) { state.radar.clear(); return; }

    const best = [...dna].sort((a, b) => b.score - a.score)[0];
    const worst = [...dna].sort((a, b) => a.score - b.score)[0];
    $('#riskNote').textContent = `Strongest: ${best.axis.toLowerCase()}. Weakest: ${worst.axis.toLowerCase()}.`;

    state.radar.setOption({
      tooltip: {
        backgroundColor: '#0E1424', borderColor: 'rgba(148,163,184,.26)', textStyle: { color: '#E6EAF2', fontSize: 12 },
        formatter: () => dna.map((d) => `${esc(d.axis)} <b>${Math.round(d.score)}</b><br><span style="color:${C.muted}">${esc(d.detail)}</span>`).join('<br>'),
      },
      radar: {
        radius: '60%', center: ['50%', '54%'], splitNumber: 4,
        indicator: dna.map((d) => ({ name: d.axis === 'Sector Concentration' ? 'Sector\nconcentration' : d.axis, max: 100 })),
        axisName: { color: '#9AA6B8', fontSize: 11, fontFamily: 'Bricolage Grotesque, sans-serif' },
        axisLine: { lineStyle: { color: C.line } }, splitLine: { lineStyle: { color: C.line } }, splitArea: { show: false },
      },
      series: [{
        type: 'radar', symbol: 'circle', symbolSize: 5,
        lineStyle: { color: C.accent, width: 1.5 }, itemStyle: { color: C.accent },
        areaStyle: { color: 'rgba(34,211,238,0.16)' },
        data: [{ value: dna.map((d) => d.score), name: 'Portfolio' }],
      }],
    }, true);
  }

  /* ------------------------------------------------------------------ *
   * Holdings table
   * ------------------------------------------------------------------ */
  function sparklineSVG(points, color) {
    if (!points || points.length < 2) return '<span class="text-slate-600">—</span>';
    const w = 80, h = 24, pad = 2;
    const min = Math.min(...points), max = Math.max(...points), span = max - min || 1;
    const step = (w - pad * 2) / (points.length - 1);
    const d = points.map((p, i) =>
      `${i ? 'L' : 'M'} ${(pad + i * step).toFixed(1)} ${(h - pad - ((p - min) / span) * (h - pad * 2)).toFixed(1)}`).join(' ');
    return `<svg class="sparkline" viewBox="0 0 ${w} ${h}" aria-hidden="true"><path d="${d}" fill="none" stroke="${color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
  }

  function renderHoldingsTable(holdings) {
    const body = $('#holdingsBody'), empty = $('#holdingsEmpty');
    const q = state.filter.trim().toLowerCase();
    let rows = holdings.filter((h) => !q || h.symbol.toLowerCase().includes(q) || h.name.toLowerCase().includes(q));
    const { key, dir } = state.sort;
    rows = [...rows].sort((a, b) => (typeof a[key] === 'string' ? a[key].localeCompare(b[key]) : num(a[key]) - num(b[key])) * dir);

    $('#holdingsCount').textContent = holdings.length ? `${holdings.length}` : '';
    $$('#holdingsTable th[data-key]').forEach((th) => {
      if (th.dataset.key === key) th.setAttribute('aria-sort', dir === 1 ? 'ascending' : 'descending');
      else th.removeAttribute('aria-sort');
    });

    if (!rows.length) {
      body.innerHTML = '';
      empty.classList.remove('hidden');
      empty.innerHTML = holdings.length
        ? `No holding matches <b>${esc(state.filter)}</b>.`
        : '<b>No holdings yet.</b> Use Add trade to record your first buy.';
      return;
    }
    empty.classList.add('hidden');
    body.innerHTML = rows.map((h) => {
      const c = h.unrealized_pnl >= 0 ? C.gain : C.loss;
      const sparkColor = h.sparkline.length > 1 && h.sparkline[h.sparkline.length - 1] < h.sparkline[0] ? C.loss : C.gain;
      return `<tr tabindex="0" data-symbol="${esc(h.symbol)}">
        <td class="sym"><b>${esc(shortSym(h.symbol))}</b><small>${exchOf(h.symbol)}</small>${h.price_ok ? '' : '<span class="stale" title="Live price unavailable; valued at your average cost">no live price</span>'}</td>
        <td class="nm" title="${esc(h.name)}">${esc(h.name)}</td>
        <td>${qtyFmt.format(h.quantity)}</td>
        <td>${formatPrice(h.avg_price)}</td>
        <td>${formatPrice(h.cmp)}</td>
        <td>${formatINR(h.invested)}</td>
        <td>${formatINR(h.current_value)}</td>
        <td class="${tone(h.unrealized_pnl)}">${signedINR(h.unrealized_pnl)}</td>
        <td class="${tone(h.unrealized_pnl_pct)}">${signedPct(h.unrealized_pnl_pct)}</td>
        <td>${fmtPct(h.weight_pct)}</td>
        <td><div class="spark">${sparklineSVG(h.sparkline, sparkColor)}</div></td>
        <td><button class="del" data-del="${esc(h.symbol)}" aria-label="Remove ${esc(shortSym(h.symbol))} position" style="--c:${c}">×</button></td>
      </tr>`;
    }).join('');
  }

  function bindHoldingsTable() {
    const body = $('#holdingsBody');
    const disarm = (b) => { b.classList.remove('armed'); b.textContent = '×'; };
    body.addEventListener('click', (e) => {
      const del = e.target.closest('[data-del]');
      if (del) {
        e.stopPropagation();
        if (del.classList.contains('armed')) { deletePosition(del.dataset.del); return; }
        $$('.del.armed', body).forEach(disarm);
        del.classList.add('armed'); del.textContent = 'Remove?';
        setTimeout(() => disarm(del), 3000);
        return;
      }
      const tr = e.target.closest('tr[data-symbol]');
      if (tr) openDetail(tr.dataset.symbol);
    });
    body.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter') return;
      const tr = e.target.closest('tr[data-symbol]');
      if (tr && e.target === tr) openDetail(tr.dataset.symbol);
    });
    $$('#holdingsTable th[data-key]').forEach((th) => th.addEventListener('click', () => {
      const k = th.dataset.key;
      state.sort = { key: k, dir: state.sort.key === k ? -state.sort.dir : (k === 'symbol' || k === 'name' ? 1 : -1) };
      if (state.summary) renderHoldingsTable(state.summary.holdings);
    }));
    $('#holdingsSearch').addEventListener('input', (e) => {
      state.filter = e.target.value;
      if (state.summary) renderHoldingsTable(state.summary.holdings);
    });
  }

  /* ------------------------------------------------------------------ *
   * Stock detail drawer with candlesticks
   * ------------------------------------------------------------------ */
  function openDetail(symbol) {
    state.detailSymbol = symbol;
    const h = state.summary && state.summary.holdings.find((x) => x.symbol === symbol);
    $('#detailTitle').textContent = shortSym(symbol);
    $('#detailSub').textContent = h ? `${h.name} · ${h.sector}` : '';
    $('#detailStats').innerHTML = h ? [
      ['Shares', qtyFmt.format(h.quantity)], ['Average', formatPrice(h.avg_price)], ['Now', formatPrice(h.cmp)],
      ['P&L', `<span class="${tone(h.unrealized_pnl)}">${signedINR(h.unrealized_pnl)} (${signedPct(h.unrealized_pnl_pct)})</span>`],
    ].map(([k, v]) => `<div><div class="text-slate-500 text-[12px]">${k}</div><div class="mono">${v}</div></div>`).join('') : '';
    window.dispatchEvent(new CustomEvent('tf-open', { detail: 'detail' }));
    setTimeout(() => openCandleChart(symbol, state.detailPeriod), 80);
  }

  async function openCandleChart(symbol, period = '6mo') {
    state.detailSymbol = symbol; state.detailPeriod = period;
    $$('#detailTabs button').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.p === period)));
    const el = $('#candleChart');
    let data;
    try { data = await api(`/api/history/${encodeURIComponent(symbol)}?period=${period}&interval=1d`); } catch (_) { return; }
    if (symbol !== state.detailSymbol || period !== state.detailPeriod) return;

    if (state.candle) { state.candle.ro.disconnect(); state.candle.chart.remove(); state.candle = null; }
    el.innerHTML = '';
    if (!data.length) {
      el.innerHTML = '<p class="empty">No price history came back for this stock. Try again in a minute.</p>';
      return;
    }
    const chart = LightweightCharts.createChart(el, lwOptions(el, 380));
    const candles = chart.addCandlestickSeries({
      upColor: C.gain, downColor: C.loss, borderVisible: false, wickUpColor: C.gain, wickDownColor: C.loss,
    });
    candles.setData(data.map((d) => ({ time: d.time, open: d.open, high: d.high, low: d.low, close: d.close })));
    candles.priceScale().applyOptions({ scaleMargins: { top: 0.06, bottom: 0.24 } });
    const vol = chart.addHistogramSeries({ priceFormat: { type: 'volume' }, priceScaleId: '' });
    vol.priceScale().applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });
    vol.setData(data.map((d) => ({ time: d.time, value: d.volume, color: d.close >= d.open ? 'rgba(16,185,129,.32)' : 'rgba(244,63,94,.32)' })));
    chart.timeScale().fitContent();
    state.candle = { chart, ro: observeResize(el, () => chart.applyOptions({ width: el.clientWidth })) };
  }

  /* ------------------------------------------------------------------ *
   * Autocomplete (debounced, keyboard friendly)
   * ------------------------------------------------------------------ */
  function attachAutocomplete(input, list, onPick) {
    let timer = null, seq = 0, active = -1;
    const hide = () => { list.classList.add('hidden'); active = -1; };
    const mark = () => $$('li', list).forEach((li, i) => li.setAttribute('aria-selected', String(i === active)));
    const pick = (li) => {
      input.value = li.dataset.symbol; hide();
      if (onPick) onPick({ symbol: li.dataset.symbol, name: li.dataset.name, exchange: li.dataset.exchange });
    };
    input.addEventListener('input', () => {
      clearTimeout(timer);
      const q = input.value.trim();
      if (!q) { hide(); return; }
      timer = setTimeout(async () => {
        const mine = ++seq;
        try {
          const res = await api(`/api/search?q=${encodeURIComponent(q)}`, { silent: true });
          if (mine !== seq) return;
          if (!res.length) { list.innerHTML = '<li class="text-slate-500">No match in the stock list</li>'; list.classList.remove('hidden'); return; }
          list.innerHTML = res.map((r) =>
            `<li role="option" data-symbol="${esc(r.symbol)}" data-name="${esc(r.name)}" data-exchange="${esc(r.exchange)}"><span>${esc(r.name)}</span><small class="mono">${esc(shortSym(r.symbol))}</small></li>`).join('');
          list.classList.remove('hidden'); active = -1;
        } catch (_) { hide(); }
      }, 220);
    });
    input.addEventListener('keydown', (e) => {
      const items = $$('li[data-symbol]', list);
      if (list.classList.contains('hidden') || !items.length) return;
      if (e.key === 'ArrowDown') { e.preventDefault(); active = (active + 1) % items.length; mark(); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); active = (active - 1 + items.length) % items.length; mark(); }
      else if (e.key === 'Enter' && active >= 0) { e.preventDefault(); pick(items[active]); }
      else if (e.key === 'Escape') { e.stopPropagation(); hide(); }
    });
    list.addEventListener('mousedown', (e) => {
      const li = e.target.closest('li[data-symbol]');
      if (li) { e.preventDefault(); pick(li); }
    });
    input.addEventListener('blur', () => setTimeout(hide, 150));
  }

  function initAutocomplete() {
    attachAutocomplete($('#tx-symbol'), $('#tx-suggest'), async ({ symbol, exchange }) => {
      if (exchange) $('#tx-exchange').value = exchange;
      const hint = $('#tx-hint');
      hint.textContent = 'Fetching latest price…';
      try {
        const bars = await api(`/api/history/${encodeURIComponent(symbol)}?period=5d&interval=1d`, { silent: true });
        if (bars.length) {
          const last = bars[bars.length - 1].close;
          $('#tx-price').value = last.toFixed(2);
          hint.textContent = `Latest close ${formatPrice(last)}. Change it if your fill was different.`;
          updateTradeTotal();
        } else hint.textContent = 'No live price found. Enter the price you traded at.';
      } catch (_) { hint.textContent = 'No live price found. Enter the price you traded at.'; }
    });
    attachAutocomplete($('#wl-symbol'), $('#wl-suggest'), null);
  }

  /* ------------------------------------------------------------------ *
   * Transactions
   * ------------------------------------------------------------------ */
  const todayISO = () => { const d = new Date(); d.setMinutes(d.getMinutes() - d.getTimezoneOffset()); return d.toISOString().slice(0, 10); };

  function prepareTradeForm() {
    const d = $('#tx-date');
    if (!d.value) d.value = todayISO();
    d.max = todayISO();
    setTimeout(() => $('#tx-symbol').focus(), 120);
  }

  function updateTradeTotal() {
    const q = num($('#tx-qty').value), p = num($('#tx-price').value);
    const hint = $('#tx-hint');
    if (q > 0 && p > 0 && !hint.textContent.startsWith('Fetching')) {
      hint.textContent = `Trade value ${formatINR(q * p)}`;
    }
  }

  async function submitTransaction(form) {
    const fd = new FormData(form);
    const payload = {
      symbol: String(fd.get('symbol') || '').trim().toUpperCase(),
      exchange: fd.get('exchange'), action: fd.get('action'),
      quantity: Number(fd.get('quantity')), price: Number(fd.get('price')),
      trade_date: `${fd.get('trade_date')}T00:00:00`,
      notes: String(fd.get('notes') || '').trim() || null,
    };
    if (!payload.symbol) { toast('Choose a stock first', 'error'); return; }
    const btn = $('button[type="submit"]', form);
    btn.disabled = true; btn.textContent = 'Saving…';
    setLoading(true);
    try {
      const res = await api('/api/transactions', { method: 'POST', body: JSON.stringify(payload) });
      state.summary = res.summary;
      renderAll({ keepBenchmarkPeriod: true });
      toast('Trade saved');
      form.reset(); $('#tx-hint').textContent = '';
      window.dispatchEvent(new CustomEvent('tf-close'));
      refreshLive(true);
    } catch (_) { /* toast shown */ } finally {
      setLoading(false); btn.disabled = false; btn.textContent = 'Save trade';
    }
  }

  async function afterMutation(res, message) {
    state.summary = res.summary;
    renderAll({ keepBenchmarkPeriod: true });
    toast(message);
    refreshLive(true);
  }

  async function deleteTransaction(id) {
    setLoading(true);
    try {
      const res = await api(`/api/transactions/${id}`, { method: 'DELETE' });
      await afterMutation(res, 'Trade deleted');
      loadTransactions();
    } catch (_) { /* toast shown */ } finally { setLoading(false); }
  }

  async function deletePosition(symbol) {
    setLoading(true);
    try {
      const res = await api(`/api/positions/${encodeURIComponent(symbol)}`, { method: 'DELETE' });
      await afterMutation(res, `${shortSym(symbol)} removed`);
    } catch (_) { /* toast shown */ } finally { setLoading(false); }
  }

  async function loadTransactions() {
    const host = $('#manageList');
    host.innerHTML = '<p class="sub">Loading…</p>';
    let rows;
    try { rows = await api('/api/transactions'); } catch (_) { host.innerHTML = ''; return; }
    if (!rows.length) { host.innerHTML = '<p class="empty"><b>No trades recorded.</b> Use Add trade to begin.</p>'; return; }
    host.innerHTML = rows.map((t) => `
      <div class="tx-row">
        <span class="mono text-slate-400">${fmtDate(t.trade_date)}</span>
        <span><b>${esc(shortSym(t.symbol))}</b> <span class="${t.action === 'BUY' ? 'text-gain' : 'text-loss'}">${t.action === 'BUY' ? 'Bought' : 'Sold'}</span>
          <span class="mono text-slate-400">${qtyFmt.format(t.quantity)} at ${formatPrice(t.price)}</span></span>
        <span class="mono hidden sm:inline">${formatINR(t.quantity * t.price)}</span>
        <button class="xbtn" data-tx="${t.id}" aria-label="Delete this trade">Delete</button>
      </div>`).join('');
    $$('[data-tx]', host).forEach((b) => b.addEventListener('click', () => {
      if (b.dataset.armed) { deleteTransaction(b.dataset.tx); return; }
      b.dataset.armed = '1'; b.textContent = 'Sure?'; b.style.color = C.loss;
      setTimeout(() => { delete b.dataset.armed; b.textContent = 'Delete'; b.style.color = ''; }, 3000);
    }));
  }

  /* ------------------------------------------------------------------ *
   * Watchlist
   * ------------------------------------------------------------------ */
  function renderWatchlist() {
    const host = $('#watchlist');
    const items = (state.ticker && state.ticker.watchlist_quotes) || [];
    if (!items.length) { host.innerHTML = '<p class="empty !py-5">Nothing on your watchlist. Add a stock below to follow its price.</p>'; return; }
    host.innerHTML = items.map((w) => {
      const gap = w.target_price && w.price > 0 ? (w.price - w.target_price) / w.target_price * 100 : null;
      const status = w.target_price == null ? '<span class="text-slate-500">No target set</span>'
        : w.alert_triggered ? `<span class="text-warn">At or below your target</span>`
        : `<span class="text-slate-400">${fmtPct(gap)} above target</span>`;
      return `<div class="watch-row">
        <div><b>${esc(shortSym(w.symbol))}</b><div class="sub truncate">${esc(w.name)}</div></div>
        <div class="mono">${w.price > 0 ? formatPrice(w.price) : '—'}</div>
        <div class="mono ${tone(w.change_pct)}">${signedPct(w.change_pct)}</div>
        <div class="hide-sm text-[13px]">${w.target_price != null ? `<span class="mono">${formatPrice(w.target_price)}</span> ` : ''}${status}</div>
        <button class="xbtn" data-wl="${w.id}" aria-label="Remove ${esc(shortSym(w.symbol))} from watchlist">Remove</button>
      </div>`;
    }).join('');
    $$('[data-wl]', host).forEach((b) => b.addEventListener('click', async () => {
      try { await api(`/api/watchlist/${b.dataset.wl}`, { method: 'DELETE' }); toast('Removed from watchlist'); refreshLive(true); } catch (_) { /* toast */ }
    }));
  }

  async function addWatch(form) {
    const fd = new FormData(form);
    const t = fd.get('target_price');
    const payload = { symbol: String(fd.get('symbol') || '').trim().toUpperCase(), target_price: t ? Number(t) : null };
    if (!payload.symbol) return;
    try {
      await api('/api/watchlist', { method: 'POST', body: JSON.stringify(payload) });
      toast('Added to watchlist'); form.reset(); refreshLive(true);
    } catch (_) { /* toast */ }
  }

  /* ------------------------------------------------------------------ *
   * Rebalance simulator (maths runs in Python)
   * ------------------------------------------------------------------ */
  function rbUpdateTotal() {
    const rows = $$('.rb-row');
    const total = rows.reduce((s, r) => s + num($('input', r).value), 0);
    const el = $('#rbTotal'), run = $('#rbRun');
    const over = total > 100.05;
    el.innerHTML = over
      ? `<span class="text-loss">Allocated ${total.toFixed(1)}%. Reduce something to get back to 100%.</span>`
      : `Allocated ${total.toFixed(1)}%` + (total < 99.95 ? ` <span class="text-slate-500">(${(100 - total).toFixed(1)}% stays in cash)</span>` : '');
    run.disabled = over;
  }

  function buildRebalance() {
    const host = $('#rebalanceRows');
    $('#rebalanceResult').innerHTML = '';
    const holdings = state.summary ? state.summary.holdings : [];
    state.rbNetWorth = holdings.reduce((s, h) => s + h.current_value, 0);
    if (!holdings.length) { host.innerHTML = '<p class="empty"><b>Nothing to rebalance.</b> Add a trade first.</p>'; $('#rbTotal').textContent = ''; return; }
    host.innerHTML = holdings.map((h) => `
      <div class="rb-row" data-symbol="${esc(h.symbol)}" data-now="${h.weight_pct}">
        <div class="flex justify-between"><b>${esc(shortSym(h.symbol))}</b><span class="mono rb-target">${h.weight_pct.toFixed(1)}%</span></div>
        <input type="range" min="0" max="100" step="0.5" value="${h.weight_pct}" aria-label="Target weight for ${esc(shortSym(h.symbol))}">
        <div class="flex justify-between text-[12.5px]"><span class="text-slate-500">Now ${h.weight_pct.toFixed(1)}%</span><span class="rb-delta mono text-slate-500">No change</span></div>
      </div>`).join('');
    $$('.rb-row', host).forEach((row) => $('input', row).addEventListener('input', () => {
      const now = num(row.dataset.now), t = num($('input', row).value);
      $('.rb-target', row).textContent = `${t.toFixed(1)}%`;
      const delta = state.rbNetWorth * (t - now) / 100;
      const d = $('.rb-delta', row);
      d.className = `rb-delta mono ${Math.abs(delta) < 1 ? 'text-slate-500' : delta > 0 ? 'text-gain' : 'text-loss'}`;
      d.textContent = Math.abs(delta) < 1 ? 'No change' : `${delta > 0 ? 'Buy' : 'Sell'} ${formatINR(Math.abs(delta))}`;
      rbUpdateTotal();
    }));
    rbUpdateTotal();
  }

  async function runRebalance(targets) {
    const out = $('#rebalanceResult');
    out.innerHTML = '<p class="sub">Calculating…</p>';
    setLoading(true);
    try {
      const res = await api('/api/rebalance', { method: 'POST', body: JSON.stringify({ targets }) });
      const moves = res.actions.filter((a) => a.action !== 'HOLD');
      if (!moves.length) { out.innerHTML = '<p class="sub">Already at these weights. Nothing would change.</p>'; return; }
      out.innerHTML = `<table class="rb-table"><thead><tr><th>Stock</th><th>Now</th><th>Target</th><th>Amount</th><th>Shares</th></tr></thead><tbody>${
        moves.map((a) => `<tr><td>${esc(shortSym(a.symbol))}</td><td>${a.current_weight.toFixed(1)}%</td><td>${a.target_weight.toFixed(1)}%</td>
          <td class="${a.rupee_delta > 0 ? 'text-gain' : 'text-loss'}">${signedINR(a.rupee_delta)}</td>
          <td class="${a.share_delta > 0 ? 'text-gain' : 'text-loss'}">${a.share_delta > 0 ? 'Buy' : 'Sell'} ${Math.abs(a.share_delta)}</td></tr>`).join('')
      }</tbody></table><p class="sub mt-3">Simulation only. No order has been placed.${res.cash_weight > 0.05 ? ` ${res.cash_weight.toFixed(1)}% would stay in cash.` : ''}</p>`;
    } catch (_) { out.innerHTML = ''; } finally { setLoading(false); }
  }

  function bindRebalance() {
    $('#rbRun').addEventListener('click', () => {
      const targets = {};
      $$('.rb-row').forEach((r) => { targets[r.dataset.symbol] = num($('input', r).value); });
      runRebalance(targets);
    });
    $('#rbReset').addEventListener('click', buildRebalance);
  }

  /* ------------------------------------------------------------------ *
   * Loading and refreshing
   * ------------------------------------------------------------------ */
  function renderAll({ keepBenchmarkPeriod = false } = {}) {
    const s = state.summary;
    if (!s) return;
    renderKPIs(s);
    renderMarket();
    renderMarquee();
    renderTreemap(s.holdings);
    renderRadar(s);
    renderHoldingsTable(s.holdings);
    renderWatchlist();
    if (keepBenchmarkPeriod && state.period !== '1Y') loadBenchmark(state.period);
    else renderAreaChart(s.benchmark_series);
    state.firstPaint = false;
    stamp();
  }

  async function refreshAll() {
    setLoading(true);
    try {
      const [summary, ticker] = await Promise.allSettled([api('/api/portfolio/summary'), api('/api/live-ticker')]);
      if (ticker.status === 'fulfilled') {
        state.ticker = ticker.value;
        window.BOOTSTRAP.market_state = ticker.value.market_state;
      }
      if (summary.status === 'fulfilled') {
        state.summary = summary.value;
        state.period = '1Y';
        $$('#periodTabs button').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.period === '1Y')));
        renderAll();
      } else if (ticker.status === 'fulfilled') {
        renderMarket(); renderMarquee(); renderWatchlist();
      }
    } finally { setLoading(false); }
  }

  function marketOpenNow() {
    const parts = new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Kolkata', weekday: 'short', hour: '2-digit', minute: '2-digit', hour12: false }).formatToParts(new Date());
    const get = (t) => parts.find((p) => p.type === t)?.value;
    const mins = (Number(get('hour')) % 24) * 60 + Number(get('minute'));
    return !['Sat', 'Sun'].includes(get('weekday')) && mins >= 9 * 60 + 15 && mins <= 15 * 60 + 30;
  }

  async function refreshLive(force = false) {
    const open = (window.BOOTSTRAP.market_state && window.BOOTSTRAP.market_state.is_open) || marketOpenNow();
    if (!force && !open) return;
    try {
      const t = await api('/api/live-ticker', { silent: !force });
      state.ticker = t;
      window.BOOTSTRAP.market_state = t.market_state;
      renderMarket(); renderMarquee(); renderWatchlist(); stamp();
    } catch (_) { /* a missed tick is fine */ }
  }

  /* ------------------------------------------------------------------ *
   * Boot
   * ------------------------------------------------------------------ */
  document.addEventListener('DOMContentLoaded', () => {
    renderMarket();
    renderMarquee();
    renderWatchlist();
    bindHoldingsTable();
    bindRebalance();
    initAutocomplete();

    $$('#periodTabs button').forEach((b) => b.addEventListener('click', () => loadBenchmark(b.dataset.period)));
    $$('#detailTabs button').forEach((b) => b.addEventListener('click', () => state.detailSymbol && openCandleChart(state.detailSymbol, b.dataset.p)));
    $('#tradeForm').addEventListener('submit', (e) => { e.preventDefault(); submitTransaction(e.target); });
    $('#watchForm').addEventListener('submit', (e) => { e.preventDefault(); addWatch(e.target); });
    $('#tx-qty').addEventListener('input', updateTradeTotal);
    $('#tx-price').addEventListener('input', updateTradeTotal);

    refreshAll();
    setInterval(() => refreshLive(false), 60000);
    window.addEventListener('resize', () => { if (state.summary) renderMarquee(); });
  });

  window.TF = { refreshAll, loadTransactions, buildRebalance, prepareTradeForm, submitTransaction, deleteTransaction, runRebalance, openCandleChart, formatINR, formatCompactINR };
})();
