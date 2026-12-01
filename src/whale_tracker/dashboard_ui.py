DASHBOARD_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Whale, Polymarket &amp; Kalshi Radar</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+Condensed:wght@400;500;600&family=Spectral:ital,wght@1,400;1,500;1,600&display=swap" rel="stylesheet">
<style>
  /* Day chart: pale sea paper, navy ink, buoy red, sounding teal, ochre land */
  :root {
    --paper: #E8EFEE;
    --paper-2: #DCE6E5;
    --land: #EADFB8;
    --ink: #13314A;
    --ink-2: #4A6275;
    --rule: #B7C8C9;
    --contour: #9DBEC2;
    --buoy: #B83227;
    --sound: #19705F;
    --ochre-ink: #7A5B12;
    --focus: #1F5F99;
    --serif: "Spectral", Georgia, "Times New Roman", serif;
    --sans: "IBM Plex Sans Condensed", "Arial Narrow", "Helvetica Neue", Arial, sans-serif;
    color-scheme: light;
  }
  /* Night chart: the dim amber-on-navy palette ships switch to after dark */
  @media (prefers-color-scheme: dark) {
    :root:not([data-theme="light"]) {
      --paper: #0E1A24; --paper-2: #142431; --land: #2E2A19; --ink: #DCCCA2; --ink-2: #9C9177;
      --rule: #2A3C49; --contour: #24485C; --buoy: #E37A6B; --sound: #6CC0A8; --ochre-ink: #E2C46E;
      --focus: #8FC1F0; color-scheme: dark;
    }
  }
  :root[data-theme="dark"] {
    --paper: #0E1A24; --paper-2: #142431; --land: #2E2A19; --ink: #DCCCA2; --ink-2: #9C9177;
    --rule: #2A3C49; --contour: #24485C; --buoy: #E37A6B; --sound: #6CC0A8; --ochre-ink: #E2C46E;
    --focus: #8FC1F0; color-scheme: dark;
  }

  * { box-sizing: border-box; }
  html { -webkit-text-size-adjust: 100%; }
  body {
    margin: 0;
    background: var(--paper);
    color: var(--ink);
    font: 400 15px/1.5 var(--sans);
    font-variant-numeric: tabular-nums;
  }
  :focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; }
  button, input, select { font: inherit; color: inherit; }
  code { font-family: var(--sans); font-weight: 600; background: var(--paper-2); padding: 1px 5px; border-radius: 3px; }

  /* Masthead */
  .mast {
    display: flex; flex-wrap: wrap; align-items: baseline; gap: 12px 28px;
    padding: 20px 32px 14px;
  }
  .mast h1 {
    margin: 0; font: italic 500 28px/1.1 var(--serif); letter-spacing: -0.01em;
  }
  .mast .sub { color: var(--ink-2); font-size: 14px; }
  .controls { margin-left: auto; display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
  .search {
    width: 260px; padding: 7px 10px; border: 1px solid var(--rule); border-radius: 4px;
    background: transparent;
  }
  .search::placeholder { color: var(--ink-2); }
  select { padding: 7px 8px; border: 1px solid var(--rule); border-radius: 4px; background: var(--paper); }
  .btn {
    padding: 7px 14px; border: 1px solid var(--ink); border-radius: 4px; background: var(--ink);
    color: var(--paper); font-weight: 600; cursor: pointer;
  }
  .btn:hover { opacity: .88; }
  .updated { color: var(--ink-2); font-size: 13px; min-width: 120px; }

  /* The one bold element: a depth-contour band with soundings */
  .chart {
    position: relative; overflow: hidden;
    margin: 0 32px; border: 1px solid var(--rule); border-radius: 6px;
    background: var(--paper-2);
  }
  .chart svg { position: absolute; inset: 0; width: 100%; height: 100%; }
  .chart svg path { fill: none; stroke: var(--contour); stroke-width: 1; opacity: .75; }
  .nowrap { white-space: nowrap; }
  .soundings {
    position: relative; display: grid; grid-template-columns: repeat(6, minmax(0, 1fr));
    gap: 8px; padding: 22px 24px 20px;
  }
  .sounding { min-width: 0; }
  .sounding .depth {
    display: block; font: italic 500 44px/1 var(--serif); letter-spacing: -0.02em;
    font-variant-numeric: lining-nums tabular-nums;
  }
  .sounding .depth.warm { color: var(--sound); }
  .sounding .depth.alert { color: var(--buoy); }
  .sounding .what { display: block; margin-top: 6px; font-weight: 600; font-size: 14px; }
  .sounding .note { display: block; color: var(--ink-2); font-size: 13px; overflow-wrap: anywhere; }

  /* Legend rail + chart body */
  .frame { display: grid; grid-template-columns: 220px minmax(0, 1fr); gap: 32px; padding: 24px 32px 48px; }
  .legend { display: flex; flex-direction: column; gap: 2px; position: sticky; top: 16px; align-self: start; }
  .legend .key {
    display: flex; justify-content: space-between; align-items: baseline; gap: 10px;
    padding: 7px 10px; border: 0; border-left: 3px solid transparent; background: none;
    text-align: left; cursor: pointer; border-radius: 0 4px 4px 0; color: var(--ink-2);
  }
  .legend .key:hover { background: var(--paper-2); color: var(--ink); }
  .legend .key[aria-selected="true"] { border-left-color: var(--ink); color: var(--ink); font-weight: 600; background: var(--paper-2); }
  .legend .key .n { font-size: 13px; color: var(--ink-2); font-weight: 400; }
  .legend .group { margin: 14px 0 4px 13px; font: italic 400 14px var(--serif); color: var(--ink-2); }
  .legend .group:first-child { margin-top: 0; }

  .panel { display: none; }
  .panel.active { display: block; }
  .duo { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 36px 40px; }
  .block + .block { margin-top: 36px; }
  .duo .block + .block { margin-top: 0; }
  .block h2 {
    margin: 0 0 4px; font: italic 500 21px/1.25 var(--serif);
  }
  .block .lede { margin: 0 0 12px; color: var(--ink-2); font-size: 14px; max-width: 72ch; }
  .chips { display: flex; flex-wrap: wrap; gap: 6px; margin: 0 0 12px; }
  .chip {
    padding: 3px 10px; border: 1px solid var(--rule); border-radius: 999px; background: none;
    font-size: 13px; cursor: pointer; color: var(--ink-2);
  }
  .chip[aria-pressed="true"] { border-color: var(--ink); color: var(--ink); font-weight: 600; }

  /* Tables: banded like chart grid squares, no boxes */
  .scroll { overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 14px; }
  th {
    text-align: left; font-weight: 600; color: var(--ink-2); font-size: 13px;
    padding: 6px 10px; border-bottom: 1.5px solid var(--ink); white-space: nowrap;
  }
  td { padding: 7px 10px; vertical-align: top; }
  tbody tr:nth-child(even) td { background: color-mix(in srgb, var(--paper-2) 60%, transparent); }
  tbody tr.hot td { background: var(--land); }
  .num { text-align: right; white-space: nowrap; }
  .pos { color: var(--sound); font-weight: 600; }
  .neg { color: var(--buoy); font-weight: 600; }
  .quiet { color: var(--ink-2); }
  .strong { font-weight: 600; }
  .wrap-text { min-width: 180px; }

  /* Status marks: a small buoy square before the code, no pill */
  .mark { white-space: nowrap; font-weight: 600; font-size: 13px; }
  .mark::before { content: ""; display: inline-block; width: 8px; height: 8px; margin-right: 6px; vertical-align: 1px; border-radius: 1px; background: currentColor; }
  .m-go { color: var(--sound); }
  .m-warn { color: var(--ochre-ink); }
  .m-stop { color: var(--buoy); }
  .m-info { color: var(--ink-2); }

  .tick { border: 0; background: none; padding: 0; font-weight: 600; cursor: pointer; text-decoration: underline; text-decoration-color: var(--contour); text-underline-offset: 3px; }
  .tick:hover { text-decoration-color: var(--ink); }
  .reasons { display: flex; flex-direction: column; gap: 2px; }
  .meter { display: inline-block; width: 64px; height: 6px; margin-left: 8px; vertical-align: 2px; background: var(--paper-2); border-radius: 3px; overflow: hidden; }
  .meter i { display: block; height: 100%; background: var(--ink); }
  .empty { padding: 14px 0; color: var(--ink-2); max-width: 70ch; }
  .copy { padding: 2px 8px; border: 1px solid var(--rule); border-radius: 4px; background: none; cursor: pointer; font-size: 13px; }

  .toast {
    position: fixed; right: 20px; bottom: 20px; padding: 9px 14px; border-radius: 4px;
    background: var(--ink); color: var(--paper); font-weight: 600; opacity: 0; transition: opacity .2s;
    pointer-events: none;
  }
  .toast.show { opacity: 1; }

  @media (max-width: 1100px) {
    .soundings { grid-template-columns: repeat(3, minmax(0, 1fr)); row-gap: 18px; }
    .duo { grid-template-columns: minmax(0, 1fr); }
  }
  @media (max-width: 820px) {
    .mast { padding: 16px 16px 12px; }
    .controls { margin-left: 0; width: 100%; }
    .search { flex: 1 1 180px; width: auto; }
    .chart { margin: 0 16px; }
    .soundings { grid-template-columns: repeat(2, minmax(0, 1fr)); padding: 16px; }
    .sounding .depth { font-size: 34px; }
    .frame { grid-template-columns: minmax(0, 1fr); gap: 16px; padding: 16px 16px 40px; }
    .legend { position: static; flex-direction: row; overflow-x: auto; gap: 4px; padding-bottom: 4px; }
    .legend .group { display: none; }
    .legend .key { flex: 0 0 auto; border-left: 0; border-bottom: 3px solid transparent; border-radius: 4px 4px 0 0; }
    .legend .key[aria-selected="true"] { border-bottom-color: var(--ink); }
  }
  @media (prefers-reduced-motion: reduce) { .toast { transition: none; } }
</style>
</head>
<body>
<header class="mast">
  <h1>Whale, Polymarket &amp; Kalshi Radar</h1>
  <span class="sub">US insiders, Congress and options flow, prediction-market arbs and sports sharps, on free data.</span>
  <div class="controls">
    <label class="sr" for="search" hidden>Search</label>
    <input id="search" class="search" type="search" placeholder="Search tickers, markets, wallets (press /)" aria-label="Search all tables" oninput="renderAll()">
    <select id="refreshRate" aria-label="Auto refresh" onchange="setAutoRefresh()">
      <option value="0">Auto refresh off</option>
      <option value="15">Every 15s</option>
      <option value="30" selected>Every 30s</option>
      <option value="60">Every 60s</option>
    </select>
    <button class="btn" onclick="loadData()">Refresh</button>
    <span id="lastUpdated" class="updated" aria-live="polite">Loading data</span>
  </div>
</header>

<section class="chart" aria-label="Key numbers">
  <svg id="contours" aria-hidden="true" preserveAspectRatio="none"></svg>
  <div id="soundings" class="soundings"></div>
</section>

<div class="frame">
  <nav class="legend" role="tablist" aria-label="Sections">
    <span class="group">Overview</span>
    <button class="key" role="tab" data-tab="overview" aria-selected="true" onclick="showTab('overview')">Radar Overview</button>
    <button class="key" role="tab" data-tab="paper" aria-selected="false" onclick="showTab('paper')">Paper Trading <span class="n" id="cnt-paper">0</span></button>
    <span class="group">US equities</span>
    <button class="key" role="tab" data-tab="stocks" aria-selected="false" onclick="showTab('stocks')">US Stock Whales <span class="n" id="cnt-stocks">0</span></button>
    <button class="key" role="tab" data-tab="feeds" aria-selected="false" onclick="showTab('feeds')">US Equity Feeds <span class="n" id="cnt-feeds">0</span></button>
    <button class="key" role="tab" data-tab="noisedesk" aria-selected="false" onclick="showTab('noisedesk')">Noise Desk (MES) <span class="n" id="cnt-nd">0</span></button>
    <span class="group">Prediction markets</span>
    <button class="key" role="tab" data-tab="arbs" aria-selected="false" onclick="showTab('arbs')">Polymarket Arbs <span class="n" id="cnt-arbs">0</span></button>
    <button class="key" role="tab" data-tab="whales" aria-selected="false" onclick="showTab('whales')">Polymarket Whales <span class="n" id="cnt-whales">0</span></button>
    <button class="key" role="tab" data-tab="kalshi" aria-selected="false" onclick="showTab('kalshi')">Kalshi Whales <span class="n" id="cnt-kalshi">0</span></button>
    <button class="key" role="tab" data-tab="cross" aria-selected="false" onclick="showTab('cross')">Poly x Kalshi Arb <span class="n" id="cnt-cross">0</span></button>
    <button class="key" role="tab" data-tab="weather" aria-selected="false" onclick="showTab('weather')">Weather Edge <span class="n" id="cnt-weather">0</span></button>
    <span class="group">Sports</span>
    <button class="key" role="tab" data-tab="sharps" aria-selected="false" onclick="showTab('sharps')">Sports Sharps <span class="n" id="cnt-sharps">0</span></button>
    <button class="key" role="tab" data-tab="sports" aria-selected="false" onclick="showTab('sports')">Sports Backtest <span class="n" id="cnt-sports">0</span></button>
  </nav>

  <main>
    <div id="overview" class="panel active" role="tabpanel"></div>
    <div id="paper" class="panel" role="tabpanel"></div>
    <div id="stocks" class="panel" role="tabpanel"></div>
    <div id="feeds" class="panel" role="tabpanel"></div>
    <div id="noisedesk" class="panel" role="tabpanel"></div>
    <div id="arbs" class="panel" role="tabpanel"></div>
    <div id="whales" class="panel" role="tabpanel"></div>
    <div id="kalshi" class="panel" role="tabpanel"></div>
    <div id="cross" class="panel" role="tabpanel"></div>
    <div id="weather" class="panel" role="tabpanel"></div>
    <div id="sharps" class="panel" role="tabpanel"></div>
    <div id="sports" class="panel" role="tabpanel"></div>
  </main>
</div>
<div id="toast" class="toast" role="status">Copied</div>

<script>
const state = {
  overview: { stocks: [], pm_arbs: [], pm_whales: [], kalshi_whales: [], cross_arbs: [], cross_candidates: [] },
  feeds: { insiders: [], congress: [], rvol: [], uoa: [], alerts: [], sports_backtests: [], counts: {} },
  sports: { consensus: [], record: [], signals: [], sharp_fills: [], reversion_runs: [], grades: {} },
  weather: { signals: [], record: {}, ensemble_signals: [], ensemble_record: {} },
  strategies: { record: [], signals: [], backtests: [], timing_wallets: [] },
  noiseDesk: { snapshots: [], trades: [], backtests: [] },
  paper: { bankroll: 10000, equity: 10000, cash: 10000, total: {}, families: [], strategies: [], curve: [], open_positions: [], recent_closed: [] },
  feedFilter: 'All', paperFilter: 'All', ndFilter: 'base', arbFilter: 'All', whaleFilter: 'All', kalshiFilter: 'All',
  timer: null
};

function esc(v) {
  return String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function usd(n, digits = 0) {
  return '$' + Number(n || 0).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
function signed(n, digits = 2, prefix = '$') {
  const v = Number(n || 0);
  const cls = v > 0 ? 'pos' : v < 0 ? 'neg' : 'quiet';
  const body = prefix + Math.abs(v).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return `<span class="${cls}">${v > 0 ? '+' : v < 0 ? '&minus;' : ''}${body}</span>`;
}
function pct(n, digits = 2) { return Number(n || 0).toFixed(digits) + '%'; }
function mark(code, tone) { return `<span class="mark m-${tone}">${esc(code)}</span>`; }
function when(ts) {
  if (!ts) return '';
  const d = typeof ts === 'number' ? new Date(ts * 1000) : new Date(String(ts).replace(' ', 'T') + (String(ts).includes('Z') || String(ts).includes('+') ? '' : 'Z'));
  const txt = isNaN(d) ? esc(ts) : d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  return `<span class="nowrap">${txt}</span>`;
}
function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg; el.classList.add('show');
  setTimeout(() => el.classList.remove('show'), 1800);
}
function copyText(txt) {
  if (navigator.clipboard) navigator.clipboard.writeText(txt).then(() => toast('Copied pair JSON'));
}
function showTab(id) {
  document.querySelectorAll('.panel').forEach(p => p.classList.toggle('active', p.id === id));
  document.querySelectorAll('.legend .key').forEach(b => b.setAttribute('aria-selected', String(b.dataset.tab === id)));
}
function filterTicker(sym) {
  document.getElementById('search').value = sym;
  showTab('feeds');
  renderAll();
}
function query() { return (document.getElementById('search').value || '').trim().toLowerCase(); }
function matchRow(obj) { const q = query(); return !q || JSON.stringify(obj).toLowerCase().includes(q); }
function chips(key, options, rerender) {
  return `<div class="chips">` + options.map(k =>
    `<button class="chip" aria-pressed="${state[key] === k}" onclick="state['${key}']='${k}';${rerender}()">${esc(k)}</button>`
  ).join('') + `</div>`;
}
function table(head, rows, emptyHtml) {
  if (!rows.length) return `<p class="empty">${emptyHtml}</p>`;
  const th = head.map(h => `<th${h.num ? ' class="num"' : ''}>${h.label}</th>`).join('');
  return `<div class="scroll"><table><thead><tr>${th}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
}
function block(title, lede, body) {
  return `<section class="block"><h2>${title}</h2>${lede ? `<p class="lede">${lede}</p>` : ''}${body}</section>`;
}
const H = (label, num) => ({ label, num });

/* Depth contours: drawn once, static */
function drawContours() {
  const svg = document.getElementById('contours');
  const w = 1200, h = 200;
  svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
  const centres = [[180, 150, 1], [860, 40, 1.3]];
  let paths = '';
  centres.forEach(([cx, cy, s], ci) => {
    for (let k = 1; k <= 9; k++) {
      const r = k * 34 * s;
      let d = '';
      for (let a = 0; a <= 64; a++) {
        const t = (a / 64) * Math.PI * 2;
        const wob = 1 + 0.11 * Math.sin(3 * t + k * 0.7 + ci) + 0.06 * Math.sin(5 * t - k * 0.4);
        const x = cx + Math.cos(t) * r * wob * 1.7;
        const y = cy + Math.sin(t) * r * wob * 0.62;
        d += (a ? 'L' : 'M') + x.toFixed(1) + ' ' + y.toFixed(1);
      }
      paths += `<path d="${d}Z"/>`;
    }
  });
  svg.innerHTML = paths;
}

function renderSoundings() {
  const o = state.overview, f = state.feeds, s = state.sports, c = f.counts || {};
  const hot = o.stocks.filter(x => x.score >= 50).length;
  const taker = o.pm_arbs.filter(a => a.execution_mode === 'TAKER_OK');
  const bestEdge = taker.length ? Math.max(...taker.map(a => Number(a.net_edge_pct || 0))) : 0;
  const whaleUsd = o.pm_whales.reduce((t, w) => t + Number(w.notional_usd || 0), 0) +
                   o.kalshi_whales.reduce((t, k) => t + Number(k.notional_usd || 0), 0);
  const rec = (s.record || [])[0];
  const recNote = rec ? `${rec.wins} won, ${rec.losses} lost, ${rec.pending} open` : 'No signals tracked yet';
  const items = [
    { v: hot, cls: hot ? 'warm' : '', what: 'Stocks at alert score', note: o.stocks.length ? `${o.stocks.length} scored, top ${o.stocks[0].score} pts` : 'No confluence this week' },
    { v: taker.length, cls: taker.length ? 'warm' : '', what: 'Taker-ready arbs', note: taker.length ? `Best net edge ${pct(bestEdge)}` : `${o.pm_arbs.length} maker-only or none` },
    { v: (s.consensus || []).length, cls: (s.consensus || []).length ? 'warm' : '', what: 'Sharp consensus', note: recNote },
    { v: usd(whaleUsd), cls: '', what: 'Whale fills', note: `${o.pm_whales.length} Polymarket, ${o.kalshi_whales.length} Kalshi` },
    { v: o.cross_arbs.length, cls: '', what: 'Cross-venue signals', note: `${o.cross_candidates.length} candidate pairs` },
    { v: c.sent_alerts || 0, cls: '', what: 'Alerts sent', note: 'Telegram, deduplicated' },
  ];
  document.getElementById('soundings').innerHTML = items.map(i =>
    `<div class="sounding"><span class="depth ${i.cls}">${esc(i.v)}</span><span class="what">${i.what}</span><span class="note">${esc(i.note)}</span></div>`
  ).join('');

  const set = (id, n) => { document.getElementById(id).textContent = n; };
  set('cnt-stocks', o.stocks.length);
  set('cnt-feeds', f.insiders.length + f.congress.length + f.rvol.length + f.uoa.length);
  set('cnt-arbs', o.pm_arbs.length);
  set('cnt-whales', o.pm_whales.length);
  set('cnt-kalshi', o.kalshi_whales.length);
  set('cnt-cross', o.cross_arbs.length + o.cross_candidates.length);
  set('cnt-paper', (state.paper.total || {}).open || 0);
  set('cnt-nd', ((state.noiseDesk.trades || []).filter(t => t.variant === 'base')).length);
  set('cnt-weather', (state.weather.signals || []).filter(w => w.result === 'PENDING').length);
  set('cnt-sharps',(s.consensus || []).length + (s.sharp_fills || []).length);
  set('cnt-sports', (f.sports_backtests || []).length + (s.reversion_runs || []).length);
}

function stockRows(list, scale) {
  return list.map(s => `<tr class="${s.score >= 50 ? 'hot' : ''}">
    <td><button class="tick" onclick="filterTicker('${esc(s.ticker)}')">$${esc(s.ticker)}</button></td>
    <td class="num"><span class="strong">${s.score}</span><span class="meter"><i style="width:${Math.min(100, s.score / scale * 100)}%"></i></span></td>
    <td><div class="reasons">${s.reasons.map(r => `<span>${esc(r)}</span>`).join('')}</div></td></tr>`);
}

function renderOverview() {
  const o = state.overview, f = state.feeds, s = state.sports;
  const pred = [
    ...o.pm_arbs.map(a => ({ feed: 'Polymarket arb', label: a.title, tag: mark(a.execution_mode, a.execution_mode === 'TAKER_OK' ? 'go' : 'warn'), val: pct(a.net_edge_pct) })),
    ...o.pm_whales.map(w => ({ feed: 'Polymarket whale', label: w.title, tag: mark(w.wallet_tag, 'info'), val: usd(w.notional_usd) })),
    ...o.kalshi_whales.map(k => ({ feed: k.is_block_trade ? 'Kalshi block' : 'Kalshi whale', label: k.ticker, tag: esc(k.taker_side + ' @ $' + k.price), val: usd(k.notional_usd) })),
    ...o.cross_arbs.map(c => ({ feed: 'Cross-venue', label: c.label, tag: mark(c.signal_mode, 'go'), val: pct(c.net_edge_pct) })),
  ].filter(matchRow).slice(0, 10);

  document.getElementById('overview').innerHTML = `<div class="duo">
    ${block('Stock confluence', 'Insider, Congress, volume and options signals scored over 7 days. Shaded rows reach the alert score of 50.',
      table([H('Ticker'), H('Score', 1), H('Signals')], stockRows(o.stocks.filter(matchRow).slice(0, 8), 120),
        'No confluence hits yet. Run <code>whale scan --stocks-only --dry-run</code>.'))}
    ${block('Sharp consensus', 'Three or more wallets with a proven record in that sport, net long the same side in the last 24 hours.',
      table([H('Sport'), H('Market'), H('Side'), H('Sharps', 1), H('Sharp $', 1)],
        (s.consensus || []).filter(matchRow).slice(0, 8).map(x => `<tr class="hot"><td>${esc(x.sport.toUpperCase())}</td><td class="wrap-text">${esc(x.title)}</td><td class="strong">${esc(x.outcome)}</td><td class="num">${x.sharp_wallets}</td><td class="num">${usd(x.sharp_usd)}</td></tr>`),
        'No consensus right now. It appears when 3 or more sharp wallets back the same side.'))}
    ${block('Prediction markets', 'Latest arbs, whale fills and cross-venue signals.',
      table([H('Feed'), H('Market'), H('Mode or side'), H('Edge or size', 1)],
        pred.map(p => `<tr><td class="quiet">${p.feed}</td><td class="wrap-text">${esc(p.label)}</td><td>${p.tag}</td><td class="num strong">${esc(p.val)}</td></tr>`),
        'No prediction-market rows yet. Run <code>whale scan --polymarket-only --dry-run</code>.'))}
    ${block('Unusual options activity', 'Stage 2 contracts with heavy volume against open interest.',
      table([H('Ticker'), H('Contract'), H('Vol / OI', 1), H('Premium', 1)],
        f.uoa.filter(matchRow).slice(0, 8).map(u => `<tr><td><button class="tick" onclick="filterTicker('${esc(u.ticker)}')">$${esc(u.ticker)}</button></td><td>${mark(u.option_type, u.option_type === 'CALL' ? 'go' : 'stop')} ${esc(u.strike)} ${esc(u.expiry)}</td><td class="num">${esc(u.vol_oi_ratio)}x</td><td class="num strong">${usd(u.est_premium_usd)}</td></tr>`),
        'No unusual options contracts stored yet.'))}
  </div>`;
}

function renderStocks() {
  document.getElementById('stocks').innerHTML = block('US stock confluence leaderboard',
    'Insider buy +30, insider cluster +25, Congress buy +20, multi-member +15, volume spike +20, unusual options +35. Alerts fire at 50.',
    table([H('Ticker'), H('Score', 1), H('Signals')], stockRows(state.overview.stocks.filter(matchRow), 145),
      'No tickers match. Clear the search or run a stocks scan.'));
}

function renderFeeds() {
  const f = state.feeds, mode = state.feedFilter;
  const out = [chips('feedFilter', ['All', 'Options', 'Congress', 'Insiders', 'Volume'], 'renderFeeds')];
  if (mode === 'All' || mode === 'Options') {
    const rows = f.uoa.filter(matchRow);
    out.push(block(`Unusual options activity (${rows.length})`, '', table(
      [H('Ticker'), H('Contract'), H('Expiry'), H('Strike', 1), H('Volume', 1), H('Open int.', 1), H('Vol / OI', 1), H('Premium', 1)],
      rows.map(r => `<tr><td class="strong">$${esc(r.ticker)}</td><td>${mark(r.option_type, r.option_type === 'CALL' ? 'go' : 'stop')} ${esc(r.contract_symbol)}</td><td>${esc(r.expiry)}</td><td class="num">$${esc(r.strike)}</td><td class="num">${Number(r.volume).toLocaleString()}</td><td class="num">${Number(r.open_interest).toLocaleString()}</td><td class="num">${esc(r.vol_oi_ratio)}x</td><td class="num strong">${usd(r.est_premium_usd)}</td></tr>`),
      'No options rows match.')));
  }
  if (mode === 'All' || mode === 'Congress') {
    const rows = f.congress.filter(matchRow);
    out.push(block(`Congressional STOCK Act purchases (${rows.length})`, '', table(
      [H('Ticker'), H('Lawmaker'), H('Chamber'), H('Amount range'), H('Midpoint', 1), H('Traded'), H('Disclosed'), H('Since', 1)],
      rows.map(r => `<tr class="${r.amount_mid_usd >= 15000 ? 'hot' : ''}"><td class="strong">$${esc(r.ticker)}</td><td>${esc(r.member)}</td><td class="quiet">${esc(r.chamber || '')}</td><td>${esc(r.amount_range)}</td><td class="num">${usd(r.amount_mid_usd)}</td><td>${esc(r.tx_date)}</td><td>${esc(r.disclosure_date)}</td><td class="num">${r.perf_pct != null ? signed(r.perf_pct, 1, '') + '%' : ''}</td></tr>`),
      'No Congress rows match.')));
  }
  if (mode === 'All' || mode === 'Insiders') {
    const rows = f.insiders.filter(matchRow);
    out.push(block(`SEC Form 4 open-market buys (${rows.length})`, '', table(
      [H('Ticker'), H('Insider'), H('Role'), H('Shares', 1), H('Price', 1), H('Value', 1), H('Filed')],
      rows.map(r => `<tr><td class="strong">$${esc(r.ticker)}</td><td>${esc(r.insider_name)}</td><td class="quiet">${esc(r.role || '')}</td><td class="num">${Number(r.shares).toLocaleString()}</td><td class="num">$${esc(r.price)}</td><td class="num strong">${usd(r.value_usd)}</td><td>${esc(r.filing_date)}</td></tr>`),
      'No Form 4 purchases match.')));
  }
  if (mode === 'All' || mode === 'Volume') {
    const rows = f.rvol.filter(matchRow);
    out.push(block(`Volume spikes (${rows.length})`, '', table(
      [H('Ticker'), H('Close', 1), H('Change', 1), H('Volume', 1), H('20-day avg', 1), H('RVOL', 1), H('Date')],
      rows.map(r => `<tr><td class="strong">$${esc(r.ticker)}</td><td class="num">$${esc(r.close_price)}</td><td class="num">${signed(r.pct_change, 2, '')}%</td><td class="num">${Number(r.volume).toLocaleString()}</td><td class="num">${Number(r.avg_vol_20d).toLocaleString()}</td><td class="num strong">${esc(r.rvol)}x</td><td>${esc(r.trade_date)}</td></tr>`),
      'No volume spikes match.')));
  }
  document.getElementById('feeds').innerHTML = out.join('');
}

function renderArbs() {
  const mode = state.arbFilter;
  const rows = state.overview.pm_arbs.filter(a => (mode === 'All' || a.execution_mode === mode) && matchRow(a));
  document.getElementById('arbs').innerHTML = block('Polymarket orderbook arbitrage',
    'Net of the category taker fee. TAKER_OK clears the threshold after fees; MAKER_ONLY only clears it with resting orders.',
    chips('arbFilter', ['All', 'TAKER_OK', 'MAKER_ONLY'], 'renderArbs') + table(
      [H('Type'), H('Market'), H('Legs', 1), H('Gross / net cost', 1), H('Net edge', 1), H('Depth', 1), H('Mode')],
      rows.map(a => `<tr class="${a.execution_mode === 'TAKER_OK' ? 'hot' : ''}"><td class="quiet">${esc(a.arb_type)}</td><td class="wrap-text">${esc(a.title)}</td><td class="num">${esc(a.legs)}</td><td class="num">$${esc(a.gross_cost)} / $${esc(a.net_cost)}</td><td class="num">${signed(a.net_edge_pct, 2, '')}%</td><td class="num">${usd(a.max_usd_capacity)}</td><td>${mark(a.execution_mode, a.execution_mode === 'TAKER_OK' ? 'go' : 'warn')}</td></tr>`),
      'No arbitrage stored. Run <code>whale scan --polymarket-only --dry-run</code>.'));
}

function renderWhales() {
  const mode = state.whaleFilter;
  const rows = state.overview.pm_whales.filter(w => (mode === 'All' || w.wallet_tag === mode) && matchRow(w));
  const tone = t => t === 'SMART_WHALE' ? 'go' : t === 'FRESH_WALLET' ? 'warn' : 'info';
  document.getElementById('whales').innerHTML = block('Polymarket whale fills',
    'Taker fills over $10,000 from the Data API v2 feed. For sports, the Sports Sharps tab grades wallets on their record instead of total profit.',
    chips('whaleFilter', ['All', 'SMART_WHALE', 'FRESH_WALLET', 'STANDARD'], 'renderWhales') + table(
      [H('Tag'), H('Wallet'), H('Market'), H('Side and price'), H('Notional', 1), H('Wallet P&amp;L', 1)],
      rows.map(w => `<tr><td>${mark(w.wallet_tag, tone(w.wallet_tag))}</td><td class="quiet">${esc((w.wallet || '').slice(0, 10))}</td><td class="wrap-text">${esc(w.title)} (${esc(w.outcome)})</td><td>${esc(w.side)} @ $${esc(w.price)}</td><td class="num strong">${usd(w.notional_usd)}</td><td class="num">${signed(w.wallet_pnl_usd, 0)}</td></tr>`),
      'No whale fills stored yet.'));
}

function renderKalshi() {
  const mode = state.kalshiFilter;
  const rows = state.overview.kalshi_whales.filter(k => (mode === 'All' || (k.is_block_trade ? 'Blocks' : 'Large prints') === mode) && matchRow(k));
  document.getElementById('kalshi').innerHTML = block('Kalshi blocks and large prints',
    'Institutional block trades and single prints of $15,000 or more.',
    chips('kalshiFilter', ['All', 'Blocks', 'Large prints'], 'renderKalshi') + table(
      [H('Type'), H('Ticker'), H('Side and price'), H('Contracts', 1), H('Notional', 1), H('Time')],
      rows.map(k => `<tr class="${k.is_block_trade ? 'hot' : ''}"><td>${mark(k.is_block_trade ? 'BLOCK' : 'WHALE', k.is_block_trade ? 'warn' : 'info')}</td><td class="strong">${esc(k.ticker)}</td><td>${esc(k.taker_side)} @ $${esc(k.price)}</td><td class="num">${Number(k.contracts).toLocaleString()}</td><td class="num strong">${usd(k.notional_usd)}</td><td>${when(k.trade_ts)}</td></tr>`),
      'No Kalshi blocks or whale prints stored. Run <code>whale scan --kalshi-only --dry-run</code>.'));
}

function renderCross() {
  const arbs = state.overview.cross_arbs.filter(matchRow);
  const cands = state.overview.cross_candidates.filter(matchRow);
  document.getElementById('cross').innerHTML =
    block('Verified Polymarket and Kalshi pairs', 'Both directions, net of each venue\'s fees.', table(
      [H('Mode'), H('Pair'), H('Direction'), H('Poly / Kalshi yes', 1), H('Gap', 1), H('Net edge', 1), H('Depth', 1)],
      arbs.map(c => `<tr><td>${mark(c.signal_mode, c.signal_mode === 'TAKER_ARB' ? 'go' : 'warn')}</td><td class="wrap-text">${esc(c.label)}</td><td class="quiet">${esc(c.direction)}</td><td class="num">$${esc(c.poly_yes_ask)} / $${esc(c.kalshi_yes_ask)}</td><td class="num">${esc(c.divergence_cents)}c</td><td class="num">${signed(c.net_edge_pct, 2, '')}%</td><td class="num">${usd(c.max_usd_capacity)}</td></tr>`),
      'No verified pair signals yet. Add pairs to <code>data/cross_pairs.json</code>.')) +
    block('Candidate pairs', 'Fuzzy title matches. Check that both markets resolve on the same rule before adding one.', table(
      [H('Match', 1), H('Kalshi ticker'), H('Kalshi market'), H('Polymarket market'), H('')],
      cands.map(x => {
        const stub = JSON.stringify({ label: x.kalshi_title, kalshi_ticker: x.kalshi_ticker, poly_slug: x.poly_slug, poly_fee_coeff: 0.05, invert_yes_no: false }, null, 2);
        return `<tr><td class="num strong">${esc(x.similarity)}%</td><td>${esc(x.kalshi_ticker)}</td><td class="wrap-text">${esc(x.kalshi_title)}</td><td class="wrap-text">${esc(x.poly_title)}</td><td><button class="copy" onclick='copyText(${JSON.stringify(stub)})'>Copy pair JSON</button></td></tr>`;
      }),
      'No candidates yet. Run <code>whale scan --cross-only --discover-pairs --dry-run</code>.'));
}

function equityCurve(curve, bankroll) {
  if (!curve.length) return '';
  const pts = [{ equity: bankroll }, ...curve];
  const w = 640, h = 140, pad = 8;
  const vals = pts.map(p => p.equity);
  const lo = Math.min(...vals, bankroll), hi = Math.max(...vals, bankroll);
  const span = hi - lo || 1;
  const x = i => pad + (i / Math.max(1, pts.length - 1)) * (w - pad * 2);
  const y = v => h - pad - ((v - lo) / span) * (h - pad * 2);
  const d = pts.map((p, i) => (i ? 'L' : 'M') + x(i).toFixed(1) + ' ' + y(p.equity).toFixed(1)).join('');
  const last = vals[vals.length - 1];
  return `<svg viewBox="0 0 ${w} ${h}" role="img" aria-label="Paper equity from ${usd(bankroll)} to ${usd(last, 2)}" style="width:100%;max-width:720px;height:auto;display:block;margin:4px 0 8px">
    <line x1="${pad}" x2="${w - pad}" y1="${y(bankroll)}" y2="${y(bankroll)}" stroke="var(--rule)" stroke-dasharray="4 4"/>
    <path d="${d}" fill="none" stroke="${last >= bankroll ? 'var(--sound)' : 'var(--buoy)'}" stroke-width="2"/>
  </svg>`;
}

function strategyRows(list, top) {
  return list.map(r => `<tr class="${top ? 'hot' : ''}"><td class="${top ? 'strong' : ''}">${esc(top ? r.strategy.charAt(0).toUpperCase() + r.strategy.slice(1) : r.strategy)}</td><td class="num">${r.positions}</td><td class="num">${r.open}</td><td class="num">${r.closed}</td><td class="num">${r.wins}-${r.losses}</td><td class="num">${r.win_rate == null ? '' : pct(r.win_rate, 1)}</td><td class="num quiet">${r.breakeven_rate == null ? '' : pct(r.breakeven_rate, 1)}</td><td class="num">${signed(r.pnl)}</td><td class="num">${r.roi_pct == null ? '' : signed(r.roi_pct, 1, '') + '%'}</td><td class="num">${usd(r.max_drawdown, 2)}</td></tr>`);
}

function strategyBacktests() {
  const st = state.strategies || {};
  const bt = (st.backtests || []).map(r => {
    const s = r.summary || {};
    const edge = r.trades >= 30 && r.roi_pct > 0 && (r.t_stat || 0) >= 2;
    return `<tr><td class="strong">${esc(r.strategy)}</td><td class="num">${r.trades}</td><td class="num">${r.win_rate == null ? '' : pct(r.win_rate, 1)}</td><td class="num quiet">${r.breakeven_rate == null ? '' : pct(r.breakeven_rate, 1)}</td><td class="num">${r.roi_pct == null ? '' : signed(r.roi_pct, 2, '') + '%'}</td><td class="num">${r.t_stat == null ? '' : signed(r.t_stat, 2, '')}</td><td class="num">${s.worst_loss == null ? '' : signed(s.worst_loss)}</td><td class="num">${s.wins_to_cover_loss == null ? '' : Number(s.wins_to_cover_loss).toFixed(1)}</td><td>${mark(r.trades < 30 ? 'TOO FEW' : edge ? 'EDGE?' : 'NO EDGE', r.trades < 30 ? 'warn' : edge ? 'go' : 'stop')}</td><td class="quiet nowrap">${esc(r.created_at)}</td></tr>`;
  });
  return block('Strategy backtests',
    'Latest run of <code>whale backtest-sniper</code> and <code>whale backtest-btc5m</code>, after taker fees and slippage. Win rate must beat break-even with a t-stat of 2 or more over 30+ trades before a strategy is worth paper-following. For the sniper, one loss erases the number of wins shown.',
    table([H('Strategy'), H('Trades', 1), H('Win rate', 1), H('Break-even', 1), H('ROI per trade', 1), H('t', 1), H('Worst loss', 1), H('Wins to cover it', 1), H('Verdict'), H('Run')], bt,
      'No backtests yet. Run <code>whale backtest-sniper</code> or <code>whale backtest-btc5m</code>.'));
}

function renderPaper() {
  const noBtc = state.paperFilter === 'Without BTC 5m' && state.paper.views && state.paper.views.without_btc5m;
  const p = noBtc ? state.paper.views.without_btc5m : state.paper, t = p.total || {};
  const head = [H('Strategy'), H('Signals', 1), H('Open', 1), H('Closed', 1), H('W-L', 1), H('Win rate', 1), H('Break-even', 1), H('P&amp;L', 1), H('ROI', 1), H('Max drawdown', 1)];
  const resTone = x => x === 'WIN' ? 'go' : x === 'LOSS' ? 'stop' : x === 'VOID' || x === 'NO_FILL' ? 'warn' : 'info';
  const posRow = q => `<tr><td class="quiet">${esc(q.strategy)}</td><td class="wrap-text">${esc(q.market)}</td><td class="strong">${esc(q.pick)}</td><td class="num">${Number(q.entry) >= 2 ? Number(q.entry).toFixed(2) : Number(q.entry).toFixed(3)}</td><td>${when(q.opened_ts)}</td><td>${mark(q.result, resTone(q.result))}</td><td class="num">${q.pnl == null ? '' : signed(q.pnl)}${q.r_net == null ? '' : ` <span class="quiet">(${Number(q.r_net) >= 0 ? '+' : ''}${Number(q.r_net).toFixed(2)}R)</span>`}</td></tr>`;
  const posHead = [H('Strategy'), H('Market'), H('Pick'), H('Entry', 1), H('Opened'), H('Status'), H('P&amp;L', 1)];
  document.getElementById('paper').innerHTML =
    block('Paper account',
      `Polymarket signals are $100 binary bets (0.03–0.97 fills); Noise Desk MES trades are 1-contract futures paper trades (with 1-tick slippage/side + $1.24 fees). Starting bankroll ${usd(p.bankroll)}; equity ${usd(p.equity, 2)}, cash ${usd(p.cash, 2)}, ${t.open || 0} open.`,
      chips('paperFilter', ['All', 'Without BTC 5m'], 'renderPaper') +
      equityCurve(p.curve || [], p.bankroll) +
      table(head, [...strategyRows(p.families || [], true), ...strategyRows(p.strategies || [], false)],
        'No paper positions yet. They appear as signals are recorded.')) +
    strategyBacktests() +
    block('Open positions', '', table(posHead, (p.open_positions || []).filter(matchRow).map(posRow), 'No open positions.')) +
    block('Recently settled', '', table(posHead, (p.recent_closed || []).filter(matchRow).map(posRow), 'Nothing has settled yet.'));
}

function weatherRecordRow(label, r) {
  const settled = (r.wins || 0) + (r.losses || 0);
  return r.signals ? `<tr><td class="strong">${label}</td><td class="num">${r.signals}</td><td class="num">${r.pending}</td><td class="num">${r.wins}-${r.losses}</td><td class="num">${settled ? pct(r.hit_rate, 1) : ''}</td><td class="num">${settled ? Number(r.avg_entry).toFixed(3) : ''}</td><td class="num">${settled ? signed(r.roi_pct, 1, '') + '%' : ''}</td><td class="num">${signed(r.pnl_usd)}</td><td class="num">${r.brier_model ?? ''}</td><td class="num">${r.brier_market ?? ''}</td></tr>` : null;
}

function renderWeather() {
  const w = state.weather, r = w.record || {};
  const settled = (r.wins || 0) + (r.losses || 0);
  const verdict = !settled ? 'Nothing has settled yet, so there is no evidence either way.'
    : r.brier_model < r.brier_market ? `So far the forecast is better calibrated than the market (Brier ${r.brier_model} vs ${r.brier_market}).`
    : `So far the market is better calibrated than the forecast (Brier ${r.brier_market} vs ${r.brier_model}).`;
  const resTone = x => x === 'WIN' ? 'go' : x === 'LOSS' ? 'stop' : 'info';
  document.getElementById('weather').innerHTML =
    block('Daily temperature edges',
      'Two models price each bucket at the market’s settlement station: <strong>normal</strong> (ECMWF, GFS and ICON mean with a lead-time error band) and <strong>ensemble</strong> (the share of 82 GFS and ECMWF ensemble members that round into the bucket). Both are compared with the real ask after the 1% weather fee. Adapted from an open-source bot that lost money live, so read the track record before trusting a signal.',
      table([H('Model'), H('City'), H('Date'), H('Metric'), H('Bucket'), H('Buy'), H('Ask', 1), H('Model yes', 1), H('Forecast', 1), H('Edge', 1), H('Depth', 1), H('Station'), H('Result'), H('P&amp;L per $100', 1)],
        [...(w.signals || []), ...(w.ensemble_signals || [])].sort((a, b) => b.first_seen_ts - a.first_seen_ts).filter(matchRow).map(s => `<tr class="${s.result === 'PENDING' && s.last_edge >= 0.10 ? 'hot' : ''}"><td class="quiet">${esc(s.model || 'normal')}</td><td class="strong">${esc(s.city)}</td><td class="nowrap">${esc(s.target_date)}</td><td class="quiet">${esc(s.metric)}</td><td class="nowrap">${esc(s.bucket)}</td><td class="strong">${esc(s.side)}</td><td class="num">${Number(s.entry_ask).toFixed(3)}</td><td class="num">${pct(s.model_prob_yes * 100, 1)}</td><td class="num nowrap">${Number(s.model_mu).toFixed(1)} &plusmn; ${Number(s.model_sigma).toFixed(1)}&deg;${esc(s.unit)}</td><td class="num">${signed(s.last_edge * 100, 1, '')}c</td><td class="num">${usd(s.depth_usd)}</td><td class="quiet">${esc(s.station)}</td><td>${mark(s.result, resTone(s.result))}</td><td class="num">${s.pnl_per_100 == null ? '' : signed(s.pnl_per_100)}</td></tr>`),
        'No temperature edges yet. Run <code>whale scan --weather-only --dry-run</code>.')) +
    block('Track record',
      `$100 taker buy at the ask when first seen, after the weather fee. Brier score measures probability accuracy; lower is better. ${verdict}`,
      table([H('Model'), H('Signals', 1), H('Open', 1), H('W-L', 1), H('Hit rate', 1), H('Avg entry', 1), H('ROI', 1), H('P&amp;L', 1), H('Brier, model', 1), H('Brier, market', 1)],
        [weatherRecordRow('Normal', r), weatherRecordRow('Ensemble', w.ensemble_record || {})].filter(Boolean),
        'No weather signals tracked yet.'));
}

function renderSharps() {
  const s = state.sports, g = s.grades || {};
  const rec = s.record || [];
  const recRows = rec.map(r => `<tr class="${r.group === 'ALL' ? 'hot' : ''}"><td class="strong">${esc(r.group.toUpperCase())}</td><td class="num">${r.signals}</td><td class="num">${r.pending}</td><td class="num">${r.wins}-${r.losses}-${r.voids}</td><td class="num">${r.wins + r.losses ? pct(r.hit_rate, 1) : '<span class="quiet">none yet</span>'}</td><td class="num">${r.wins + r.losses ? Number(r.avg_entry).toFixed(3) : ''}</td><td class="num">${signed(r.luck_z, 2, '')}</td><td class="num">${signed(r.roi_pct, 1, '')}%</td><td class="num">${signed(r.pnl_usd)}</td><td class="num">${r.avg_clv_cents == null ? '<span class="quiet">none yet</span>' : signed(r.avg_clv_cents, 1, '') + 'c'}</td></tr>`);
  const resTone = r => r === 'WIN' ? 'go' : r === 'LOSS' ? 'stop' : r === 'VOID' ? 'warn' : 'info';
  const px = v => v == null ? '<span class="quiet">pending</span>' : Number(v).toFixed(3);

  document.getElementById('sharps').innerHTML =
    block('Sharp consensus, last 24 hours',
      `Wallets are graded per sport on settled bets: 25 or more, shrunk ROI of 3% or better, t-stat of 2 or better. Graded so far: ${g.SHARP || 0} sharp, ${g.NO_EDGE || 0} no edge, ${g.UNPROVEN || 0} unproven.`,
      table([H('Sport'), H('Market'), H('Side'), H('Sharps', 1), H('Sharp $', 1), H('Their avg price', 1), H('Opposing $', 1)],
        (s.consensus || []).filter(matchRow).map(x => `<tr class="hot"><td>${esc(x.sport.toUpperCase())}</td><td class="wrap-text">${esc(x.title)}</td><td class="strong">${esc(x.outcome)}</td><td class="num">${x.sharp_wallets}</td><td class="num">${usd(x.sharp_usd)}</td><td class="num">${Number(x.avg_price).toFixed(3)}</td><td class="num">${usd(x.opposing_usd)}</td></tr>`),
        'No consensus right now. It appears when 3 or more sharp wallets back the same side with $2,000 or more.')) +
    block('Track record',
      'Each signal is scored as a $100 taker buy at the first price after it fired, after the 5% sports fee. Closing-line value compares that price with the last price before tip-off. Luck z above 2 means wins beat what the prices implied.',
      table([H('Group'), H('Signals', 1), H('Open', 1), H('W-L-V', 1), H('Hit rate', 1), H('Avg entry', 1), H('Luck z', 1), H('ROI', 1), H('P&amp;L', 1), H('Avg CLV', 1)], recRows,
        'Nothing tracked yet. Signals are recorded the first time a consensus fires.')) +
    block('Tracked signals', '', table(
      [H('Sport'), H('Market'), H('Side'), H('Sharps', 1), H('Their price', 1), H('Signal price', 1), H('Close', 1), H('CLV', 1), H('Fired'), H('Result'), H('P&amp;L per $100', 1)],
      (s.signals || []).filter(matchRow).map(r => `<tr><td>${esc(r.sport.toUpperCase())}</td><td class="wrap-text">${esc(r.title)}</td><td class="strong">${esc(r.outcome)}</td><td class="num">${r.max_wallets}</td><td class="num">${Number(r.sharp_avg_price).toFixed(3)}</td><td class="num">${px(r.signal_price)}</td><td class="num">${r.in_game ? '<span class="quiet">in-game</span>' : px(r.close_price)}</td><td class="num">${r.clv_cents == null ? '' : signed(r.clv_cents, 1, '') + 'c'}</td><td>${when(r.first_seen_ts)}</td><td>${mark(r.result, resTone(r.result))}</td><td class="num">${r.pnl_per_100 == null ? '' : signed(r.pnl_per_100)}</td></tr>`),
      'No signals tracked yet.')) +
    block('Fills by sharp wallets', 'Sports fills of $500 or more from wallets graded sharp in that sport.', table(
      [H('Sport'), H('Market'), H('Side and outcome'), H('Price', 1), H('Notional', 1), H('Bets', 1), H('Shrunk ROI', 1), H('t', 1), H('Time')],
      (s.sharp_fills || []).filter(matchRow).map(r => `<tr><td>${esc(r.sport.toUpperCase())}</td><td class="wrap-text">${esc(r.title)}</td><td>${esc(r.side)} ${esc(r.outcome)}</td><td class="num">${Number(r.price).toFixed(3)}</td><td class="num strong">${usd(r.notional_usd)}</td><td class="num">${r.n_bets}</td><td class="num">${signed(r.shrunk_roi * 100, 1, '')}%</td><td class="num">${Number(r.t_stat).toFixed(2)}</td><td>${when(r.trade_ts)}</td></tr>`),
      'No sharp fills yet. Run <code>whale scan --sharps-only --dry-run</code>.')) +
    insiderTimingBlocks();
}

function insiderTimingBlocks() {
  const st = state.strategies || {};
  const resTone = r => r === 'WIN' ? 'go' : r === 'LOSS' ? 'stop' : r === 'VOID' ? 'warn' : 'info';
  const late = (st.signals || []).filter(x => x.strategy === 'insider-late:all').filter(matchRow).map(x => {
    let d = {}; try { d = JSON.parse(x.detail || '{}'); } catch (e) {}
    return `<tr class="${d.p_value != null && d.p_value < 0.05 && !d.truncated ? 'hot' : ''}"><td class="wrap-text">${esc(x.market)}</td><td class="strong">${esc(x.pick)}</td><td class="num">${d.fill_price == null ? '' : Number(d.fill_price).toFixed(3)}</td><td class="num strong">${usd(d.notional_usd)}</td><td class="num">${d.minutes_to_end ?? ''} min</td><td class="quiet">${esc((d.wallet || '').slice(0, 10))}</td><td class="num">${d.p_value == null ? '<span class="quiet">ungraded</span>' : Number(d.p_value).toFixed(4) + (d.truncated ? ' <span class="quiet">capped</span>' : '')}</td><td>${mark(x.result, resTone(x.result))}</td><td class="num">${x.pnl_per_100 == null ? '' : signed(x.pnl_per_100)}</td></tr>`;
  });
  const wallets = (st.timing_wallets || []).filter(matchRow).map(w => `<tr class="${w.p_value < 0.05 && !w.truncated ? 'hot' : ''}"><td class="strong">${esc(w.wallet.slice(0, 12))}</td><td class="num">${w.n_resolved}</td><td class="num">${w.wins}</td><td class="num">${Number(w.expected_wins).toFixed(1)}</td><td class="num">${Number(w.p_value).toFixed(4)}${w.truncated ? ' <span class="quiet">capped, not trusted</span>' : ''}</td><td class="num">${w.late_large_bets}</td></tr>`);
  return block('Late large bets (insider timing)',
    'Buys of $5,000 or more placed in the last hour before a market’s scheduled end, at prices still between 0.05 and 0.95. The p-value is the chance of the wallet’s win count if every bet won at the rate its entry price implied; under 0.05 (highlighted) is suspicious. Wallets with more than 500 resolved positions hit the API page cap, which skews the kept history toward winners, so their p-value is marked capped and not trusted. Sports markets end near kickoff, so there “late” means just before the game.',
    table([H('Market'), H('Outcome'), H('Fill', 1), H('Size', 1), H('Before end', 1), H('Wallet'), H('Win p-value', 1), H('Result'), H('P&amp;L per $100', 1)], late,
      'No late large bets flagged yet.')) +
  block('Wallets behind late bets', 'Win record across all resolved positions of $20 or more.',
    table([H('Wallet'), H('Resolved bets', 1), H('Wins', 1), H('Expected wins', 1), H('p-value', 1), H('Late large bets', 1)], wallets,
      'No wallets graded yet.'));
}

function renderSports() {
  const f = state.feeds, s = state.sports;
  document.getElementById('sports').innerHTML =
    block('In-game shock reversion',
      'Fades one-minute price shocks after tip-off and exits on a half reversion, a timeout or settlement. Maker P&amp;L assumes resting orders fill at the spike, so treat it as a best case. Taker P&amp;L pays the fee and 1c slippage per leg.',
      table([H('Sport'), H('Games', 1), H('z / window / hold', 1), H('Trades', 1), H('Win rate', 1), H('Maker P&amp;L', 1), H('Taker P&amp;L', 1), H('t (taker)', 1), H('Run')],
        (s.reversion_runs || []).filter(matchRow).map(r => `<tr><td>${esc(r.sport.toUpperCase())}</td><td class="num">${r.in_game_markets}</td><td class="num">${Number(r.z_entry).toFixed(1)} / ${r.window_bars} / ${r.hold_bars}m</td><td class="num">${r.trades}</td><td class="num">${pct(r.win_rate, 1)}</td><td class="num">${signed(r.maker_pnl)}</td><td class="num">${signed(r.taker_pnl)}</td><td class="num">${signed(r.t_stat, 2, '')}</td><td>${when(r.created_at)}</td></tr>`),
        'No reversion runs yet. Run <code>whale backtest-reversion --sport nba --grid-search</code>.')) +
    block('Pre-game favourite swing hedge',
      'Buys a 0.62 to 0.85 favourite when it dips to the entry price, then hedges the other side if it falls to the hedge price.',
      table([H('Sport'), H('Entry / hedge', 1), H('Scanned', 1), H('Triggered', 1), H('Both filled', 1), H('Maker P&amp;L', 1), H('Taker P&amp;L', 1), H('Run')],
        (f.sports_backtests || []).filter(matchRow).map(r => `<tr><td>${esc((r.sport || '').toUpperCase())}</td><td class="num">$${Number(r.entry_price).toFixed(2)} / $${Number(r.hedge_price).toFixed(2)}</td><td class="num">${r.markets_scanned}</td><td class="num">${r.trades_triggered}</td><td class="num">${pct(r.double_touch_rate, 1)}</td><td class="num">${signed(r.maker_pnl)}</td><td class="num">${signed(r.taker_pnl)}</td><td>${when(r.created_at)}</td></tr>`),
        'No swing-hedge runs yet. Run <code>whale backtest-sports --sport nba --max-markets 25</code>.'));
}

function renderNoiseDesk() {
  const nd = state.noiseDesk || { snapshots: [], trades: [], backtests: [] };
  const snapRows = (nd.snapshots || []).map(s => `<tr class="${/SIGNAL|BREAKEVEN|NOISE EXIT|CLOSED/.test(s.status) ? 'hot' : ''}">
    <td class="strong">${esc(s.variant)}</td><td>${esc(s.time_ny)}</td><td>${mark(s.bias, s.bias === 'LONG' ? 'go' : s.bias === 'SHORT' ? 'stop' : 'info')}</td>
    <td class="num">${s.lower == null ? '-' : Number(s.lower).toFixed(2)} – ${s.upper == null ? '-' : Number(s.upper).toFixed(2)}</td>
    <td class="num">${s.vwap == null ? '-' : Number(s.vwap).toFixed(2)}</td><td class="num strong">${s.price == null ? '-' : Number(s.price).toFixed(2)}</td>
    <td class="strong">${esc(s.status)}</td><td class="quiet">${esc(s.ticket)}</td><td class="num">${esc(s.open_r)}</td><td class="quiet">${esc(s.challenge)}</td></tr>`);
  const btRows = (nd.backtests || []).filter(matchRow).map(r => `<tr>
    <td class="strong">${esc(r.variant)}</td><td class="wrap-text">${esc(r.dataset)}</td><td class="nowrap">${esc(r.start_date)} → ${esc(r.end_date)}</td>
    <td class="num">${r.days}</td><td class="num">${r.trades}</td><td class="num">${r.win_rate == null ? '-' : pct(r.win_rate, 1)}</td>
    <td class="num">${signed(r.net_r, 2, '')}R</td><td class="num">${r.profit_factor == null ? '-' : Number(r.profit_factor).toFixed(2)}</td>
    <td class="num">${Number(r.max_dd_r).toFixed(1)}R</td><td class="num">${signed(r.pnl_usd)}</td>
    <td class="num">${r.challenge_one_plus}/${r.challenge_starts}</td><td class="quiet nowrap">${esc(r.created_at)}</td></tr>`);
  const mode = state.ndFilter;
  const trRows = (nd.trades || []).filter(t => (mode === 'all' || t.variant === mode) && matchRow(t)).map(t => `<tr class="${t.status === 'OPEN' ? 'hot' : ''}">
    <td class="quiet">${esc(t.variant)}</td><td>${esc(t.trade_date)}</td><td>${mark(t.side, t.side === 'LONG' ? 'go' : 'stop')}${t.is_override ? ' <span class="quiet">OV</span>' : ''}</td>
    <td class="num">${Number(t.entry_price).toFixed(2)}</td><td class="num">${Number(t.stop_price).toFixed(2)}</td><td class="num">${t.exit_price == null ? '-' : Number(t.exit_price).toFixed(2)}</td>
    <td>${esc(t.exit_reason || t.status)}</td><td class="num">${t.r_net == null ? '-' : signed(t.r_net, 2, '') + 'R'}</td>
    <td class="num">${t.pnl_usd == null ? '-' : signed(t.pnl_usd)}</td></tr>`);
  document.getElementById('noisedesk').innerHTML =
    block('Live Noise Desk panel (yfinance MES=F, SPY-sanitized)',
      'Tracks the 14-session Noise Area x 9:30 Opening Range on MES=F (~10m delayed free Yahoo feed, cross-checked against SPY to filter single-bar tick spikes).',
      table([H('Variant'), H('Time NY'), H('Bias'), H('Band', 1), H('VWAP', 1), H('Price', 1), H('Status'), H('Ticket'), H('Open R', 1), H('$10 Challenge')], snapRows,
        'No live snapshot yet. Run <code>whale scan --noise-desk-only --dry-run</code>.')) +
    block('Noise Desk backtests (10y ES seed &amp; live yfinance)',
      'Full bar-by-bar simulation of 1 MES ($5/pt, 1 tick slippage/side + $1.24 fees).',
      table([H('Variant'), H('Dataset'), H('Window'), H('Days', 1), H('Trades', 1), H('Win %', 1), H('Net R', 1), H('PF', 1), H('Max DD', 1), H('1 MES P&amp;L', 1), H('$10 1+ dbl', 1), H('Run')], btRows,
        'No backtests yet. Run <code>whale backtest-noise-desk</code>.')) +
    block('Mock paper trades', '',
      chips('ndFilter', ['base', 'agree', 'vm15', 'all'], 'renderNoiseDesk') +
      table([H('Variant'), H('Date'), H('Side'), H('Entry', 1), H('Stop', 1), H('Exit', 1), H('Outcome'), H('R', 1), H('P&amp;L', 1)], trRows,
        'No Noise Desk mock trades stored yet.'));
}

function renderAll() {
  renderSoundings(); renderOverview(); renderStocks(); renderFeeds(); renderNoiseDesk(); renderArbs();
  renderWhales(); renderKalshi(); renderCross(); renderWeather(); renderSharps(); renderSports(); renderPaper();
}

async function loadData() {
  const status = document.getElementById('lastUpdated');
  try {
    const [ov, fd, sp, wx, pp, stg, nd] = await Promise.all(['/api/overview', '/api/feeds', '/api/sports', '/api/weather', '/api/paper', '/api/strategies', '/api/noise-desk'].map(u => fetch(u)));
    if (!ov.ok || !fd.ok) throw new Error('API returned ' + (ov.ok ? fd.status : ov.status));
    state.overview = await ov.json();
    state.feeds = await fd.json();
    if (sp.ok) state.sports = await sp.json();
    if (wx.ok) state.weather = await wx.json();
    if (pp.ok) state.paper = await pp.json();
    if (stg.ok) state.strategies = await stg.json();
    if (nd.ok) state.noiseDesk = await nd.json();
    status.textContent = 'Updated ' + new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    renderAll();
  } catch (err) {
    status.textContent = 'Could not reach the tracker API. Is whale serve running?';
  }
}
function setAutoRefresh() {
  if (state.timer) clearInterval(state.timer);
  const secs = Number(document.getElementById('refreshRate').value || 0);
  if (secs > 0) state.timer = setInterval(loadData, secs * 1000);
}
document.addEventListener('keydown', e => {
  if (e.key === '/' && document.activeElement.tagName !== 'INPUT') {
    e.preventDefault(); document.getElementById('search').focus();
  }
});

drawContours();
renderAll();
loadData();
setAutoRefresh();
</script>
</body>
</html>"""
