/* main.js — BTB-G dashboard */

// ── State ─────────────────────────────────────────────────────────────────────
let mainChart    = null;
let _data        = null;          // full API response cache
let _chartMode   = "history";     // "history" | "projection"
let _targetBal   = null;          // current target balance (dollars)
let _fromMs      = null;          // current history start filter (unix ms)

// ── Persistence (localStorage) ───────────────────────────────────────────────
const LS_TARGET  = "btbg_target_balance";
const LS_FROM_MS = "btbg_from_ms";

function savePrefs() {
  try {
    if (_targetBal != null) localStorage.setItem(LS_TARGET,  String(_targetBal));
    if (_fromMs    != null) localStorage.setItem(LS_FROM_MS, String(_fromMs));
  } catch(e) {}
}

function loadPrefs() {
  try {
    const t = localStorage.getItem(LS_TARGET);
    const f = localStorage.getItem(LS_FROM_MS);
    if (t) _targetBal = parseFloat(t);
    if (f) _fromMs    = parseInt(f, 10);
  } catch(e) {}
}

// ── Plugin registration ───────────────────────────────────────────────────────
window.addEventListener("load", () => {
  try { if (window.ChartZoom) Chart.register(window.ChartZoom); } catch(e) {}
});

// ── Helpers ───────────────────────────────────────────────────────────────────
function fmt(val, dec = 4) {
  if (val == null) return "—";
  const n = parseFloat(val);
  return (n >= 0 ? "+" : "") + n.toFixed(dec);
}
function fmtPct(val) {
  if (val == null) return "—";
  const n = parseFloat(val);
  return (n >= 0 ? "+" : "") + n.toFixed(2) + "%";
}
function setColor(el, val) {
  el.classList.remove("positive", "negative");
  if (val == null) return;
  el.classList.add(parseFloat(val) >= 0 ? "positive" : "negative");
}
function countUp(el, target, dec, dur = 900, prefix = "") {
  const t0 = performance.now(), abs = Math.abs(target), neg = target < 0;
  function step(now) {
    const p = Math.min((now - t0) / dur, 1);
    const e = 1 - Math.pow(2, -10 * p);
    el.textContent = (neg ? "-" : prefix) + (abs * e).toFixed(dec);
    if (p < 1) requestAnimationFrame(step);
    else el.textContent = (neg ? "-" : prefix) + abs.toFixed(dec);
  }
  requestAnimationFrame(step);
}
function r4(n) { return Math.round(n * 10000) / 10000; }

function msToDateValue(ms) {
  // Returns "YYYY-MM-DD" for date input value
  const d = new Date(ms);
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

// ── Chart mode toggle ─────────────────────────────────────────────────────────
function switchChart(mode) {
  _chartMode = mode;
  document.getElementById("btn-history").classList.toggle("active",    mode === "history");
  document.getElementById("btn-projection").classList.toggle("active", mode === "projection");

  const projOnly = ["proj-controls", "proj-header", "proj-legend"];
  projOnly.forEach(id => {
    document.getElementById(id).style.display =
      mode === "projection" ? "" : "none";
  });

  if (_data) redrawChart();
}

// ── Date editor ───────────────────────────────────────────────────────────────
function openDateEditor() {
  const wrap = document.getElementById("date-input-wrap");
  const inp  = document.getElementById("date-input");
  // Pre-fill with current from date
  if (_fromMs) inp.value = msToDateValue(_fromMs);
  else if (_data?.db_start_ms) inp.value = msToDateValue(_data.db_start_ms);
  document.getElementById("date-edit-btn").style.display = "none";
  wrap.style.display = "flex";
  inp.focus();
}
function closeDateEditor() {
  document.getElementById("date-input-wrap").style.display = "none";
  document.getElementById("date-edit-btn").style.display   = "";
}
function applyDate() {
  const val = document.getElementById("date-input").value;
  closeDateEditor();
  if (!val) return;
  // Convert local date string to UTC midnight ms
  const [y, m, d] = val.split("-").map(Number);
  const ms = Date.UTC(y, m - 1, d);
  if (isNaN(ms)) return;
  // Clamp to db range
  const min = _data?.db_start_ms ?? 0;
  const max = Date.now();
  _fromMs = Math.max(min, Math.min(ms, max));
  savePrefs();
  fetchStats();
}

// ── Target editor ─────────────────────────────────────────────────────────────
function openTargetEditor() {
  document.getElementById("target-edit-btn").style.display   = "none";
  document.getElementById("target-input-wrap").style.display = "flex";
  const inp = document.getElementById("target-input");
  inp.value = _targetBal != null ? _targetBal.toFixed(2) : "";
  inp.focus();
}
function closeTargetEditor() {
  document.getElementById("target-input-wrap").style.display = "none";
  document.getElementById("target-edit-btn").style.display   = "";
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

// Enter key handling
document.addEventListener("keydown", e => {
  if (e.key !== "Enter") return;
  if (document.getElementById("target-input-wrap")?.style.display !== "none")
    applyTarget();
  if (document.getElementById("date-input-wrap")?.style.display !== "none")
    applyDate();
});

// ── Build projection from cached data ─────────────────────────────────────────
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
    days:    proj.length - 1,
    dateStr: new Date(last.ts).toLocaleDateString("en-GB", {
      month: "short", day: "numeric", year: "numeric"
    })
  };
}

// ── Update projection UI (countdown + target display) ─────────────────────────
function updateProjectionUI() {
  if (!_data) return;
  const target = _targetBal ?? _data.starting_balance * 10;
  if (target != null)
    document.getElementById("target-display").textContent =
      "Target $" + target.toFixed(2);

  const proj = buildProjection(_data.wallet_balance, _data.avg_daily_gain, target);
  const { days, dateStr } = calcCountdown(proj, target);

  const daysEl = document.getElementById("days-to-target");
  const dateEl = document.getElementById("target-date");
  daysEl.textContent = days != null ? days : "—";
  dateEl.textContent = dateStr ? "→ " + dateStr : "";
}

// ── Crosshair plugin ──────────────────────────────────────────────────────────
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

// ── Draw chart ────────────────────────────────────────────────────────────────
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

function makeTimeScale(minMs, maxMs) {
  return {
    type: "time",
    min:  minMs,
    max:  maxMs,
    time: {
      displayFormats: {
        hour:  "MMM d HH:mm",
        day:   "MMM d",
        week:  "MMM d",
        month: "MMM yyyy",
      }
    },
    ticks: {
      color: "#52525b",
      font:  { family: "JetBrains Mono", size: 8 },
      maxTicksLimit: 6, maxRotation: 0, autoSkip: true,
    },
    grid:   { display: false },
    border: { display: false },
  };
}

function makeYScale() {
  return {
    display: true, position: "right",
    grid:   { color: "#1e1e22" },
    border: { display: false },
    ticks: {
      color: "#52525b",
      font:  { family: "JetBrains Mono", size: 9 },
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
    bodyColor: "#e4e4e7",   titleColor: "#52525b",
    bodyFont:  { family: "JetBrains Mono", size: 10 },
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

// History chart — jagged equity curve, y = cumulative PnL
function drawHistoryChart(ctx, zoomAvail) {
  const eq = _data.equity_curve;
  if (!eq || eq.length === 0) return;

  const pts   = eq.map(p => ({ x: p.ts, y: r4(p.pnl) }));
  const minMs = pts[0].x;
  const maxMs = pts[pts.length - 1].x;
  const last  = pts[pts.length - 1].y;
  const color = last >= 0 ? "#e8ff47" : "#ff4757";

  mainChart = new Chart(ctx, {
    type: "line",
    plugins: [crosshairPlugin],
    data: { datasets: [{
      label: "PnL",
      data: pts,
      borderColor: color, borderWidth: 1.5,
      pointRadius: 0, pointHoverRadius: 4,
      pointHoverBackgroundColor: color,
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
        tooltip: makeTooltip(item =>
          (item.parsed.y >= 0 ? "+" : "") + item.parsed.y.toFixed(4) + " USDT"
        ),
        ...(zoomAvail ? { zoom: makeZoomCfg(minMs, maxMs) } : {})
      },
      scales: {
        x: makeTimeScale(minMs, maxMs),
        y: {
          display: true, position: "right",
          grid: { color: "#1e1e22" }, border: { display: false },
          ticks: {
            color: "#52525b",
            font:  { family: "JetBrains Mono", size: 9 },
            maxTicksLimit: 5,
            callback: v => (v >= 0 ? "+" : "") + v.toFixed(2),
          }
        }
      }
    }
  });
}

// Projection chart — actual balance + projected balance
function drawProjectionChart(ctx, zoomAvail) {
  const eq = _data.equity_curve;
  if (!eq || eq.length === 0) return;

  const sb = _data.starting_balance;
  const wb = _data.wallet_balance;

  // Actual: convert cumulative PnL → absolute balance
  const actualPts = eq.map(p => ({ x: p.ts, y: sb != null ? r4(sb + p.pnl) : r4(p.pnl) }));

  // Projection: recompute with current target
  const target = _targetBal ?? (sb != null ? r4(sb * 10) : null);
  const proj   = buildProjection(wb, _data.avg_daily_gain, target);
  const projPts = proj.map(p => ({ x: p.ts, y: p.balance }));

  // Target horizontal line — spans full x range
  const xStart = actualPts[0]?.x ?? Date.now();
  const xEnd   = projPts.length > 0
    ? projPts[projPts.length - 1].x
    : Date.now() + 86400000 * 30;
  const targetPts = target != null
    ? [{ x: xStart, y: target }, { x: xEnd, y: target }]
    : [];

  // Pan limits: first actual → last projected
  const minMs = xStart;
  const maxMs = xEnd;

  mainChart = new Chart(ctx, {
    type: "line",
    plugins: [crosshairPlugin],
    data: { datasets: [
      // Actual — solid, jagged
      {
        label: "Actual",
        data:  actualPts,
        borderColor: "#e8ff47", borderWidth: 1.5,
        pointRadius: 0, pointHoverRadius: 4,
        pointHoverBackgroundColor: "#e8ff47",
        pointHoverBorderColor: "#09090b", pointHoverBorderWidth: 2,
        tension: 0, fill: false,
      },
      // Projected — dim dashed, smooth
      {
        label: "Projected",
        data:  projPts,
        borderColor: "rgba(232,255,71,0.3)", borderWidth: 1.5,
        borderDash: [5, 4],
        pointRadius: 0, pointHoverRadius: 4,
        pointHoverBackgroundColor: "rgba(232,255,71,0.5)",
        pointHoverBorderColor: "#09090b", pointHoverBorderWidth: 2,
        tension: 0.4, fill: false,
      },
      // Target line
      ...(targetPts.length ? [{
        label: "Target",
        data:  targetPts,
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
          const tag = item.dataset.label === "Projected" ? " (proj)" : "";
          return "$" + item.parsed.y.toFixed(4) + tag;
        }),
        ...(zoomAvail ? { zoom: makeZoomCfg(minMs, maxMs) } : {})
      },
      scales: {
        x: makeTimeScale(minMs, maxMs),
        y: makeYScale(),
      }
    }
  });
}

// ── Render all stats ──────────────────────────────────────────────────────────
function render(d, animate = true) {
  _data = d;

  // Empty-range banner
  const banner = document.getElementById("empty-banner");
  if (d.empty_range) {
    const hasTrades = d.db_start_ms != null;
    banner.innerHTML = hasTrades
      ? 'No trades in this date range. <a href="#" onclick="resetDate();return false">Reset date filter</a>'
      : "No trade data yet — run the bot first.";
    banner.style.display = "flex";
  } else {
    banner.style.display = "none";
  }

  // Set default target on first load if not saved
  if (_targetBal == null && d.starting_balance != null)
    _targetBal = r4(d.starting_balance * 10);

  document.getElementById("last-updated").textContent = d.last_updated;

  // Hero: Balance
  const balEl = document.getElementById("wallet-balance");
  balEl.textContent = d.wallet_balance != null ? d.wallet_balance.toFixed(2) : "—";

  // Hero: 24h sub-label under balance
  const g24El = document.getElementById("growth-24h-hero");
  g24El.textContent = fmtPct(d.growth_24h);
  setColor(g24El, d.growth_24h);

  // Hero: PnL + date label
  document.getElementById("history-from").textContent = d.history_from;
  const pnlEl = document.getElementById("total-pnl");
  setColor(pnlEl, d.total_pnl);
  if (animate) countUp(pnlEl, d.total_pnl, 4, 1000, "+");
  else pnlEl.textContent = fmt(d.total_pnl, 4);

  // Hero: since-start sub-label under PnL
  const gsEl = document.getElementById("growth-start-hero");
  gsEl.textContent = fmtPct(d.growth_start);
  setColor(gsEl, d.growth_start);

  // Date editor: set min/max bounds on the input
  if (d.db_start_ms) {
    const inp = document.getElementById("date-input");
    inp.min = msToDateValue(d.db_start_ms);
    inp.max = msToDateValue(Date.now());
  }

  // Projection UI
  document.getElementById("avg-daily-gain").textContent = fmtPct(d.avg_daily_gain);
  setColor(document.getElementById("avg-daily-gain"), d.avg_daily_gain);
  updateProjectionUI();

  // Chart (respects current mode)
  // Hide proj-only UI if in history mode
  const projOnly = ["proj-controls", "proj-header", "proj-legend"];
  projOnly.forEach(id => {
    document.getElementById(id).style.display =
      _chartMode === "projection" ? "" : "none";
  });
  redrawChart();

  // Trade DNA
  const wrEl = document.getElementById("win-rate");
  setColor(wrEl, d.win_rate - 50);
  if (animate) countUp(wrEl, d.win_rate, 1, 800);
  else wrEl.textContent = d.win_rate.toFixed(1);

  const pfEl = document.getElementById("profit-factor");
  setColor(pfEl, d.profit_factor != null ? d.profit_factor - 1 : null);
  if (d.profit_factor != null) {
    if (animate) countUp(pfEl, d.profit_factor, 2, 800);
    else pfEl.textContent = d.profit_factor.toFixed(2);
  } else pfEl.textContent = "—";

  const stEl = document.getElementById("streak");
  setColor(stEl, d.streak_type === "win" ? 1 : -1);
  if (animate) countUp(stEl, d.streak, 0, 600);
  else stEl.textContent = d.streak;
  document.getElementById("streak-label").textContent =
    d.streak_type === "win" ? "W" : "L";
  document.getElementById("total-trades").textContent = d.total_trades;

  // Avg trade
  const aw = document.getElementById("avg-win");
  const al = document.getElementById("avg-loss");
  const absW = Math.abs(d.avg_win), absL = Math.abs(d.avg_loss);
  if (animate) { countUp(aw, absW, 4, 800); countUp(al, absL, 4, 800); }
  else { aw.textContent = absW.toFixed(4); al.textContent = absL.toFixed(4); }
  const tot = absW + absL || 1;
  setTimeout(() => {
    document.getElementById("ratio-win").style.width  = (absW / tot * 100) + "%";
    document.getElementById("ratio-loss").style.width = (absL / tot * 100) + "%";
  }, animate ? 400 : 0);

  // Direction
  const aL = Math.abs(d.long_pnl), aS = Math.abs(d.short_pnl), dt = aL + aS || 1;
  setTimeout(() => {
    document.getElementById("long-bar").style.width  = (aL / dt * 100) + "%";
    document.getElementById("short-bar").style.width = (aS / dt * 100) + "%";
  }, animate ? 300 : 0);
  const lpEl = document.getElementById("long-pnl");
  const spEl = document.getElementById("short-pnl");
  setColor(lpEl, d.long_pnl); setColor(spEl, d.short_pnl);
  lpEl.textContent = fmt(d.long_pnl, 2);
  spEl.textContent = fmt(d.short_pnl, 2);
  document.getElementById("long-count").textContent  = d.long_trades;
  document.getElementById("short-count").textContent = d.short_trades;
}

// ── Refresh ───────────────────────────────────────────────────────────────────
async function doRefresh() {
  const btn    = document.getElementById("refresh-btn");
  const status = document.getElementById("refresh-status");
  btn.disabled = true; btn.classList.add("spinning");
  status.textContent = "";
  try {
    const url  = "/api/refresh" + (_fromMs ? `?from_ms=${_fromMs}` : "");
    const resp = await fetch(url, { method: "POST" });
    const d    = await resp.json();
    if (d.error) { status.textContent = "Error: " + d.error; return; }
    render(d, false);
    const n = d.new_trades_fetched ?? 0;
    status.textContent = n > 0
      ? `↑ ${n} new trade${n > 1 ? "s" : ""} added` : "Up to date";
    setTimeout(() => { status.textContent = ""; }, 3000);
  } catch { status.textContent = "Connection failed."; }
  finally { btn.disabled = false; btn.classList.remove("spinning"); }
}

// ── Fetch stats ───────────────────────────────────────────────────────────────
function fetchStats(animate = true) {
  const url = "/api/stats" + (_fromMs ? `?from_ms=${_fromMs}` : "");
  fetch(url)
    .then(r => r.json())
    .then(d => render(d, animate))
    .catch(err => console.error("Fetch error:", err));
}

function resetDate() {
  _fromMs = null;
  savePrefs();
  fetchStats();
}

// ── Boot ──────────────────────────────────────────────────────────────────────
loadPrefs();

// Init proj-only elements as hidden (default mode = history)
["proj-controls", "proj-header", "proj-legend"].forEach(id => {
  document.getElementById(id).style.display = "none";
});

fetchStats(true);

// ── Control strip ──────────────────────────────────────────────────────────────

let _looperRunning = false;
let _fetchingLooper = false;

async function fetchControlStatus() {
  try {
    const r = await fetch("/api/bot/status");
    const d = await r.json();
    renderControlStrip(d);
  } catch (e) {
    // silent
  }
}

function renderControlStrip(d) {
  _looperRunning = d.looper_running;

  const dot    = document.getElementById("cs-dot");
  const status = document.getElementById("cs-status");
  const info   = document.getElementById("cs-info");
  const btn    = document.getElementById("cs-btn");

  // Dot
  dot.classList.remove("looper-ok", "looper-off", "looper-cool");
  if (d.cooldown_active) {
    dot.classList.add("looper-cool");
  } else if (d.looper_running) {
    dot.classList.add("looper-ok");
  } else {
    dot.classList.add("looper-off");
  }

  // Status text
  status.textContent = d.looper_running ? "Running" : "Stopped";
  if (d.cooldown_active) status.textContent = "Cooldown";

  // Info line
  const parts = [];
  if (d.btc_regime) parts.push(d.btc_regime);
  parts.push("Tick #" + (d.today.tick_count || 0));
  if (d.has_position && d.position) {
    parts.push(d.position.symbol + " " + d.position.direction);
  }
  parts.push("PnL $" + (d.today.pnl || 0).toFixed(4));
  info.textContent = parts.join(" · ");

  // Button
  if (d.looper_running) {
    btn.textContent = "Stop";
    btn.classList.add("cs-btn-stop");
    btn.classList.remove("cs-btn-start");
  } else {
    btn.textContent = "Start";
    btn.classList.add("cs-btn-start");
    btn.classList.remove("cs-btn-stop");
  }
}

async function toggleLooper() {
  if (_fetchingLooper) return;
  _fetchingLooper = true;

  const btn = document.getElementById("cs-btn");
  btn.disabled = true;
  btn.textContent = "…";

  try {
    if (_looperRunning) {
      const r = await fetch("/api/looper/stop", { method: "POST" });
      const d = await r.json();
      if (!d.ok) console.warn("Looper stop:", d.message);
    } else {
      const r = await fetch("/api/looper/start", { method: "POST" });
      const d = await r.json();
      if (!d.ok) console.warn("Looper start:", d.message);
    }
  } catch (e) {
    console.warn("Looper toggle error:", e);
  }

  // Wait for state to propagate
  await new Promise(r => setTimeout(r, 1500));
  await fetchControlStatus();

  btn.disabled = false;
  _fetchingLooper = false;
}

// Poll control status every 10s
fetchControlStatus();
setInterval(fetchControlStatus, 10000);
