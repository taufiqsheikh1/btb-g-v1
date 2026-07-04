/* main.js — BTB-G dashboard v2 */

// ── State ───────────────────────────────────────────────────────────────────
let mainChart       = null;
let _data           = null;
let _chartMode      = "history";
let _targetBal      = null;
let _fromMs         = null;
let _feedCollapsed  = false;
let _looperRunning  = false;
let _fetchingCtrl   = false;
let _fetchingOnce   = false;

const LS_TARGET   = "btbg_target_balance";
const LS_FROM_MS  = "btbg_from_ms";
const LS_FEED     = "btbg_feed_collapsed";

function savePrefs() {
  try {
    if (_targetBal != null) localStorage.setItem(LS_TARGET, String(_targetBal));
    if (_fromMs    != null) localStorage.setItem(LS_FROM_MS, String(_fromMs));
    localStorage.setItem(LS_FEED, _feedCollapsed ? "1" : "0");
  } catch(e) {}
}
function loadPrefs() {
  try {
    const t = localStorage.getItem(LS_TARGET);
    const f = localStorage.getItem(LS_FROM_MS);
    const c = localStorage.getItem(LS_FEED);
    if (t) _targetBal = parseFloat(t);
    if (f) _fromMs    = parseInt(f, 10);
    if (c) _feedCollapsed = (c === "1");
  } catch(e) {}
}

// ── Plugin registration ─────────────────────────────────────────────────────
window.addEventListener("load", () => {
  try { if (window.ChartZoom) Chart.register(window.ChartZoom); } catch(e) {}
});

// ── Formatting helpers ──────────────────────────────────────────────────────
function fmtP(n, dec) {
  if (n == null) return "—";
  const v = parseFloat(n);
  return (v >= 0 ? "+" : "") + v.toFixed(dec || 2);
}
function fmtN(n, dec) { if (n == null) return "—"; return parseFloat(n).toFixed(dec || 2); }
function fmtPct(val) {
  if (val == null) return "—";
  const v = parseFloat(val);
  return (v >= 0 ? "+" : "") + v.toFixed(2) + "%";
}
function r4(n) { return Math.round(n * 10000) / 10000; }

function setColor(el, val, cls) {
  el.classList.remove("is-pos", "is-neg", "is-amb");
  if (val == null) return;
  const c = cls || (parseFloat(val) >= 0 ? "is-pos" : "is-neg");
  el.classList.add(c);
}

// ── Chart mode toggle ───────────────────────────────────────────────────────
function switchChart(mode) {
  _chartMode = mode;
  document.getElementById("btn-history").classList.toggle("active", mode === "history");
  document.getElementById("btn-projection").classList.toggle("active", mode === "projection");
  const projOnly = ["proj-controls", "proj-header", "proj-legend"];
  projOnly.forEach(id => {
    document.getElementById(id).style.display = mode === "projection" ? "" : "none";
  });
  if (_data) redrawChart();
}

// ── Target editor ───────────────────────────────────────────────────────────
function openTargetEditor() {
  document.getElementById("target-edit-btn").style.display = "none";
  document.getElementById("target-input-wrap").style.display = "flex";
  const inp = document.getElementById("target-input");
  inp.value = _targetBal != null ? _targetBal.toFixed(2) : "";
  inp.focus();
}
function closeTargetEditor() {
  document.getElementById("target-input-wrap").style.display = "none";
  document.getElementById("target-edit-btn").style.display = "";
}
function applyTarget() {
  const val = parseFloat(document.getElementById("target-input").value);
  closeTargetEditor();
  if (!val || val <= 0 || !_data) return;
  _targetBal = val;
  savePrefs();
  updateProjectionUI();
  if (_chartMode === "projection") redrawChart();
}
document.addEventListener("keydown", e => {
  if (e.key !== "Enter") return;
  if (document.getElementById("target-input-wrap")?.style.display !== "none")
    applyTarget();
  if (document.getElementById("date-input-wrap")?.style.display !== "none")
    applyDate();
});

// ── Projection helpers ─────────────────────────────────────────────────────
function buildProjection(walletBalance, avgDailyGain, targetBalance) {
  if (!avgDailyGain || avgDailyGain <= 0 || !walletBalance || !targetBalance) return [];
  const rate     = avgDailyGain / 100;
  const msPerDay = 86400 * 1000;
  const nowMs    = Date.now();
  const maxDays  = 3650;
  let bal = walletBalance, day = 0;
  const pts = [];
  while (bal < targetBalance && day <= maxDays) {
    pts.push({ ts: nowMs + day * msPerDay, balance: r4(bal) });
    bal = bal * (1 + rate);
    day++;
  }
  if (bal >= targetBalance)
    pts.push({ ts: nowMs + day * msPerDay, balance: r4(targetBalance) });
  return pts;
}

function calcCountdown(proj, targetBalance) {
  if (!proj || proj.length < 2) return { days: null, dateStr: null };
  const last = proj[proj.length - 1];
  if (last.balance < targetBalance) return { days: null, dateStr: null };
  return {
    days: proj.length - 1,
    dateStr: new Date(last.ts).toLocaleDateString("en-GB", {
      month: "short", day: "numeric", year: "numeric"
    })
  };
}

function updateProjectionUI() {
  if (!_data) return;
  const target = _targetBal ?? _data.target_balance;
  if (target != null) {
    document.getElementById("target-display").textContent = "Target $" + target.toFixed(2);
  }

  const hasData = _data.wallet_balance && _data.avg_daily_gain && _data.avg_daily_gain > 0;
  if (!hasData) {
    document.getElementById("days-to-target").textContent = "—";
    document.getElementById("target-date").textContent = "needs data";
    return;
  }

  const proj = buildProjection(_data.wallet_balance, _data.avg_daily_gain, target || (_data.wallet_balance * 10));
  const { days, dateStr } = calcCountdown(proj, target || (_data.wallet_balance * 10));
  document.getElementById("days-to-target").textContent = days != null ? days : "—";
  document.getElementById("target-date").textContent = dateStr ? "→ " + dateStr : "";
}

// ── Crosshair plugin ────────────────────────────────────────────────────────
const crosshairPlugin = {
  id: "crosshair",
  afterDraw(chart) {
    if (chart._xhair == null) return;
    const { ctx, chartArea: { top, bottom } } = chart;
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(chart._xhair, top);
    ctx.lineTo(chart._xhair, bottom);
    ctx.strokeStyle = "rgba(228,228,231,0.1)";
    ctx.lineWidth = 1; ctx.setLineDash([3, 4]);
    ctx.stroke(); ctx.restore();
  }
};

// ── Shared chart config ─────────────────────────────────────────────────────
function makeTimeScale(minMs, maxMs) {
  return {
    type: "time",
    min: minMs, max: maxMs,
    time: {
      displayFormats: {
        hour: "MMM d HH:mm", day: "MMM d",
        week: "MMM d", month: "MMM yyyy",
      }
    },
    ticks: {
      color: "#52525b",
      font: { family: "JetBrains Mono", size: 8 },
      maxTicksLimit: 6, maxRotation: 0, autoSkip: true,
    },
    grid: { display: false },
    border: { display: false },
  };
}

function makeYScale(label) {
  return {
    display: true, position: "right",
    grid: { color: "#1e1e22" },
    border: { display: false },
    ticks: {
      color: "#52525b",
      font: { family: "JetBrains Mono", size: 9 },
      maxTicksLimit: 5,
      callback: v => "$" + v.toFixed(2),
    }
  };
}

function makeZoomCfg(minMs, maxMs) {
  return {
    pan:  { enabled: true, mode: "x" },
    zoom: { wheel: { enabled: true }, pinch: { enabled: true }, mode: "x" },
    limits: { x: { min: minMs, max: maxMs, minRange: 86400000 * 2 } }
  };
}

function makeTooltip(formatY) {
  return {
    backgroundColor: "#111113",
    borderColor: "#1e1e22", borderWidth: 1,
    bodyColor: "#e4e4e7", titleColor: "#52525b",
    bodyFont: { family: "JetBrains Mono", size: 10 },
    titleFont: { family: "JetBrains Mono", size: 9 },
    padding: 10, displayColors: false,
    callbacks: {
      title: items => {
        if (!items[0]) return "";
        const ms = items[0].parsed.x;
        return new Date(ms).toLocaleDateString("en-GB", {
          month: "short", day: "numeric",
          hour: "2-digit", minute: "2-digit", hour12: false
        });
      },
      label: item => formatY(item),
    }
  };
}

// ── Chart drawing ───────────────────────────────────────────────────────────
function redrawChart() {
  const ctx = document.getElementById("main-chart").getContext("2d");
  if (mainChart) { mainChart.destroy(); mainChart = null; }
  if (!_data) return;

  const zoomAvail = !!(window.ChartZoom ||
    (Chart.registry && Chart.registry.plugins.get("zoom")));

  if (_chartMode === "history") {
    drawHistoryChart(ctx, zoomAvail);
  } else {
    drawProjectionChart(ctx, zoomAvail);
  }
}

function drawHistoryChart(ctx, zoomAvail) {
  const curve = _data.wallet_curve;
  if (!curve || curve.length === 0) return;

  const pts   = curve.map(p => ({ x: p.ts, y: r4(p.balance) }));
  const minMs = pts[0].x;
  const maxMs = pts[pts.length - 1].x;

  mainChart = new Chart(ctx, {
    type: "line",
    plugins: [crosshairPlugin],
    data: { datasets: [{
      label: "Balance",
      data: pts,
      borderColor: "#22c55e", borderWidth: 1.5,
      pointRadius: 0, pointHoverRadius: 4,
      pointHoverBackgroundColor: "#22c55e",
      pointHoverBorderColor: "#09090b", pointHoverBorderWidth: 2,
      tension: 0, fill: false,
    }]},
    options: {
      responsive: true, maintainAspectRatio: false,
      animation: { duration: 1000, easing: "easeOutQuart" },
      interaction: { mode: "index", intersect: false },
      onHover(e, _, chart) {
        chart._xhair = e.native?.offsetX ?? null; chart.draw();
      },
      plugins: {
        legend: { display: false },
        tooltip: makeTooltip(item => "$" + item.parsed.y.toFixed(4)),
        ...(zoomAvail ? { zoom: makeZoomCfg(minMs, maxMs) } : {})
      },
      scales: {
        x: makeTimeScale(minMs, maxMs),
        y: makeYScale()
      }
    }
  });
}

function drawProjectionChart(ctx, zoomAvail) {
  const curve = _data.wallet_curve;
  if (!curve || curve.length === 0) return;

  const wb = _data.wallet_balance;
  if (!wb || !_data.avg_daily_gain || _data.avg_daily_gain <= 0) return;

  const actualPts = curve.map(p => ({ x: p.ts, y: r4(p.balance) }));

  const target = _targetBal ?? _data.target_balance ?? (wb * 10);
  const proj   = buildProjection(wb, _data.avg_daily_gain, target);
  const projPts = proj.map(p => ({ x: p.ts, y: p.balance }));

  const xStart = actualPts[0]?.x ?? Date.now();
  const xEnd   = projPts.length > 0
    ? projPts[projPts.length - 1].x
    : Date.now() + 86400000 * 30;
  const targetPts = target != null
    ? [{ x: xStart, y: target }, { x: xEnd, y: target }]
    : [];

  mainChart = new Chart(ctx, {
    type: "line",
    plugins: [crosshairPlugin],
    data: { datasets: [
      {
        label: "Actual",
        data: actualPts,
        borderColor: "#22c55e", borderWidth: 1.5,
        pointRadius: 0, pointHoverRadius: 4,
        pointHoverBackgroundColor: "#22c55e",
        pointHoverBorderColor: "#09090b", pointHoverBorderWidth: 2,
        tension: 0, fill: false,
      },
      {
        label: "Projected",
        data: projPts,
        borderColor: "rgba(34,197,94,0.3)", borderWidth: 1.5,
        borderDash: [5, 4],
        pointRadius: 0, pointHoverRadius: 4,
        pointHoverBackgroundColor: "rgba(34,197,94,0.5)",
        pointHoverBorderColor: "#09090b", pointHoverBorderWidth: 2,
        tension: 0.4, fill: false,
      },
      ...(targetPts.length ? [{
        label: "Target",
        data: targetPts,
        borderColor: "rgba(255,71,87,0.35)", borderWidth: 1,
        borderDash: [2, 6],
        pointRadius: 0, tension: 0, fill: false,
      }] : []),
    ]},
    options: {
      responsive: true, maintainAspectRatio: false,
      animation: { duration: 1000, easing: "easeOutQuart" },
      interaction: { mode: "index", intersect: false },
      onHover(e, _, chart) {
        chart._xhair = e.native?.offsetX ?? null; chart.draw();
      },
      plugins: {
        legend: { display: false },
        tooltip: makeTooltip(item => {
          if (item.dataset.label === "Target") return null;
          return "$" + item.parsed.y.toFixed(4) + (item.dataset.label === "Projected" ? " (proj)" : "");
        }),
        ...(zoomAvail ? { zoom: makeZoomCfg(xStart, xEnd) } : {})
      },
      scales: {
        x: makeTimeScale(xStart, xEnd),
        y: makeYScale(),
      }
    }
  });
}

// ── Render all sections ─────────────────────────────────────────────────────
function render(d, animate) {
  _data = d;

  // Empty banner
  const banner = document.getElementById("empty-banner");
  if (d.empty_range) {
    banner.style.display = "flex";
    banner.innerHTML = d.db_start_ms
      ? "No data in this range."
      : "No trade data yet — run the bot first.";
  } else {
    banner.style.display = "none";
  }

  // Default target
  if (_targetBal == null && d.target_balance != null)
    _targetBal = r4(d.target_balance);

  // Hero strip
  const balEl = document.getElementById("hero-balance");
  balEl.textContent = d.wallet_balance != null ? "$" + fmtN(d.wallet_balance) : "—";

  const cumEl = document.getElementById("hero-cum-pnl");
  if (d.cum_realised_pnl != null) {
    cumEl.textContent = fmtP(d.cum_realised_pnl);
    setColor(cumEl, d.cum_realised_pnl);
  } else {
    cumEl.textContent = "—";
  }

  const driftEl = document.getElementById("hero-drift");
  if (d.drift != null) {
    driftEl.textContent = "drift " + fmtP(d.drift, 4);
    driftEl.style.color = Math.abs(d.drift) > 0.01 ? "var(--amber)" : "";
  } else {
    driftEl.textContent = "";
    driftEl.style.color = "";
  }

  const cs = d.cycle_stats || {};
  document.getElementById("hero-cycles").textContent = cs.today_cycles || 0;
  document.getElementById("hero-cycles-total").textContent = (cs.total_cycles || 0) + " all-time";

  const ycEl = document.getElementById("hero-yield-cycle");
  ycEl.textContent = fmtP(cs.avg_yield_per_cycle, 4);
  setColor(ycEl, cs.avg_yield_per_cycle);

  document.getElementById("hero-gridient-pct").textContent =
    "gridient " + (cs.gridient_pct || 0) + "%";

  const g24El = document.getElementById("hero-24h");
  g24El.textContent = d.wallet_balance != null ? (d.growth_24h != null ? fmtPct(d.growth_24h) + " 24h" : "—") : "";

  // Projection UI
  document.getElementById("avg-daily-gain").textContent = fmtPct(d.avg_daily_gain);
  setColor(document.getElementById("avg-daily-gain"), d.avg_daily_gain);
  updateProjectionUI();

  // Chart visibility
  const projOnly = ["proj-controls", "proj-header", "proj-legend"];
  projOnly.forEach(id => {
    document.getElementById(id).style.display =
      _chartMode === "projection" ? "" : "none";
  });
  redrawChart();

  // Yield bar
  document.getElementById("yb-cycles").textContent = cs.total_cycles || 0;
  document.getElementById("yb-cycles-sub").textContent = (cs.tp_hit || 0) + " TP hit";

  const yyEl = document.getElementById("yb-yield");
  yyEl.textContent = fmtP(cs.total_yield, 4);
  setColor(yyEl, cs.total_yield);
  document.getElementById("yb-yield-sub").textContent = "total";

  document.getElementById("yb-gridient").textContent = (cs.gridient_cycles || 0);
  document.getElementById("yb-gridient-sub").textContent = (cs.gridient_pct || 0) + "%";
  setColor(document.getElementById("yb-gridient"), cs.gridient_pct, cs.gridient_pct > 30 ? "is-amb" : "");

  const stopsEl = document.getElementById("yb-stops");
  stopsEl.textContent = cs.cycle_stops || 0;
  const stopsSub = document.getElementById("yb-stops-sub");
  if (cs.cycle_stops > 0) {
    setColor(stopsEl, -1);
    stopsSub.textContent = cs.last_stop_date ? "last " + cs.last_stop_date : "";
  } else {
    stopsEl.classList.remove("is-neg");
    stopsEl.classList.add("is-pos");
    stopsSub.textContent = "✓ none";
  }

  const driftYb = document.getElementById("yb-drift");
  if (d.drift != null) {
    driftYb.textContent = fmtP(d.drift, 4);
    setColor(driftYb, d.drift, Math.abs(d.drift) > 0.01 ? "is-amb" : "is-pos");
  } else {
    driftYb.textContent = "—";
  }
  document.getElementById("yb-drift-sub").textContent = "PnL gap";

  // Footer
  document.getElementById("footer-right").textContent = "Updated " + d.last_updated + " — " + (d.trades_total || 0) + " trades";

  // Date filter tag
  const dateTag = document.getElementById("date-tag");
  if (_fromMs && d.history_from) {
    dateTag.style.display = "";
    document.getElementById("history-from-str").textContent = d.history_from;
  } else {
    dateTag.style.display = "none";
  }
}

// ── Activity feed (from bot status) ─────────────────────────────────────────
function renderFeed(lastTicks) {
  const feed = document.getElementById("feed-body");
  feed.innerHTML = "";

  if (!lastTicks || lastTicks.length === 0) {
    feed.innerHTML = '<div class="feed-empty">No ticks yet</div>';
    return;
  }

  for (let i = lastTicks.length - 1; i >= 0; i--) {
    const tk = lastTicks[i];
    const item = document.createElement("div");
    item.className = "feed-item";

    let cls = "";
    const act = tk.action || "";
    if (act.indexOf("TRADE") >= 0) cls = "feed-tr";
    else if (act.indexOf("TP") >= 0) cls = "feed-tp";
    else if (act.indexOf("STOP") >= 0 || act.indexOf("ERROR") >= 0) cls = "feed-er";
    else if (act.indexOf("COOLDOWN") >= 0) cls = "feed-co";
    else if (act.indexOf("SKIP") >= 0) cls = "feed-sk";
    else if (act.indexOf("PM") >= 0) cls = "feed-pm";
    else cls = "feed-ok";
    if (cls) item.classList.add(cls);

    let html = '<span class="feed-time">' + (tk.time || "") + '</span>';
    html += '<span class="feed-act">' + act + '</span>';
    html += '<span class="feed-det">' + (tk.details || "") + '</span>';
    item.innerHTML = html;
    feed.appendChild(item);
  }
}

// ── Position banner ─────────────────────────────────────────────────────────
function renderPosition(pos, posDetails) {
  const banner = document.getElementById("pos-banner");
  if (!posDetails) {
    banner.style.display = "none";
    return;
  }
  banner.style.display = "flex";

  const pd = posDetails;
  const isLong = pd.side === "Buy" || pd.side === "Long";

  const badge = document.getElementById("pos-side-badge");
  badge.textContent = isLong ? "LONG" : "SHORT";
  badge.className = "pos-side-badge " + (isLong ? "long" : "short");

  document.getElementById("pos-name").textContent = pd.symbol || "—";
  document.getElementById("pos-entry").textContent = "$" + fmtN(pd.entry_price);
  document.getElementById("pos-mark").textContent = "$" + fmtN(pd.mark_price);

  const uplEl = document.getElementById("pos-upl");
  uplEl.textContent = fmtP(pd.unrealized_pnl, 4);
  setColor(uplEl, pd.unrealized_pnl);

  document.getElementById("pos-grid").textContent = pd.leverage + "x";
  document.getElementById("pos-risk").textContent = pd.liq_price ? "liq $" + fmtN(pd.liq_price) : "";
}

// ── Header controls render ──────────────────────────────────────────────────
function renderHeader(d) {
  _looperRunning = d.looper_running;

  const dot = document.getElementById("hd-dot");
  const status = document.getElementById("hd-status");
  const info = document.getElementById("hd-info");
  const btn = document.getElementById("ctrl-toggle");

  dot.classList.remove("run", "stop", "cool");
  if (d.cooldown_active) {
    dot.classList.add("cool");
    status.textContent = "Cooldown";
  } else if (d.looper_running) {
    dot.classList.add("run");
    status.textContent = "Running";
  } else {
    dot.classList.add("stop");
    status.textContent = "Stopped";
  }

  const parts = [];
  if (d.btc_regime) parts.push(d.btc_regime);
  parts.push("Tick #" + ((d.today && d.today.tick_count) || 0));
  info.textContent = parts.join(" · ") || "—";

  btn.classList.remove("ctrl-btn-start", "ctrl-btn-stop");
  if (d.looper_running) {
    btn.classList.add("ctrl-btn-stop");
    btn.textContent = "Stop";
  } else {
    btn.classList.add("ctrl-btn-start");
    btn.textContent = "Start";
  }
}

// ── Looper control ──────────────────────────────────────────────────────────
async function toggleLooper() {
  if (_fetchingCtrl) return;
  _fetchingCtrl = true;
  const btn = document.getElementById("ctrl-toggle");
  btn.disabled = true;
  btn.textContent = "…";
  try {
    if (_looperRunning) {
      await fetch("/api/looper/stop",  { method: "POST" });
    } else {
      await fetch("/api/looper/start", { method: "POST" });
    }
  } catch (_) {}
  await new Promise(r => setTimeout(r, 1200));
  await fetchControlStatus();
  btn.disabled = false;
  _fetchingCtrl = false;
}

async function runOnce() {
  if (_fetchingOnce) return;
  _fetchingOnce = true;
  const btn = document.getElementById("ctrl-once");
  btn.disabled = true;
  try {
    await fetch("/api/pipeline/once", { method: "POST" });
  } catch (_) {}
  await new Promise(r => setTimeout(r, 800));
  await fetchControlStatus();
  btn.disabled = false;
  _fetchingOnce = false;
}

// ── Fetch helpers ───────────────────────────────────────────────────────────
async function fetchRefresh(animate, force) {
  try {
    let url = "/api/refresh";
    const params = [];
    if (_fromMs != null) params.push("from_ms=" + _fromMs);
    if (force) params.push("force=1");
    if (params.length) url += "?" + params.join("&");
    const r = await fetch(url, { method: "POST" });
    const d = await r.json();
    render(d, animate !== false);
  } catch (e) {
    console.error("Refresh fetch error:", e);
  }
}

async function fetchControlStatus() {
  try {
    const r = await fetch("/api/bot/status");
    const d = await r.json();
    renderHeader(d);
    renderPosition(d.position, d.position_details);
    renderFeed(d.last_ticks);
  } catch (e) {
    console.error("Status fetch error:", e);
  }
}

// ── Date filter ────────────────────────────────────────────────────────────
function msToDateVal(ms) {
  const d = new Date(ms);
  return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
}

function openDateEditor() {
  document.getElementById("date-edit-btn").style.display = "none";
  document.getElementById("date-input-wrap").style.display = "flex";
  const inp = document.getElementById("date-input");
  if (_data && _data.db_start_ms) {
    inp.min = msToDateVal(_data.db_start_ms);
    inp.max = msToDateVal(Date.now());
  }
  if (_fromMs) inp.value = msToDateVal(_fromMs);
  else if (_data && _data.db_start_ms) inp.value = msToDateVal(_data.db_start_ms);
  inp.focus();
}

function closeDateEditor() {
  document.getElementById("date-input-wrap").style.display = "none";
  document.getElementById("date-edit-btn").style.display = "";
}

function applyDate() {
  const val = document.getElementById("date-input").value;
  closeDateEditor();
  if (!val) return;
  const [y, m, d] = val.split("-").map(Number);
  const ms = Date.UTC(y, m - 1, d);
  if (isNaN(ms)) return;
  const min = _data?.db_start_ms ?? 0;
  _fromMs = Math.max(min, Math.min(ms, Date.now()));
  savePrefs();
  fetchRefresh(false, true);
}

function resetDate() {
  _fromMs = null;
  savePrefs();
  fetchRefresh(false, true);
}

// ── Feed toggle ────────────────────────────────────────────────────────────
function toggleFeed() {
  _feedCollapsed = !_feedCollapsed;
  applyFeedState();
  savePrefs();
}

function applyFeedState() {
  const feed  = document.getElementById("feed-body");
  const hint  = document.getElementById("feed-expand-hint");
  const arrow = document.getElementById("feed-arrow");
  if (_feedCollapsed) {
    feed.style.display = "none";
    hint.style.display = "flex";
    if (arrow) arrow.textContent = "▸";
  } else {
    feed.style.display = "";
    hint.style.display = "none";
    if (arrow) arrow.textContent = "▾";
  }
}

// ── Boot ────────────────────────────────────────────────────────────────────
loadPrefs();

["proj-controls", "proj-header", "proj-legend"].forEach(id => {
  document.getElementById(id).style.display = "none";
});

applyFeedState();
fetchRefresh(true, true);
fetchControlStatus();

function watchPing() {
  fetch("/api/watch/ping", { method: "POST" }).catch(() => {});
}

setInterval(watchPing,     30000);
setInterval(fetchRefresh,  30000);
setInterval(fetchControlStatus, 10000);