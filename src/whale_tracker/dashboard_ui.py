DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Whale, Polymarket &amp; Kalshi Radar</title>
<style>
  :root {
    --bg: #070b14;
    --surface: #0e1525;
    --surface-2: #131c31;
    --border: rgba(148, 163, 184, 0.14);
    --border-strong: rgba(148, 163, 184, 0.28);
    --text: #e2e8f0;
    --muted: #94a3b8;
    --dim: #64748b;
    --green: #10b981;
    --green-bg: rgba(16, 185, 129, 0.14);
    --amber: #f59e0b;
    --amber-bg: rgba(245, 158, 11, 0.14);
    --sky: #38bdf8;
    --sky-bg: rgba(56, 189, 248, 0.14);
    --violet: #a78bfa;
    --violet-bg: rgba(167, 139, 250, 0.14);
    --red: #f87171;
    --red-bg: rgba(248, 113, 113, 0.14);
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, sans-serif;
    background: radial-gradient(circle at 15% 0%, #101b36 0%, var(--bg) 52%);
    color: var(--text);
    min-height: 100vh;
  }
  .wrap { max-width: 1380px; margin: 0 auto; padding: 20px 22px 44px; }
  .topbar {
    display: flex; flex-wrap: wrap; gap: 14px; align-items: center;
    justify-content: space-between; margin-bottom: 18px;
  }
  .brand { display: flex; align-items: center; gap: 12px; }
  .pulse {
    width: 10px; height: 10px; border-radius: 999px; background: var(--green);
    box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.7);
    animation: pulse 2.2s infinite;
  }
  @keyframes pulse {
    0% { box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.65); }
    70% { box-shadow: 0 0 0 9px rgba(16, 185, 129, 0); }
    100% { box-shadow: 0 0 0 0 rgba(16, 185, 129, 0); }
  }
  h1 { font-size: 19px; font-weight: 700; margin: 0; letter-spacing: -0.02em; }
  .stack-tag {
    font-size: 11px; font-weight: 600; color: var(--sky); background: var(--sky-bg);
    border: 1px solid rgba(56, 189, 248, 0.3); padding: 2px 8px; border-radius: 999px;
  }
  .controls { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
  .search-box {
    background: var(--surface); border: 1px solid var(--border); color: var(--text);
    padding: 7px 12px; border-radius: 8px; font-size: 13px; width: 250px; outline: none;
  }
  .search-box:focus { border-color: var(--sky); }
  select, .btn {
    background: var(--surface); border: 1px solid var(--border); color: var(--text);
    padding: 7px 12px; border-radius: 8px; font-size: 13px; cursor: pointer;
  }
  .btn:hover, select:hover { border-color: var(--border-strong); background: var(--surface-2); }
  .btn-primary { background: rgba(16, 185, 129, 0.16); border-color: rgba(16, 185, 129, 0.4); color: #6ee7b7; }
  .meta-time { font-size: 12px; color: var(--dim); font-variant-numeric: tabular-nums; }

  .kpis {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 12px; margin-bottom: 18px;
  }
  .kpi {
    background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
    padding: 14px 16px; display: flex; flex-direction: column; gap: 6px;
  }
  .kpi-label { font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); }
  .kpi-val { font-size: 24px; font-weight: 700; font-variant-numeric: tabular-nums; }
  .kpi-sub { font-size: 12px; color: var(--dim); }

  .tabs {
    display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 16px;
    border-bottom: 1px solid var(--border); padding-bottom: 10px;
  }
  .tab {
    background: transparent; color: var(--muted); border: 1px solid transparent;
    padding: 7px 13px; border-radius: 8px; font-size: 13px; font-weight: 600;
    cursor: pointer; display: inline-flex; align-items: center; gap: 7px;
  }
  .tab:hover { color: var(--text); background: var(--surface); }
  .tab.active {
    background: var(--surface-2); color: var(--text);
    border-color: var(--border-strong);
  }
  .cnt {
    font-size: 11px; font-variant-numeric: tabular-nums; padding: 1px 7px;
    border-radius: 999px; background: rgba(148, 163, 184, 0.14); color: var(--muted);
  }
  .tab.active .cnt { background: var(--sky-bg); color: var(--sky); }

  .panel { display: none; }
  .panel.active { display: block; }
  .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(460px, 1fr)); gap: 14px; }
  .card {
    background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
    overflow: hidden; margin-bottom: 14px;
  }
  .card-head {
    padding: 12px 16px; border-bottom: 1px solid var(--border);
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px;
  }
  .card-title { font-size: 14px; font-weight: 600; }
  .filters { display: flex; flex-wrap: wrap; gap: 6px; }
  .chip {
    background: transparent; border: 1px solid var(--border); color: var(--muted);
    padding: 3px 10px; border-radius: 999px; font-size: 12px; cursor: pointer;
  }
  .chip.active { background: var(--sky-bg); border-color: rgba(56, 189, 248, 0.4); color: var(--sky); }

  .table-wrap { overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { padding: 10px 14px; border-bottom: 1px solid rgba(148, 163, 184, 0.08); text-align: left; vertical-align: top; }
  th { font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--dim); font-weight: 600; background: rgba(7, 11, 20, 0.35); }
  tr:hover td { background: rgba(255, 255, 255, 0.02); }
  .num { text-align: right; font-variant-numeric: tabular-nums; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }

  .badge {
    display: inline-block; padding: 2px 8px; border-radius: 999px;
    font-size: 11px; font-weight: 600; white-space: nowrap;
  }
  .b-green { background: var(--green-bg); color: var(--green); }
  .b-amber { background: var(--amber-bg); color: var(--amber); }
  .b-sky { background: var(--sky-bg); color: var(--sky); }
  .b-violet { background: var(--violet-bg); color: var(--violet); }
  .b-red { background: var(--red-bg); color: var(--red); }

  .score-cell { display: flex; align-items: center; gap: 8px; }
  .bar-bg { width: 68px; height: 6px; border-radius: 999px; background: rgba(148, 163, 184, 0.16); overflow: hidden; }
  .bar-fill { height: 100%; border-radius: 999px; background: linear-gradient(90deg, var(--sky), var(--green)); }
  .reasons { display: flex; flex-wrap: wrap; gap: 5px; }
  .reason-pill {
    font-size: 12px; padding: 2px 8px; border-radius: 6px;
    background: var(--surface-2); border: 1px solid var(--border); color: var(--text);
  }
  .ticker-btn {
    background: none; border: none; color: var(--sky); font-weight: 700;
    font-size: 13px; padding: 0; cursor: pointer;
  }
  .ticker-btn:hover { text-decoration: underline; }
  .empty { padding: 28px 16px; text-align: center; color: var(--dim); font-size: 13px; }
  .empty code { color: var(--sky); background: var(--surface-2); padding: 2px 6px; border-radius: 5px; }
  .toast {
    position: fixed; bottom: 18px; right: 18px; background: var(--surface-2);
    border: 1px solid var(--border-strong); color: var(--text); padding: 8px 14px;
    border-radius: 8px; font-size: 12px; opacity: 0; pointer-events: none; transition: opacity 0.2s;
  }
  .toast.show { opacity: 1; }
</style>
</head>
<body>
<div class="wrap">
  <div class="topbar">
    <div class="brand">
      <span class="pulse"></span>
      <h1>Whale, Polymarket &amp; Kalshi Radar</h1>
      <span class="stack-tag">$0 LOCAL STACK</span>
    </div>
    <div class="controls">
      <input id="search" class="search-box" type="search" placeholder="Search ticker, member, market... (/)" oninput="renderAll()">
      <select id="refreshRate" onchange="setAutoRefresh()">
        <option value="0">Auto: Off</option>
        <option value="15">Auto: 15s</option>
        <option value="30" selected>Auto: 30s</option>
        <option value="60">Auto: 60s</option>
      </select>
      <button class="btn btn-primary" onclick="loadData()">Refresh</button>
      <span id="lastUpdated" class="meta-time">Loading...</span>
    </div>
  </div>

  <div id="kpis" class="kpis"></div>

  <div class="tabs">
    <button class="tab active" data-tab="overview" onclick="showTab('overview', this)">Radar Overview</button>
    <button class="tab" data-tab="stocks" onclick="showTab('stocks', this)">US Stock Whales <span class="cnt" id="cnt-stocks">0</span></button>
    <button class="tab" data-tab="feeds" onclick="showTab('feeds', this)">US Equity Feeds <span class="cnt" id="cnt-feeds">0</span></button>
    <button class="tab" data-tab="arbs" onclick="showTab('arbs', this)">Polymarket Arbs <span class="cnt" id="cnt-arbs">0</span></button>
    <button class="tab" data-tab="whales" onclick="showTab('whales', this)">Polymarket Whales <span class="cnt" id="cnt-whales">0</span></button>
    <button class="tab" data-tab="kalshi" onclick="showTab('kalshi', this)">Kalshi Whales <span class="cnt" id="cnt-kalshi">0</span></button>
    <button class="tab" data-tab="cross" onclick="showTab('cross', this)">Poly x Kalshi Arb <span class="cnt" id="cnt-cross">0</span></button>
    <button class="tab" data-tab="sports" onclick="showTab('sports', this)">Sports Backtest <span class="cnt" id="cnt-sports">0</span></button>
  </div>

  <div id="overview" class="panel active"></div>
  <div id="stocks" class="panel"></div>
  <div id="feeds" class="panel"></div>
  <div id="arbs" class="panel"></div>
  <div id="whales" class="panel"></div>
  <div id="kalshi" class="panel"></div>
  <div id="cross" class="panel"></div>
  <div id="sports" class="panel"></div>
</div>
<div id="toast" class="toast">Copied to clipboard</div>

<script>
let state = {
  overview: { stocks: [], pm_arbs: [], pm_whales: [], kalshi_whales: [], cross_arbs: [], cross_candidates: [] },
  feeds: { insiders: [], congress: [], rvol: [], uoa: [], alerts: [], sports_backtests: [], counts: {} },
  feedFilter: 'ALL',
  arbFilter: 'ALL',
  whaleFilter: 'ALL',
  kalshiFilter: 'ALL',
  timer: null
};

function esc(v) {
  return String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function usd(n) {
  return '$' + Number(n || 0).toLocaleString(undefined, { maximumFractionDigits: 0 });
}
function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  setTimeout(() => el.classList.remove('show'), 1800);
}
function copyText(txt) {
  if (navigator.clipboard) navigator.clipboard.writeText(txt).then(() => toast('Copied snippet'));
}
function showTab(id, btn) {
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
  document.getElementById(id).classList.add('active');
  if (btn) btn.classList.add('active');
}
function filterTicker(sym) {
  const s = document.getElementById('search');
  s.value = sym;
  const feedsBtn = document.querySelector('.tab[data-tab="feeds"]');
  showTab('feeds', feedsBtn);
  renderAll();
}
function query() {
  return (document.getElementById('search').value || '').trim().toLowerCase();
}
function matchRow(obj) {
  const q = query();
  if (!q) return true;
  return JSON.stringify(obj).toLowerCase().includes(q);
}

function renderKpis() {
  const o = state.overview;
  const f = state.feeds;
  const c = f.counts || {};
  const hotStocks = o.stocks.filter(s => s.score >= 50).length;
  const topScore = o.stocks.length ? o.stocks[0].score : 0;
  const takerArbs = o.pm_arbs.filter(a => a.execution_mode === 'TAKER_OK').length;
  const bestEdge = o.pm_arbs.length ? Math.max(...o.pm_arbs.map(a => Number(a.net_edge_pct || 0))).toFixed(2) : '0.00';
  const pmNotional = o.pm_whales.reduce((acc, w) => acc + Number(w.notional_usd || 0), 0);
  const kNotional = o.kalshi_whales.reduce((acc, k) => acc + Number(k.notional_usd || 0), 0);
  const totalFeeds = (c.insider_trades || 0) + (c.congress_trades || 0) + (c.volume_anomalies || 0) + (c.options_anomalies || 0);

  document.getElementById('cnt-stocks').textContent = o.stocks.length;
  document.getElementById('cnt-feeds').textContent = f.insiders.length + f.congress.length + f.rvol.length + f.uoa.length;
  document.getElementById('cnt-arbs').textContent = o.pm_arbs.length;
  document.getElementById('cnt-whales').textContent = o.pm_whales.length;
  document.getElementById('cnt-kalshi').textContent = o.kalshi_whales.length;
  document.getElementById('cnt-cross').textContent = o.cross_arbs.length + o.cross_candidates.length;
  document.getElementById('cnt-sports').textContent = (f.sports_backtests || []).length;

  document.getElementById('kpis').innerHTML = `
    <div class="kpi">
      <span class="kpi-label">US Stock Confluence (7d)</span>
      <span class="kpi-val">${o.stocks.length} <span class="badge ${hotStocks ? 'b-green' : 'b-sky'}">${hotStocks} &ge; 50</span></span>
      <span class="kpi-sub">Top score: ${topScore} pts</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">US Equity Signals Stored</span>
      <span class="kpi-val">${totalFeeds}</span>
      <span class="kpi-sub">${c.insider_trades || 0} Form4 &middot; ${c.congress_trades || 0} Congress &middot; ${c.volume_anomalies || 0} RVOL &middot; ${c.options_anomalies || 0} UOA</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Polymarket Arbs</span>
      <span class="kpi-val">${o.pm_arbs.length} <span class="badge b-green">${takerArbs} TAKER_OK</span></span>
      <span class="kpi-sub">Best net edge: ${bestEdge}%</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Prediction Whale Volume</span>
      <span class="kpi-val">${usd(pmNotional + kNotional)}</span>
      <span class="kpi-sub">PM: ${o.pm_whales.length} fills &middot; Kalshi: ${o.kalshi_whales.length} prints</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Cross-Venue (Poly &times; Kalshi)</span>
      <span class="kpi-val">${o.cross_arbs.length} <span class="badge b-violet">${o.cross_candidates.length} candidates</span></span>
      <span class="kpi-sub">Sent alerts: ${c.sent_alerts || 0}</span>
    </div>
  `;
}

function renderOverview() {
  const o = state.overview;
  const f = state.feeds;
  const stocks = o.stocks.filter(matchRow).slice(0, 10);
  const cong = f.congress.filter(matchRow).slice(0, 8);
  const uoa = f.uoa.filter(matchRow).slice(0, 8);
  const predRows = [
    ...o.pm_arbs.map(a => ({ kind: 'PM ARB', label: a.title, meta: a.execution_mode, val: a.net_edge_pct + '%' })),
    ...o.pm_whales.map(w => ({ kind: 'PM WHALE', label: w.title, meta: w.wallet_tag, val: usd(w.notional_usd) })),
    ...o.kalshi_whales.map(k => ({ kind: k.is_block_trade ? 'KALSHI BLOCK' : 'KALSHI WHALE', label: k.ticker, meta: k.taker_side + ' @ $' + k.price, val: usd(k.notional_usd) })),
    ...o.cross_arbs.map(c => ({ kind: 'CROSS', label: c.label, meta: c.signal_mode, val: c.net_edge_pct + '%' }))
  ].filter(matchRow).slice(0, 10);

  document.getElementById('overview').innerHTML = `
    <div class="grid-2">
      <div class="card">
        <div class="card-head"><span class="card-title">Top US Stock Confluence</span><span class="meta-time">7d window</span></div>
        ${stocks.length ? `<div class="table-wrap"><table><tr><th>Ticker</th><th>Score</th><th>Signals</th></tr>` +
          stocks.map(s => `<tr><td><button class="ticker-btn" onclick="filterTicker('${esc(s.ticker)}')">$${esc(s.ticker)}</button></td><td><div class="score-cell"><span class="badge ${s.score >= 50 ? 'b-green' : 'b-sky'}">${s.score}</span><div class="bar-bg"><div class="bar-fill" style="width:${Math.min(100, (s.score / 120) * 100)}%"></div></div></div></td><td><div class="reasons">${s.reasons.map(r => `<span class="reason-pill">${esc(r)}</span>`).join('')}</div></td></tr>`).join('') +
          `</table></div>` : `<div class="empty">No US Stock confluence hits yet. Run <code>whale scan --stocks-only --dry-run</code>.</div>`}
      </div>
      <div class="card">
        <div class="card-head"><span class="card-title">Unusual Options Activity (Stage 2)</span><span class="meta-time">Latest contracts</span></div>
        ${uoa.length ? `<div class="table-wrap"><table><tr><th>Ticker</th><th>Contract</th><th class="num">Vol / OI</th><th class="num">Est. Prem</th></tr>` +
          uoa.map(u => `<tr><td><button class="ticker-btn" onclick="filterTicker('${esc(u.ticker)}')">$${esc(u.ticker)}</button></td><td><span class="badge ${u.option_type === 'CALL' ? 'b-green' : 'b-red'}">${esc(u.option_type)}</span> <span class="mono">${esc(u.strike)} ${esc(u.expiry)}</span></td><td class="num">${esc(u.vol_oi_ratio)}x</td><td class="num"><b>${usd(u.est_premium_usd)}</b></td></tr>`).join('') +
          `</table></div>` : `<div class="empty">No UOA contracts stored yet.</div>`}
      </div>
    </div>
    <div class="grid-2">
      <div class="card">
        <div class="card-head"><span class="card-title">Newest Congressional STOCK Act Buys</span><span class="meta-time">Bargo REST feed</span></div>
        ${cong.length ? `<div class="table-wrap"><table><tr><th>Ticker</th><th>Member</th><th>Amount</th><th>Disclosed</th></tr>` +
          cong.map(c => `<tr><td><button class="ticker-btn" onclick="filterTicker('${esc(c.ticker)}')">$${esc(c.ticker)}</button></td><td>${esc(c.member)} <span class="badge b-sky">${esc(c.chamber)}</span></td><td class="mono">${esc(c.amount_range)}</td><td class="mono">${esc(c.disclosure_date)}</td></tr>`).join('') +
          `</table></div>` : `<div class="empty">No Congressional trades stored yet.</div>`}
      </div>
      <div class="card">
        <div class="card-head"><span class="card-title">Prediction Markets &amp; Cross-Venue Highlights</span><span class="meta-time">Polymarket &times; Kalshi</span></div>
        ${predRows.length ? `<div class="table-wrap"><table><tr><th>Feed</th><th>Market / Ticker</th><th>Tag / Mode</th><th class="num">Edge / Size</th></tr>` +
          predRows.map(p => `<tr><td><span class="badge b-violet">${esc(p.kind)}</span></td><td>${esc(p.label)}</td><td>${esc(p.meta)}</td><td class="num"><b>${esc(p.val)}</b></td></tr>`).join('') +
          `</table></div>` : `<div class="empty">No prediction market rows yet. Run <code>whale scan --polymarket-only --kalshi-only --dry-run</code>.</div>`}
      </div>
    </div>
  `;
}

function renderStocks() {
  const rows = state.overview.stocks.filter(matchRow);
  document.getElementById('stocks').innerHTML = `<div class="card">
    <div class="card-head"><span class="card-title">US Stock Confluence Leaderboard (Alert Threshold &ge; 50)</span></div>
    ${rows.length ? `<div class="table-wrap"><table><tr><th>Ticker</th><th>Score</th><th>Confluence Signals</th></tr>` +
      rows.map(s => `<tr><td><button class="ticker-btn" onclick="filterTicker('${esc(s.ticker)}')">$${esc(s.ticker)}</button></td><td><div class="score-cell"><span class="badge ${s.score >= 50 ? 'b-green' : 'b-sky'}">${s.score}</span><div class="bar-bg"><div class="bar-fill" style="width:${Math.min(100, (s.score / 145) * 100)}%"></div></div></div></td><td><div class="reasons">${s.reasons.map(r => `<span class="reason-pill">${esc(r)}</span>`).join('')}</div></td></tr>`).join('') +
      `</table></div>` : `<div class="empty">No matching confluence tickers.</div>`}
  </div>`;
}

function renderFeeds() {
  const f = state.feeds;
  const mode = state.feedFilter;
  const chips = ['ALL', 'UOA', 'CONGRESS', 'INSIDER', 'RVOL'].map(k =>
    `<button class="chip ${mode === k ? 'active' : ''}" onclick="state.feedFilter='${k}';renderFeeds()">${k}</button>`
  ).join('');

  let html = `<div class="card"><div class="card-head"><span class="card-title">Raw US Equity Signals</span><div class="filters">${chips}</div></div>`;
  const sections = [];

  if (mode === 'ALL' || mode === 'UOA') {
    const rows = f.uoa.filter(matchRow);
    sections.push(`<div class="card-head"><span class="card-title">Stage 2 Unusual Options Activity (${rows.length})</span></div>` +
      (rows.length ? `<div class="table-wrap"><table><tr><th>Ticker</th><th>Contract</th><th>Expiry</th><th class="num">Strike</th><th class="num">Vol</th><th class="num">OI</th><th class="num">Vol/OI</th><th class="num">Est. Premium</th></tr>` +
      rows.map(r => `<tr><td><b>$${esc(r.ticker)}</b></td><td><span class="badge ${r.option_type === 'CALL' ? 'b-green' : 'b-red'}">${esc(r.option_type)}</span> <span class="mono">${esc(r.contract_symbol)}</span></td><td class="mono">${esc(r.expiry)}</td><td class="num">$${esc(r.strike)}</td><td class="num">${Number(r.volume).toLocaleString()}</td><td class="num">${Number(r.open_interest).toLocaleString()}</td><td class="num">${esc(r.vol_oi_ratio)}x</td><td class="num"><b>${usd(r.est_premium_usd)}</b></td></tr>`).join('') + `</table></div>` : `<div class="empty">No UOA rows match filter.</div>`));
  }

  if (mode === 'ALL' || mode === 'CONGRESS') {
    const rows = f.congress.filter(matchRow);
    sections.push(`<div class="card-head"><span class="card-title">Congressional STOCK Act Purchases (${rows.length})</span></div>` +
      (rows.length ? `<div class="table-wrap"><table><tr><th>Ticker</th><th>Lawmaker</th><th>Chamber</th><th>Amount Range</th><th class="num">Midpoint</th><th>Tx Date</th><th>Disclosed</th><th class="num">Perf</th></tr>` +
      rows.map(r => `<tr><td><b>$${esc(r.ticker)}</b></td><td>${esc(r.member)}</td><td><span class="badge b-sky">${esc(r.chamber || '-')}</span></td><td class="mono">${esc(r.amount_range)}</td><td class="num">${usd(r.amount_mid_usd)}</td><td class="mono">${esc(r.tx_date)}</td><td class="mono">${esc(r.disclosure_date)}</td><td class="num">${r.perf_pct != null ? esc(r.perf_pct) + '%' : '-'}</td></tr>`).join('') + `</table></div>` : `<div class="empty">No Congress rows match filter.</div>`));
  }

  if (mode === 'ALL' || mode === 'INSIDER') {
    const rows = f.insiders.filter(matchRow);
    sections.push(`<div class="card-head"><span class="card-title">SEC Form 4 Open-Market Purchases (${rows.length})</span></div>` +
      (rows.length ? `<div class="table-wrap"><table><tr><th>Ticker</th><th>Insider</th><th>Role</th><th class="num">Shares</th><th class="num">Price</th><th class="num">Value</th><th>Filed</th></tr>` +
      rows.map(r => `<tr><td><b>$${esc(r.ticker)}</b></td><td>${esc(r.insider_name)}</td><td>${esc(r.role || '-')}</td><td class="num">${Number(r.shares).toLocaleString()}</td><td class="num">$${esc(r.price)}</td><td class="num"><b>${usd(r.value_usd)}</b></td><td class="mono">${esc(r.filing_date)}</td></tr>`).join('') + `</table></div>` : `<div class="empty">No Form 4 Code P rows match filter.</div>`));
  }

  if (mode === 'ALL' || mode === 'RVOL') {
    const rows = f.rvol.filter(matchRow);
    sections.push(`<div class="card-head"><span class="card-title">Stage 1 Volume Anomalies (${rows.length})</span></div>` +
      (rows.length ? `<div class="table-wrap"><table><tr><th>Ticker</th><th class="num">Close</th><th class="num">% Chg</th><th class="num">Volume</th><th class="num">20d Avg</th><th class="num">RVOL</th><th>Date</th></tr>` +
      rows.map(r => `<tr><td><b>$${esc(r.ticker)}</b></td><td class="num">$${esc(r.close_price)}</td><td class="num">${Number(r.pct_change) >= 0 ? '+' : ''}${esc(r.pct_change)}%</td><td class="num">${Number(r.volume).toLocaleString()}</td><td class="num">${Number(r.avg_vol_20d).toLocaleString()}</td><td class="num"><span class="badge b-amber">${esc(r.rvol)}x</span></td><td class="mono">${esc(r.trade_date)}</td></tr>`).join('') + `</table></div>` : `<div class="empty">No RVOL spike rows match filter.</div>`));
  }

  document.getElementById('feeds').innerHTML = html + sections.join('') + `</div>`;
}

function renderArbs() {
  const mode = state.arbFilter;
  const chips = ['ALL', 'TAKER_OK', 'MAKER_ONLY'].map(k =>
    `<button class="chip ${mode === k ? 'active' : ''}" onclick="state.arbFilter='${k}';renderArbs()">${k}</button>`
  ).join('');
  const rows = state.overview.pm_arbs.filter(a => (mode === 'ALL' || a.execution_mode === mode) && matchRow(a));

  document.getElementById('arbs').innerHTML = `<div class="card">
    <div class="card-head"><span class="card-title">Polymarket Orderbook Arbitrage</span><div class="filters">${chips}</div></div>
    ${rows.length ? `<div class="table-wrap"><table><tr><th>Type</th><th>Market</th><th class="num">Legs</th><th class="num">Gross / Net</th><th class="num">Net Edge</th><th class="num">Depth</th><th>Mode</th></tr>` +
      rows.map(a => `<tr><td><span class="badge b-sky">${esc(a.arb_type)}</span></td><td>${esc(a.title)}</td><td class="num">${esc(a.legs)}</td><td class="num">$${esc(a.gross_cost)} / $${esc(a.net_cost)}</td><td class="num"><b>${esc(a.net_edge_pct)}%</b></td><td class="num">${usd(a.max_usd_capacity)}</td><td><span class="badge ${a.execution_mode === 'TAKER_OK' ? 'b-green' : 'b-amber'}">${esc(a.execution_mode)}</span></td></tr>`).join('') +
      `</table></div>` : `<div class="empty">No Polymarket arbitrage opportunities stored. Run <code>whale scan --polymarket-only --dry-run</code>.</div>`}
  </div>`;
}

function renderWhales() {
  const mode = state.whaleFilter;
  const chips = ['ALL', 'SMART_WHALE', 'FRESH_WALLET', 'STANDARD'].map(k =>
    `<button class="chip ${mode === k ? 'active' : ''}" onclick="state.whaleFilter='${k}';renderWhales()">${k}</button>`
  ).join('');
  const rows = state.overview.pm_whales.filter(w => (mode === 'ALL' || w.wallet_tag === mode) && matchRow(w));

  document.getElementById('whales').innerHTML = `<div class="card">
    <div class="card-head"><span class="card-title">Polymarket Data API v2 Whale Fills</span><div class="filters">${chips}</div></div>
    ${rows.length ? `<div class="table-wrap"><table><tr><th>Tag</th><th>Wallet</th><th>Market</th><th>Side / Price</th><th class="num">Notional</th><th class="num">Wallet PnL</th></tr>` +
      rows.map(w => `<tr><td><span class="badge ${w.wallet_tag === 'SMART_WHALE' ? 'b-green' : w.wallet_tag === 'FRESH_WALLET' ? 'b-amber' : 'b-sky'}">${esc(w.wallet_tag)}</span></td><td><span class="mono">${esc((w.wallet || '').slice(0, 10))}...</span></td><td>${esc(w.title)} (${esc(w.outcome)})</td><td>${esc(w.side)} @ $${esc(w.price)}</td><td class="num"><b>${usd(w.notional_usd)}</b></td><td class="num">${usd(w.wallet_pnl_usd)}</td></tr>`).join('') +
      `</table></div>` : `<div class="empty">No Polymarket whale fills stored.</div>`}
  </div>`;
}

function renderKalshi() {
  const mode = state.kalshiFilter;
  const chips = ['ALL', 'BLOCK', 'WHALE'].map(k =>
    `<button class="chip ${mode === k ? 'active' : ''}" onclick="state.kalshiFilter='${k}';renderKalshi()">${k}</button>`
  ).join('');
  const rows = state.overview.kalshi_whales.filter(k => {
    const kind = k.is_block_trade ? 'BLOCK' : 'WHALE';
    return (mode === 'ALL' || kind === mode) && matchRow(k);
  });

  document.getElementById('kalshi').innerHTML = `<div class="card">
    <div class="card-head"><span class="card-title">Kalshi Institutional Block Prints &amp; Large Trades</span><div class="filters">${chips}</div></div>
    ${rows.length ? `<div class="table-wrap"><table><tr><th>Type</th><th>Ticker</th><th>Side / Price</th><th class="num">Contracts</th><th class="num">Notional</th><th>Timestamp</th></tr>` +
      rows.map(k => `<tr><td><span class="badge ${k.is_block_trade ? 'b-amber' : 'b-sky'}">${k.is_block_trade ? 'BLOCK' : 'WHALE'}</span></td><td><b>${esc(k.ticker)}</b></td><td>${esc(k.taker_side)} @ $${esc(k.price)}</td><td class="num">${Number(k.contracts).toLocaleString()}</td><td class="num"><b>${usd(k.notional_usd)}</b></td><td class="mono">${esc(k.trade_ts)}</td></tr>`).join('') +
      `</table></div>` : `<div class="empty">No Kalshi block or whale trades stored. Run <code>whale scan --kalshi-only --dry-run</code>.</div>`}
  </div>`;
}

function renderCross() {
  const arbs = state.overview.cross_arbs.filter(matchRow);
  const cands = state.overview.cross_candidates.filter(matchRow);
  document.getElementById('cross').innerHTML = `
    <div class="card">
      <div class="card-head"><span class="card-title">Verified Cross-Venue Pairs (Polymarket &times; Kalshi)</span></div>
      ${arbs.length ? `<div class="table-wrap"><table><tr><th>Mode</th><th>Label</th><th>Direction</th><th class="num">Poly / Kalshi YES</th><th class="num">Div (c)</th><th class="num">Net Edge</th><th class="num">Depth</th></tr>` +
        arbs.map(c => `<tr><td><span class="badge ${c.signal_mode === 'TAKER_ARB' ? 'b-green' : 'b-amber'}">${esc(c.signal_mode)}</span></td><td>${esc(c.label)}</td><td class="mono">${esc(c.direction)}</td><td class="num">$${esc(c.poly_yes_ask)} / $${esc(c.kalshi_yes_ask)}</td><td class="num">${esc(c.divergence_cents)}c</td><td class="num"><b>${esc(c.net_edge_pct)}%</b></td><td class="num">${usd(c.max_usd_capacity)}</td></tr>`).join('') +
        `</table></div>` : `<div class="empty">No verified cross-venue signals yet. Configure pairs in <code>data/cross_pairs.json</code>.</div>`}
    </div>
    <div class="card">
      <div class="card-head"><span class="card-title">Discovered Candidate Pairs (Verify Resolution Rules Before Adding)</span></div>
      ${cands.length ? `<div class="table-wrap"><table><tr><th class="num">Sim %</th><th>Kalshi Ticker</th><th>Kalshi Title</th><th>Poly Title</th><th>Action</th></tr>` +
        cands.map(x => {
          const stub = JSON.stringify({ label: x.kalshi_title, kalshi_ticker: x.kalshi_ticker, poly_slug: x.poly_slug, poly_fee_coeff: 0.05, invert_yes_no: false }, null, 2);
          return `<tr><td class="num"><b>${esc(x.similarity)}%</b></td><td class="mono">${esc(x.kalshi_ticker)}</td><td>${esc(x.kalshi_title)}</td><td>${esc(x.poly_title)}</td><td><button class="chip" onclick='copyText(${JSON.stringify(stub)})'>Copy JSON</button></td></tr>`;
        }).join('') +
        `</table></div>` : `<div class="empty">No candidate pairs discovered yet. Run <code>whale scan --cross-only --discover-pairs --dry-run</code>.</div>`}
    </div>
  `;
}

function renderSports() {
  const runs = (state.feeds.sports_backtests || []).filter(matchRow);
  document.getElementById('sports').innerHTML = `<div class="card">
    <div class="card-head"><span class="card-title">Polymarket Sports Swing-Hedge ("Green-Up") Backtests</span><span class="meta-time">1-min CLOB bars</span></div>
    ${runs.length ? `<div class="table-wrap"><table><tr><th>Sport</th><th class="num">Entry / Hedge</th><th class="num">Scanned</th><th class="num">Triggered</th><th class="num">Double-Touch %</th><th class="num">Maker PnL (0%)</th><th class="num">Taker PnL (5%)</th><th>Run Time</th></tr>` +
      runs.map(r => `<tr><td><span class="badge b-violet">${esc((r.sport || '').toUpperCase())}</span></td><td class="num">$${Number(r.entry_price).toFixed(2)} / $${Number(r.hedge_price).toFixed(2)}</td><td class="num">${esc(r.markets_scanned)}</td><td class="num">${esc(r.trades_triggered)}</td><td class="num"><b>${Number(r.double_touch_rate).toFixed(1)}%</b></td><td class="num"><b>${Number(r.maker_pnl) >= 0 ? '+' : ''}${usd(r.maker_pnl)}</b></td><td class="num">${Number(r.taker_pnl) >= 0 ? '+' : ''}${usd(r.taker_pnl)}</td><td class="mono">${esc(r.created_at)}</td></tr>`).join('') +
      `</table></div>` : `<div class="empty">No sports backtest runs yet. Run <code>whale backtest-sports --sport nba --max-markets 25</code>.</div>`}
  </div>`;
}

function renderAll() {
  renderKpis();
  renderOverview();
  renderStocks();
  renderFeeds();
  renderArbs();
  renderWhales();
  renderKalshi();
  renderCross();
  renderSports();
}

async function loadData() {
  try {
    const [ovRes, fdRes] = await Promise.all([fetch('/api/overview'), fetch('/api/feeds')]);
    state.overview = await ovRes.json();
    state.feeds = await fdRes.json();
    document.getElementById('lastUpdated').textContent = 'Updated ' + new Date().toLocaleTimeString();
    renderAll();
  } catch (err) {
    document.getElementById('lastUpdated').textContent = 'Refresh error';
  }
}

function setAutoRefresh() {
  if (state.timer) clearInterval(state.timer);
  const secs = Number(document.getElementById('refreshRate').value || 0);
  if (secs > 0) state.timer = setInterval(loadData, secs * 1000);
}

document.addEventListener('keydown', e => {
  if (e.key === '/' && document.activeElement.tagName !== 'INPUT') {
    e.preventDefault();
    document.getElementById('search').focus();
  }
});

loadData();
setAutoRefresh();
</script>
</body>
</html>"""
