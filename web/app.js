/* eslint-disable no-undef */
"use strict";

/* =========================================================================
 *  ETH 监控 · 策略台  前端
 *  - WebSocket 实时行情/账户/信号
 *  - ECharts K 线 + 指标 + 成交标记
 *  - 回测 / 参数寻优 / 设置
 * ========================================================================= */

const $ = (id) => document.getElementById(id);
const SEC = { "1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "8h": 28800, "1d": 86400 };
const THEME_KEY = "eth.theme";

/** 当前外观 */
function themeIsDark() {
  return document.documentElement.dataset.theme === "dark";
}

/** 读取主题 CSS 变量，ECharts 画布无法直接使用 var() */
function themeColor(name, fallback) {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return value || fallback;
}

function chartColors() {
  const dark = themeIsDark();
  return {
    up: themeColor("--chart-up", dark ? "#4cd17c" : "#1e7a34"),
    down: themeColor("--chart-down", dark ? "#ff6961" : "#b3261e"),
    upA: themeColor("--chart-up-a", dark ? "rgba(76,209,124,.36)" : "rgba(30,122,52,.28)"),
    downA: themeColor("--chart-down-a", dark ? "rgba(255,105,97,.36)" : "rgba(179,38,30,.28)"),
    grid: themeColor("--chart-grid", dark ? "rgba(255,255,255,.06)" : "rgba(60,60,67,.10)"),
    gridStrong: themeColor("--chart-axis", dark ? "rgba(255,255,255,.16)" : "rgba(60,60,67,.24)"),
    label: themeColor("--chart-label", dark ? "#8a8a8e" : "#6e6e73"),
    text: themeColor("--chart-text", dark ? "#f5f5f7" : "#1d1d1f"),
    tooltipBg: themeColor("--chart-tooltip-bg", dark ? "rgba(30,30,32,.98)" : "rgba(255,255,255,.98)"),
    tooltipBorder: themeColor("--chart-tooltip-border", dark ? "rgba(255,255,255,.14)" : "rgba(60,60,67,.14)"),
    pointer: themeColor("--chart-pointer", dark ? "rgba(255,255,255,.26)" : "rgba(60,60,67,.28)"),
    pointerLabel: dark ? "rgba(58,58,60,.98)" : "rgba(255,255,255,.98)",
    emaFast: themeColor("--chart-ema-fast", dark ? "#f0a24d" : "#b06a18"),
    emaSlow: themeColor("--chart-ema-slow", dark ? "#d08a5f" : "#8a4b12"),
    ema200: themeColor("--chart-ema200", dark ? "#b9a7c9" : "#7a5a8a"),
    boll: themeColor("--chart-boll", dark ? "#8a8a8e" : "#8a8a8e"),
    rsi: themeColor("--chart-rsi", dark ? "#c08bc0" : "#8a4b8a"),
    macd: themeColor("--chart-macd", dark ? "#6cb4ff" : "#0066cc"),
    macdSig: themeColor("--chart-macd-sig", dark ? "#a1a1a6" : "#5e5e63"),
    eq: themeColor("--chart-eq", dark ? "#6cb4ff" : "#0066cc"),
    eqA: themeColor("--chart-eq-a", dark ? "rgba(108,180,255,.22)" : "rgba(0,102,204,.18)"),
    eqA0: dark ? "rgba(108,180,255,0)" : "rgba(0,102,204,0)",
    dd: themeColor("--chart-dd", dark ? "rgba(255,105,97,.55)" : "rgba(179,38,30,.5)"),
    ddFill: dark ? "rgba(255,105,97,.10)" : "rgba(179,38,30,.08)",
    candleBg: themeColor("--chart-candle-bg", dark ? "#0b0b0c" : "#ffffff"),
    accentA: dark ? "rgba(108,180,255,.12)" : "rgba(0,102,204,.08)",
  };
}

/** 切换并记住外观；图表重绘一次以换色 */
function applyTheme(theme, persist) {
  document.documentElement.dataset.theme = theme;
  const btn = $("btnTheme");
  if (btn) {
    btn.setAttribute("aria-pressed", String(theme === "dark"));
    btn.title = theme === "dark" ? "切换到浅色外观" : "切换到深色外观";
  }
  const meta = $("themeColor");
  if (meta) meta.content = theme === "dark" ? "#0B0B0C" : "#F5F5F7";
  if (persist) {
    try { localStorage.setItem(THEME_KEY, theme); } catch (e) { /* ignore */ }
  }
  if (S.analysis && S.chart) renderChart(S.analysis, true);
  const bt = $("backtestModal");
  if (S.btResult && bt && bt.classList.contains("open")) renderBacktest(S.btResult);
}

function initTheme() {
  const btn = $("btnTheme");
  let saved = null;
  try { saved = localStorage.getItem(THEME_KEY); } catch (e) { /* ignore */ }
  const preferred = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  const fromDom = document.documentElement.dataset.theme;
  const initial = (fromDom === "dark" || fromDom === "light") ? fromDom
    : (saved === "dark" || saved === "light") ? saved : preferred;
  applyTheme(initial, false);
  if (btn) {
    btn.addEventListener("click", () => applyTheme(themeIsDark() ? "light" : "dark", true));
  }
  const mq = window.matchMedia("(prefers-color-scheme: dark)");
  if (mq.addEventListener) {
    mq.addEventListener("change", (event) => {
      let pref = null;
      try { pref = localStorage.getItem(THEME_KEY); } catch (e) { /* ignore */ }
      if (pref !== "dark" && pref !== "light") applyTheme(event.matches ? "dark" : "light", false);
    });
  }
}
const STRAT_LABELS = {
  composite: "综合策略", gated: "门控策略（实验）", trend: "EMA 趋势跟随", macd: "MACD 动能",
  rsi: "RSI 均值回归", breakout: "区间突破", momentum: "量价动能",
};

const S = {
  cfg: null, interval: "5m", analysis: null, snapshot: null, chart: null, eqChart: null,
  ws: null, wsReady: false, lastAlertId: 0, lastSignalBar: 0, sound: true,
  side: "LONG", levelsDirty: false, lastAnalysisAt: 0, loadingAnalysis: false,
  reloadTimer: null, lastChartTick: 0, lastPrice: 0, flashTimer: null,
  overlay: { ema: true, boll: false, ema200: true }, osc: "macd",
  lastPoll: 0, btResult: null, stratCacheKey: "", news: null, newsCat: "all", newsLoading: false,
  newsZh: {}, newsShowOriginal: false, newsTranslating: false, newsTranslateError: "",
  mode: "beginner", sideTab: "action", qside: "LONG", riskPreset: 1, levelSide: null,
  symbol: "ETH_USDT", base: "ETH", symbols: null, switching: false, symCat: "all", symSort: "vol",
};

/* ============================== 工具 ============================== */
function fmt(n, d = 2) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return "--";
  return Number(n).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
}
function fmtSigned(n, d = 2, suffix = "") {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return "--";
  const v = Number(n);
  return (v > 0 ? "+" : "") + fmt(v, d) + suffix;
}

/** 价格自适应精度：0.06 显示 4 位，0.00001234 显示 8 位，1500 显示 2 位 */
function priceDigits(v) {
  const n = Math.abs(Number(v) || 0);
  if (!n) return 2;
  if (n >= 1000) return 2;
  if (n >= 100) return 2;
  if (n >= 1) return 3;
  if (n >= 0.1) return 4;
  if (n >= 0.01) return 5;
  if (n >= 0.001) return 6;
  if (n >= 0.0001) return 7;
  return 8;
}

function fmtPrice(v, d) {
  if (v === null || v === undefined || v === "" || Number.isNaN(Number(v))) return "--";
  return fmt(v, d === undefined ? priceDigits(v) : d);
}
const pad = (n) => String(n).padStart(2, "0");
function fmtFull(ts) {
  const d = new Date(ts * 1000);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
function fmtAxis(ts, interval) {
  const d = new Date(ts * 1000);
  if (interval === "1d") return `${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
function fmtHM(ts) {
  const d = new Date(ts * 1000);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}
function ago(ts) {
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (s < 60) return `${s}s前`;
  if (s < 3600) return `${Math.floor(s / 60)}m前`;
  return `${Math.floor(s / 3600)}h前`;
}

async function api(url, opts = {}) {
  const init = { headers: { "Content-Type": "application/json" }, ...opts };
  if (init.body && typeof init.body !== "string") init.body = JSON.stringify(init.body);
  const res = await fetch(url, init);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || data.error || `HTTP ${res.status}`);
  return data;
}

function toast(msg, type = "") {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  $("toasts").appendChild(el);
  setTimeout(() => { el.style.opacity = "0"; el.style.transition = "opacity .3s"; }, 3200);
  setTimeout(() => el.remove(), 3600);
}

let audioCtx = null;
function beep() {
  if (!S.sound) return;
  try {
    audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
    const o = audioCtx.createOscillator();
    const g = audioCtx.createGain();
    o.type = "sine"; o.frequency.value = 880;
    g.gain.value = 0.05;
    o.connect(g); g.connect(audioCtx.destination);
    o.start();
    g.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + 0.25);
    o.stop(audioCtx.currentTime + 0.26);
  } catch (e) { /* 浏览器未授权音频 */ }
}

/* ============================== 初始化 ============================== */
async function init() {
  bindEvents();
  restorePrefs();
  initTheme();
  setSideTab(localStorage.getItem("eth.sideTab") || "action");
  applyMode();
  initChart();
  try {
    await loadConfig();
  } catch (e) { toast("配置加载失败：" + e.message, "error"); }
  try {
    await loadAnalysis();
  } catch (e) { toast("行情加载失败：" + e.message, "error"); }
  connectWS();
  loadNews().catch(() => {});
  setInterval(tickClock, 1000);
  setInterval(() => loadNews().catch(() => {}), 60000);
  setInterval(() => {
    if (document.visibilityState !== "visible") return;
    if (Date.now() - S.lastAnalysisAt > 25000) scheduleAnalysisReload(0);
    if (!S.wsReady && Date.now() - S.lastPoll > 5000) { S.lastPoll = Date.now(); pollFallback(); }
  }, 5000);
  if (localStorage.getItem("eth.onboarded") !== "1") setTimeout(openWelcome, 900);
}

function setSideTab(tab) {
  const valid = ["action", "signal", "intel"];
  S.sideTab = valid.includes(tab) ? tab : "action";
  document.querySelectorAll("#sideTabs button").forEach((b) => {
    b.classList.toggle("active", b.dataset.sideTab === S.sideTab);
  });
  document.querySelectorAll("[data-side-pane]").forEach((pane) => {
    pane.classList.toggle("active", pane.dataset.sidePane === S.sideTab);
  });
  localStorage.setItem("eth.sideTab", S.sideTab);
}

function restorePrefs() {
  S.sound = localStorage.getItem("eth.sound") !== "0";
  S.overlay.ema = localStorage.getItem("eth.ema") !== "0";
  S.overlay.boll = localStorage.getItem("eth.boll") === "1";
  S.overlay.ema200 = localStorage.getItem("eth.ema200") !== "0";
  S.osc = localStorage.getItem("eth.osc") || "macd";
  S.interval = localStorage.getItem("eth.interval") || "";
  S.mode = localStorage.getItem("eth.mode") === "pro" ? "pro" : "beginner";
  $("cbEma").checked = S.overlay.ema;
  $("cbBoll").checked = S.overlay.boll;
  $("cbEma200").checked = S.overlay.ema200;
  $("oscSelect").value = S.osc;
  $("btnSound").textContent = S.sound ? "声音 开" : "声音 关";
}

function applyMode() {
  document.body.classList.remove("mode-beginner", "mode-pro");
  document.body.classList.add("mode-" + S.mode);
  document.querySelectorAll("#modeSwitch button").forEach((b) => {
    b.classList.toggle("active", b.dataset.mode === S.mode);
  });
  localStorage.setItem("eth.mode", S.mode);
  if (S.snapshot) {
    renderGuide(S.snapshot.signal, S.snapshot.engine);
    calcQuick();
  }
  setTimeout(() => { S.chart && S.chart.resize(); S.eqChart && S.eqChart.resize(); }, 60);
}

function setMode(mode) {
  if (mode === S.mode) return;
  S.mode = mode;
  applyMode();
  if (mode === "pro" && S.snapshot) renderSignal(S.snapshot.signal, S.snapshot.engine);
  toast(mode === "beginner" ? "已切换到新手模式，界面已简化" : "已切换到专业模式，显示全部参数", "ok");
}

function setSymbolUI(symbol, base) {
  if (!symbol) return;
  S.symbol = symbol;
  S.base = String(base || symbol.split("_")[0] || "").toUpperCase();
  const name = $("brandName"), sub = $("brandSub"), label = $("symbolLabel");
  if (name) name.textContent = `${S.base} 监控 · 策略台`;
  if (sub) sub.textContent = `GATE · ${S.base} / USDT 永续`;
  if (label) label.textContent = `${S.base}/USDT`;
  document.title = `${S.base} 监控 · 策略台 | Gate USDT 永续`;
  const ql = $("quickLongSub"), qs = $("quickShortSub");
  if (ql) ql.textContent = `买入 ${S.base}`;
  if (qs) qs.textContent = `卖出 ${S.base}`;
}

function fmtVol(v) {
  const n = Number(v) || 0;
  if (n >= 1e8) return (n / 1e8).toFixed(1) + " 亿";
  if (n >= 1e4) return (n / 1e4).toFixed(0) + " 万";
  return String(Math.round(n));
}

function renderSymbolList(q = "", cat = "all", sort = "vol") {
  const kw = String(q || "").trim().toUpperCase();
  const matched = (S.symbols || [])
    .filter((x) => (cat === "all" ? true : cat === "hot" ? x.volume >= 5e7 : x.category === cat))
    .filter((x) => !kw || x.base.includes(kw) || x.symbol.includes(kw))
    .sort((a, b) => {
      if (sort === "gain") return (b.change_pct || 0) - (a.change_pct || 0);
      if (sort === "loss") return (a.change_pct || 0) - (b.change_pct || 0);
      if (sort === "name") return a.base.localeCompare(b.base);
      return (b.volume || 0) - (a.volume || 0);
    });
  const list = matched.slice(0, 1200);
  const cnt = $("symCount");
  if (cnt) cnt.textContent = matched.length > list.length ? `${list.length} / ${matched.length}` : `${matched.length}`;
  $("symbolList").innerHTML = list.length
    ? list.map((x) => {
      const up = Number(x.change_pct) >= 0;
      const tag = x.category !== "crypto" ? `<em>${escapeHtml(
        { stocks: "股票", metals: "金属", indices: "指数", forex: "外汇", commodities: "商品" }[x.category] || x.category)}</em>` : "";
      return `
      <div class="symbol-row ${x.symbol === S.symbol ? "active" : ""}" data-sym="${x.symbol}" role="button" tabindex="0">
        <div class="sym-main"><b>${escapeHtml(x.base)}</b>${tag}</div>
        <span class="sym-vol">${fmtVol(x.volume)}</span>
        <span class="sym-chg ${up ? "up" : "down"}">${up ? "+" : ""}${(Number(x.change_pct) || 0).toFixed(2)}%</span>
      </div>`;
    }).join("")
    : `<div class="empty">没有匹配的合约</div>`;
}

async function openSymbolModal() {
  $("symbolModal").classList.add("open");
  $("symbolSearch").value = "";
  S.symCat = S.symCat || "all";
  document.querySelectorAll("#symCats button").forEach((b) => {
    b.classList.toggle("active", b.dataset.cat === S.symCat);
  });
  if (!S.symbols) {
    $("symbolList").innerHTML = `<div class="empty">正在加载合约列表…</div>`;
    try {
      const r = await api("/api/symbols");
      S.symbols = r.symbols || [];
    } catch (e) {
      $("symbolList").innerHTML = `<div class="empty">加载失败：${escapeHtml(e.message)}</div>`;
      return;
    }
  }
  renderSymbolList("", S.symCat, S.symSort || "vol");
  setTimeout(() => $("symbolSearch").focus(), 60);
}

function closeSymbolModal() { $("symbolModal").classList.remove("open"); }

async function switchSymbol(sym) {
  if (!sym || S.switching) return;
  if (sym === S.symbol) { closeSymbolModal(); return; }
  S.switching = true;
  toast(`正在切换至 ${sym.split("_")[0]} …`, "ok");
  try {
    const r = await api("/api/symbol", { method: "POST", body: { symbol: sym } });
    setSymbolUI(r.symbol, r.base);
    closeSymbolModal();
    toast(`已切换至 ${r.base}/USDT`, "ok");
    // 清掉旧币种的行情占位，避免切到新币种时短暂显示上一个币的价格
    S.snapshot = null;
    S.lastSignalBar = 0;
    S.lastPrice = 0;
    S.analysis = null;
    ["hPrice", "hChange", "hMark", "hHigh", "hLow", "hFunding", "hOi", "hLsr", "hImb"].forEach((id) => {
      const el = $(id);
      if (el) { el.textContent = "--"; el.className = el.className.replace(/\b(up|down)\b/g, "").trim(); }
    });
    S.chart && S.chart.clear();
    await loadConfig();
    await loadAnalysis();
    // 新币种的行情可能还没到位：先用分析接口的价格占位，等 WS 推上来自然接管
    if (S.analysis && S.analysis.symbol === S.symbol && S.analysis.price) {
      S.lastPrice = S.analysis.price;
      $("hPrice").textContent = fmtPrice(S.analysis.price);
    }
  } catch (e) {
    toast(e.message, "error");
  } finally {
    S.switching = false;
  }
}

async function loadConfig() {
  const { config, intervals } = await api("/api/config");
  S.cfg = config;
  if (config.symbol) setSymbolUI(config.symbol);
  // 首次访问没有保存过周期时，跟随引擎信号周期（默认 4h）
  if (!S.interval) S.interval = config.engine.interval;
  renderIntervalSeg(intervals || Object.keys(SEC));
  renderBacktestOptions();
  $("ordRisk").value = config.risk.risk_per_trade_pct;
  $("ordLev").value = config.paper.leverage;
  $("btThreshold").value = config.engine.threshold;
  $("btRisk").value = config.risk.risk_per_trade_pct;
  $("btStop").value = config.risk.stop_atr_mult;
  $("btRr").value = config.risk.tp_rr;
  $("btTrail").value = config.risk.trailing_atr_mult;
  $("btEquity").value = config.paper.initial_balance;
  $("cbEngine").checked = config.engine.enabled;
  $("cbAuto").checked = config.engine.auto_trade;
  $("cbAutoSimple").checked = config.engine.auto_trade;
  $("accMode").textContent = `${fmt(config.paper.initial_balance, 0)} USDT 起始`;
  $("alertRuleHint").textContent =
    config.alerts.price_upper || config.alerts.price_lower
      ? `价格告警：${config.alerts.price_upper ? "上破 " + fmt(config.alerts.price_upper) : ""}${config.alerts.price_lower ? " 下破 " + fmt(config.alerts.price_lower) : ""}`
      : "价格 / RSI 告警可在「设置」中配置";
  const st = config.strategies;
  $("stratSummary").textContent =
    Object.keys(st).filter((k) => st[k].enabled).length + " 个启用 · 阈值 ±" + config.engine.threshold;
  $("liveTag").textContent = config.live.enabled ? "实盘已启用" : "实盘未启用";
  $("liveTag").className = "muted small " + (config.live.enabled ? "up" : "");
}

function renderIntervalSeg(list) {
  const box = $("intervalSeg");
  box.innerHTML = list.map((iv) =>
    `<button data-iv="${iv}" class="${iv === S.interval ? "active" : ""}">${iv.toUpperCase()}</button>`
  ).join("");
  box.querySelectorAll("button").forEach((b) => {
    b.addEventListener("click", () => {
      if (S.interval === b.dataset.iv) return;
      S.interval = b.dataset.iv;
      localStorage.setItem("eth.interval", S.interval);
      box.querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      loadAnalysis().catch((e) => toast("切换周期失败：" + e.message, "error"));
    });
  });
}

function renderBacktestOptions() {
  const sel = $("btInterval");
  sel.innerHTML = Object.keys(SEC).map((iv) => `<option value="${iv}">${iv.toUpperCase()}</option>`).join("");
  sel.value = localStorage.getItem("eth.btInterval") || "1h";
  const ss = $("btStrategy");
  ss.innerHTML = Object.keys(STRAT_LABELS).map((k) => `<option value="${k}">${STRAT_LABELS[k]}</option>`).join("");
  ss.value = localStorage.getItem("eth.btStrategy") || "composite";
}

/* ============================== 图表 ============================== */
function initChart() {
  S.chart = echarts.init($("mainChart"), null, { renderer: "canvas" });
  S.eqChart = echarts.init($("equityChart"), null, { renderer: "canvas" });
  const ro = new ResizeObserver(() => { S.chart && S.chart.resize(); S.eqChart && S.eqChart.resize(); });
  ro.observe($("mainChart"));
  window.addEventListener("resize", () => { S.chart.resize(); S.eqChart.resize(); });
}

function chartOption(a) {
  const C = chartColors();
  const candles = a.candles;
  const cats = candles.map((c) => fmtAxis(c.t, a.interval));
  const ohlc = candles.map((c) => [c.o, c.c, c.l, c.h]);
  const vols = candles.map((c) => ({
    value: c.v,
    itemStyle: { color: c.c >= c.o ? C.upA : C.downA },
  }));
  const idxMap = new Map(candles.map((c, i) => [c.t, i]));
  const nearest = (t) => {
    let lo = 0, hi = candles.length - 1, ans = 0;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (candles[mid].t <= t) { ans = mid; lo = mid + 1; } else { hi = mid - 1; }
    }
    return ans;
  };
  const marks = [];
  for (const f of a.fills || []) {
    const i = nearest(f.ts);
    const isBuy = (f.action === "OPEN" && f.side === "LONG") || (f.action === "CLOSE" && f.side === "SHORT");
    marks.push({
      value: [i, f.price],
      symbol: "triangle",
      symbolRotate: isBuy ? 0 : 180,
      symbolSize: 9,
      itemStyle: { color: isBuy ? C.up : C.down, borderColor: C.candleBg, borderWidth: 1 },
      label: { show: false },
    });
  }

  const s = [];
  const lastC = candles.length ? candles[candles.length - 1] : null;
  s.push({
    id: "candle", name: "K线", type: "candlestick", data: ohlc,
    xAxisIndex: 0, yAxisIndex: 0,
    itemStyle: { color: C.up, color0: C.down, borderColor: C.up, borderColor0: C.down },
    emphasis: { itemStyle: { borderColor: C.text } },
    markLine: lastC ? {
      silent: true, symbol: "none",
      lineStyle: { color: C.gridStrong, type: "dashed", width: 1 },
      label: {
        show: true, position: "insideEndTop", distance: 4,
        formatter: fmtPrice(lastC.c), fontSize: 11,
        color: C.text, backgroundColor: C.tooltipBg,
        padding: [2, 6], borderRadius: 4,
      },
      data: [{ yAxis: lastC.c }],
    } : undefined,
  });
  const line = (id, name, data, color, width = 1, dash = "solid", show = true) => ({
    id, name, type: "line", data, xAxisIndex: 0, yAxisIndex: 0, showSymbol: false, smooth: true,
    connectNulls: false, show: show,
    lineStyle: { width, color, type: dash, opacity: .95 },
    itemStyle: { color },
  });
  if (S.overlay.ema) {
    s.push(line("ema_fast", "EMA 快线", a.overlays.ema_fast, C.emaFast, 1.3));
    s.push(line("ema_slow", "EMA 慢线", a.overlays.ema_slow, C.emaSlow, 1.3));
  }
  if (S.overlay.ema200) s.push(line("ema200", "EMA200", a.overlays.ema200, C.ema200, 1.1, "dashed"));
  if (S.overlay.boll) {
    s.push(line("bb_up", "BOLL 上轨", a.overlays.bb_up, C.boll, 1, "dashed"));
    s.push(line("bb_dn", "BOLL 下轨", a.overlays.bb_dn, C.boll, 1, "dashed"));
  }
  s.push({
    id: "fills", name: "成交", type: "scatter", data: marks,
    xAxisIndex: 0, yAxisIndex: 0, symbol: "triangle", symbolSize: 9, z: 12,
    tooltip: { show: false },
  });
  s.push({
    id: "volume", name: "成交量", type: "bar", data: vols,
    xAxisIndex: 1, yAxisIndex: 1, barWidth: "62%",
  });

  if (S.osc === "rsi") {
    s.push({
      id: "rsi", name: "RSI", type: "line", data: a.oscillator.rsi,
      xAxisIndex: 2, yAxisIndex: 2, showSymbol: false, smooth: true,
      lineStyle: { color: C.rsi, width: 1.3 }, itemStyle: { color: C.rsi },
      markLine: {
        silent: true, symbol: "none",
        lineStyle: { color: C.gridStrong, type: "dashed", width: 1 },
        label: { color: C.label, fontSize: 11 },
        data: [{ yAxis: 70 }, { yAxis: 30 }],
      },
    });
  } else {
    s.push({
      id: "macd_hist", name: "MACD 柱", type: "bar", data: a.oscillator.macd_hist,
      xAxisIndex: 2, yAxisIndex: 2, barWidth: "55%",
      itemStyle: {
        color: (p) => (p.value >= 0 ? C.upA : C.downA),
      },
    });
    s.push({
      id: "macd", name: "DIF", type: "line", data: a.oscillator.macd,
      xAxisIndex: 2, yAxisIndex: 2, showSymbol: false,
      lineStyle: { color: C.macd, width: 1.2 }, itemStyle: { color: C.macd },
    });
    s.push({
      id: "macd_sig", name: "DEA", type: "line", data: a.oscillator.macd_sig,
      xAxisIndex: 2, yAxisIndex: 2, showSymbol: false,
      lineStyle: { color: C.macdSig, width: 1.2 }, itemStyle: { color: C.macdSig },
    });
  }

  const axisBase = {
    type: "category", data: cats, boundaryGap: true,
    axisLine: { lineStyle: { color: C.gridStrong } },
    axisTick: { show: false },
    splitLine: { show: false },
    axisPointer: { label: { show: false } },
  };
  const yBase = {
    scale: true, position: "left", axisLine: { show: false }, axisTick: { show: false },
    splitLine: { lineStyle: { color: C.grid } },
    axisLabel: { color: C.label, fontSize: 11 },
  };

  return {
    animation: false,
    backgroundColor: "transparent",
    textStyle: { color: C.text, fontSize: 11.5 },
    grid: [
      { left: 64, right: 18, top: 14, height: "56%" },
      { left: 64, right: 18, top: "68%", height: "9%" },
      { left: 64, right: 18, top: "80%", height: "13%" },
    ],
    axisPointer: {
      link: [{ xAxisIndex: "all" }],
      label: { backgroundColor: C.pointerLabel, color: C.text, fontSize: 11 },
    },
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "cross", lineStyle: { color: C.pointer, type: "dashed" } },
      backgroundColor: C.tooltipBg,
      borderColor: C.tooltipBorder,
      borderWidth: 1,
      padding: [9, 12],
      textStyle: { color: C.text, fontSize: 12 },
      extraCssText: `box-shadow:0 12px 36px rgba(0,0,0,${themeIsDark() ? ".45" : ".16"});border-radius:10px;`,
      formatter: tooltipFormatter,
    },
    xAxis: [
      { ...axisBase, gridIndex: 0, axisLabel: { show: false } },
      { ...axisBase, gridIndex: 1, axisLabel: { show: false } },
      {
        ...axisBase, gridIndex: 2,
        axisLabel: { color: C.label, fontSize: 11, hideOverlap: true },
      },
    ],
    yAxis: [
      { ...yBase, gridIndex: 0, axisLabel: { color: C.label, fontSize: 11, formatter: (v) => fmtPrice(v) } },
      { ...yBase, gridIndex: 1, axisLabel: { show: false }, splitNumber: 2 },
      {
        ...yBase, gridIndex: 2, splitNumber: 3,
        axisLabel: { color: C.label, fontSize: 11, formatter: (v) => Number(v).toFixed(1) },
      },
    ],
    dataZoom: [
      { type: "inside", xAxisIndex: [0, 1, 2], start: 55, end: 100, zoomOnMouseWheel: true },
      {
        type: "slider", xAxisIndex: [0, 1, 2], bottom: 2, height: 14, start: 55, end: 100,
        borderColor: C.gridStrong, backgroundColor: "transparent",
        fillerColor: C.accentA,
        handleStyle: { color: C.gridStrong, borderColor: C.gridStrong },
        moveHandleStyle: { color: C.gridStrong },
        textStyle: { color: C.label, fontSize: 11 },
        dataBackground: { lineStyle: { color: C.gridStrong }, areaStyle: { color: C.grid } },
      },
    ],
    series: s,
  };
}

function tooltipFormatter(params) {
  const a = S.analysis;
  if (!a || !params || !params.length) return "";
  const p = params.find((x) => x.seriesName === "K线") || params[0];
  const i = p.dataIndex;
  const c = a.candles[i];
  if (!c) return "";
  const up = c.c >= c.o;
  const chg = ((c.c / c.o - 1) * 100).toFixed(2);
  const row = (k, v, cls = "") => `<div style="display:flex;justify-content:space-between;gap:18px;line-height:1.6"><span style="color:var(--muted)">${k}</span><b class="${cls}" style="font-variant-numeric:tabular-nums">${v}</b></div>`;
  let html = `<div style="font-size:11px;color:var(--muted);margin-bottom:4px">${fmtFull(c.t)}</div>`;
  html += row("开", fmtPrice(c.o)) + row("高", fmtPrice(c.h)) + row("低", fmtPrice(c.l)) + row("收", fmtPrice(c.c), up ? "up" : "down");
  html += row("涨跌", (up ? "+" : "") + chg + "%", up ? "up" : "down");
  html += row("成交量", fmt(c.v, 0) + " " + S.base);
  const o = a.overlays;
  const add = (name, arr, digits = 2) => {
    const v = arr[i];
    if (v === null || v === undefined) return;
    html += row(name, fmt(v, digits));
  };
  if (S.overlay.ema) { add("EMA 快线", o.ema_fast); add("EMA 慢线", o.ema_slow); }
  if (S.overlay.ema200) add("EMA200", o.ema200);
  if (S.overlay.boll) { add("BOLL 上", o.bb_up); add("BOLL 下", o.bb_dn); }
  const rsi = a.oscillator.rsi[i], hist = a.oscillator.macd_hist[i];
  if (rsi !== null && rsi !== undefined) html += row("RSI", fmt(rsi, 1), rsi > 70 ? "down" : rsi < 30 ? "up" : "");
  if (hist !== null && hist !== undefined) html += row("MACD 柱", fmt(hist, 3), hist >= 0 ? "up" : "down");
  const adx = a.adx && a.adx[i];
  if (adx !== null && adx !== undefined) html += row("ADX", fmt(adx, 1));
  return `<div style="min-width:188px">${html}</div>`;
}

function renderChart(a, preserveZoom = true) {
  let zoom = null;
  if (preserveZoom && S.chart) {
    try {
      const dz = S.chart.getOption().dataZoom;
      if (dz && dz[0]) zoom = { start: dz[0].start, end: dz[0].end };
    } catch (e) { /* ignore */ }
  }
  const opt = chartOption(a);
  if (zoom) {
    opt.dataZoom[0].start = zoom.start; opt.dataZoom[0].end = zoom.end;
    opt.dataZoom[1].start = zoom.start; opt.dataZoom[1].end = zoom.end;
  }
  S.chart.setOption(opt, { notMerge: true });
  $("chartStamp").textContent = `更新 ${fmtHM(Date.now() / 1000)} · ${a.candles.length} 根`;
  $("legendMeta").textContent =
    `${a.forming ? "含当前未收盘 K 线" : "最新 K 线已收盘"} · ${a.interval.toUpperCase()} · Gate`;
  const last = a.candles[a.candles.length - 1];
  const sig = a.signal || {};
  const sideText = sig.side === "LONG" ? "偏多" : sig.side === "SHORT" ? "偏空" : "观望";
  if (last) {
    $("mainChart").setAttribute(
      "aria-label",
      `${S.base}/USDT 永续 ${a.interval} K 线图，最新收盘 ${fmt(last.c)}，综合信号${sideText} ${sig.score ?? ""} 分`
    );
    const sum = $("chartSummary");
    if (sum) {
      sum.textContent =
        `${S.base} 永续 ${a.interval} 周期，最新收盘 ${fmt(last.c)}，` +
        `综合信号${sideText}，评分 ${sig.score ?? "--"}，行情 ${(sig.regime && sig.regime.trend) || "--"}。`;
    }
  }
}

async function loadAnalysis(quiet = false) {
  if (S.loadingAnalysis) return;
  S.loadingAnalysis = true;
  try {
    const a = await api(`/api/analysis?interval=${S.interval}&limit=420`);
    S.analysis = a;
    if (a.symbol) setSymbolUI(a.symbol, a.base);
    S.lastAnalysisAt = Date.now();
    renderChart(a, true);
    if (!S.snapshot || !S.snapshot.signal) {
      renderSignal(a.signal_closed, null);
      renderStrategies(a.signal_closed);
    }
    renderChartMetaFromAnalysis();
  } catch (e) {
    if (!quiet) toast("行情加载失败：" + e.message, "error");
  } finally {
    S.loadingAnalysis = false;
  }
}

function renderChartMetaFromAnalysis() {
  const a = S.analysis;
  if (!a) return;
  $("legendMeta").textContent =
    `${a.forming ? "含当前未收盘 K 线" : "最新 K 线已收盘"} · ${a.interval.toUpperCase()} · Gate`;
}

function scheduleAnalysisReload(delay = 1800) {
  if (S.reloadTimer) clearTimeout(S.reloadTimer);
  S.reloadTimer = setTimeout(() => loadAnalysis(true), delay);
}

function livePriceTick(price) {
  const a = S.analysis;
  if (!a || !price || !S.chart) return;
  const now = Date.now();
  if (now - S.lastChartTick < 800) return;
  S.lastChartTick = now;
  const last = a.candles[a.candles.length - 1];
  if (!last) return;
  const sec = SEC[a.interval] || 300;
  if (Math.floor(now / 1000 / sec) * sec > last.t) { scheduleAnalysisReload(1200); return; }
  if (last.c === price) return;
  last.c = price;
  if (price > last.h) last.h = price;
  if (price < last.l) last.l = price;
  const data = a.candles.map((c) => [c.o, c.c, c.l, c.h]);
  S.chart.setOption({ series: [{ id: "candle", data }] }, { lazyUpdate: true });
}

/* ============================== 顶栏 / 信号 ============================== */
function renderHeader(s) {
  const price = s.price || 0;
  const el = $("hPrice");
  if (price && S.lastPrice && price !== S.lastPrice) {
    el.classList.remove("flash-up", "flash-down");
    void el.offsetWidth;
    el.classList.add(price > S.lastPrice ? "flash-up" : "flash-down");
    clearTimeout(S.flashTimer);
    S.flashTimer = setTimeout(() => el.classList.remove("flash-up", "flash-down"), 500);
  }
  if (price) el.textContent = fmtPrice(price);
  S.lastPrice = price || S.lastPrice;

  const chg = Number(s.meta?.change_pct ?? s.ticker?.change_pct ?? 0);
  const chgEl = $("hChange");
  chgEl.textContent = fmtSigned(chg, 2, "%");
  chgEl.className = "chg " + (chg >= 0 ? "up" : "down");

  const m = s.meta || {};
  $("hMark").textContent = fmtPrice(m.mark_price);
  $("hHigh").textContent = fmtPrice(m.high_24h);
  $("hLow").textContent = fmtPrice(m.low_24h);
  const fr = Number(m.funding_rate || 0) * 100;
  const frEl = $("hFunding");
  frEl.textContent = fmtSigned(fr, 4, "%");
  frEl.className = fr >= 0 ? "up" : "down";
  $("hOi").textContent = m.open_interest_usd ? fmt(m.open_interest_usd / 1e6, 1) + "M" : "--";
  $("hLsr").textContent = fmt(m.lsr_taker, 2);
  $("hImb").textContent = fmtSigned(m.imbalance, 1, "%");
  $("hImb").className = Number(m.imbalance) >= 0 ? "up" : "down";

  const on = s.status?.ws && !s.status?.stale;
  $("wsStatus").className = "ws-status " + (on ? "on" : "off");
  $("wsText").textContent = s.status?.ws ? (s.status.stale ? "行情延迟" : "实时") : "重连中";
  $("wsDot").title = s.status?.last_error || "";
}

function setSignalSide(el, side) {
  el.className = "sig-side " + (side === "LONG" ? "long" : side === "SHORT" ? "short" : "flat");
}

function signalIsWeak(sig) {
  if (!sig || !sig.side || sig.side === "FLAT") return false;
  const score = Number(sig.score || 0);
  const thr = Number(sig.threshold || 0);
  const raw = sig.raw_side || (Math.abs(score) >= thr ? sig.side : "FLAT");
  return raw !== sig.side;
}

function renderSignal(sig, engine) {
  if (!sig) return;
  const side = sig.side || "FLAT";
  const weak = signalIsWeak(sig);
  const sideEl = $("sigSide");
  sideEl.textContent = weak
    ? (side === "LONG" ? "多头减弱" : "空头减弱")
    : (side === "LONG" ? "做 多" : side === "SHORT" ? "做 空" : "观 望");
  if (weak) sideEl.className = "sig-side weak";
  else setSignalSide(sideEl, side);

  const score = Number(sig.score || 0);
  $("sigScore").textContent = (score > 0 ? "+" : "") + score.toFixed(1);
  $("sigScore").className = side === "LONG" ? "up" : side === "SHORT" ? "down" : "";
  const conf = Number(sig.confidence || Math.abs(score));
  $("sigConf").textContent = conf.toFixed(0) + "%";

  const fill = $("sigFill");
  const pct = Math.min(100, Math.abs(score)) / 2; // 半幅百分比
  fill.style.width = pct + "%";
  fill.style.left = score >= 0 ? "50%" : (50 - pct) + "%";
  fill.className = "gauge-fill" + (score < 0 ? " short" : "");

  const thr = Number(sig.threshold || 0);
  $("sigThrL").style.left = (50 - thr / 2) + "%";
  $("sigThrR").style.left = (50 + thr / 2) + "%";

  const regime = sig.regime || {};
  const ind = sig.indicators || {};
  const agree = sig.agreement || {};
  const mtf = (S.snapshot && S.snapshot.mtf) || null;
  const mtfState = mtf && mtf.state ? (mtf.state.state || "") : "";
  const mtfBias = mtf && mtf.bias ? (mtf.bias.side || "FLAT") : "";
  const mtfConfirm = mtf && mtf.confirm ? (mtf.confirm.side || "FLAT") : "";
  const mtfRisk = mtf && mtf.risk && mtf.risk.active ? (mtf.risk.reason || "风险") : "正常";
  const mtfStateText = { IDLE: "等待", WATCH: "观察区", ACTIONABLE: "可操作", HOLD: "持有中", INVALIDATED: "已失效", COOLDOWN: "冷却中" }[mtfState] || mtfState;
  const modeText = { trend: "趋势模式", range: "震荡模式", transition: "过渡期", insufficient: "预热中" }[sig.regime_mode] || "";
  const chips = [
    `<span class="tag ${regime.tone === "range" ? "range" : ""}">${regime.trend || "--"}${modeText ? " · " + modeText : ""}</span>`,
    `<span class="tag muted">${regime.volatility || "--"} · ATR ${fmt(ind.atr_pct, 2)}%</span>`,
    `<span class="tag muted">ADX ${fmt(ind.adx, 1)}</span>`,
    `<span class="tag muted">RSI ${fmt(ind.rsi, 1)}</span>`,
    `<span class="tag ${agree.bull > agree.bear ? "" : "muted"}">一致性 ${agree.bull || 0}多 / ${agree.bear || 0}空</span>`,
  ];
  if (mtfState) {
    const sideText = mtfBias === "LONG" ? "多" : mtfBias === "SHORT" ? "空" : "中";
    chips.unshift(`<span class="tag ${mtfBias === "LONG" ? "long" : mtfBias === "SHORT" ? "short" : "muted"}">MTF ${mtfStateText} · ${sideText}</span>`);
  }
  $("sigChips").innerHTML = chips.join("");

  $("sigSl").textContent = sig.stop_loss ? fmtPrice(sig.stop_loss) : "--";
  $("sigTp").textContent = sig.take_profit ? fmtPrice(sig.take_profit) : "--";
  $("sigBarTime").textContent = sig.bar_time
    ? `${(sig.interval || "").toUpperCase()} · ${fmtFull(sig.bar_time)}`
    : "等待数据";

  const bits = [];
  if (sig.ready === false) bits.push("数据预热中，信号仅作参考。");
  if (engine) {
    bits.push(`引擎周期 ${engine.interval.toUpperCase()}，阈值 ±${Number(engine.threshold).toFixed(0)}，每根 K 线收盘评估。`);
    if (engine.paused_reason === "daily_loss") bits.push("已触发当日亏损上限，自动交易暂停。");
  }
  if (mtfState) {
    const biasText = mtfBias === "LONG" ? "做多" : mtfBias === "SHORT" ? "做空" : "观望";
    const confirmText = mtfConfirm === "LONG" ? "做多" : mtfConfirm === "SHORT" ? "做空" : "观望";
    bits.push(`多周期：4h ${biasText} · 1h ${confirmText} · 15m ${mtfRisk} · 状态 ${mtfStateText}`);
  }
  const top = (sig.strategies || [])
    .filter((x) => x.active && Math.abs(x.score) >= 10)
    .sort((x, y) => Math.abs(y.score * (y.effective_weight ?? y.weight)) - Math.abs(x.score * (x.effective_weight ?? x.weight)))
    .slice(0, 2);
  for (const t of top) {
    if (t.reasons && t.reasons.length) bits.push(`${t.label}：${t.reasons[0]}`);
  }
  $("sigMeta").innerHTML = bits.join("<br/>");
}

function renderStrategies(sig) {
  const list = (sig && sig.strategies) || [];
  const box = $("strategyList");
  const key = list.map((x) => x.key).join(",");
  if (key && key !== S.stratCacheKey) {
    box.innerHTML = list.map((x) => `
      <div class="strat" data-key="${x.key}">
        <div class="strat-top">
          <span class="strat-name">${x.label}</span>
          <span class="tag">${x.side === "LONG" ? "多" : x.side === "SHORT" ? "空" : "中性"}</span>
          <span class="strat-score">--</span>
        </div>
        <div class="score-bar"><i style="left:50%;width:0"></i></div>
        <ul class="reasons"></ul>
      </div>`).join("");
    S.stratCacheKey = key;
  }
  box.querySelectorAll(".strat").forEach((el) => {
    const d = list.find((x) => x.key === el.dataset.key);
    if (!d) return;
    el.classList.toggle("off", !d.enabled || d.active === false);
    const sc = Number(d.score);
    const scoreEl = el.querySelector(".strat-score");
    scoreEl.textContent = (sc > 0 ? "+" : "") + sc.toFixed(1);
    scoreEl.className = "strat-score " + (sc > 5 ? "up" : sc < -5 ? "down" : "muted");
    const tag = el.querySelector(".strat-top .tag");
    tag.textContent = d.active === false ? "休眠" : (d.side === "LONG" ? "多" : d.side === "SHORT" ? "空" : "中性");
    tag.className = "tag " + (d.active === false ? "muted" : (d.side === "LONG" ? "long" : d.side === "SHORT" ? "short" : "muted"));
    const bar = el.querySelector(".score-bar i");
    const w = Math.min(100, Math.abs(sc)) / 2;
    bar.style.left = sc >= 0 ? "50%" : (50 - w) + "%";
    bar.style.width = w + "%";
    bar.className = sc < 0 ? "neg" : "";
    const reasons = (d.reasons || []).slice(0, 3).map((r) => `<li>${r}</li>`).join("");
    const ul = el.querySelector(".reasons");
    if (ul.innerHTML !== reasons) ul.innerHTML = reasons || `<li>参数未就绪</li>`;
    el.title = `${d.description} · 配置权重 ${(d.weight * 100).toFixed(0)}% · 当前有效权重 ${((d.effective_weight ?? d.weight) * 100).toFixed(0)}%`;
  });
  $("stratSummary").textContent = list.length
    ? `${list.filter((x) => x.active).length} 个当前生效 · 有效权重 ${(list.filter((x) => x.active).reduce((s, x) => s + (x.effective_weight ?? x.weight), 0) * 100).toFixed(0)}%`
    : "--";
}

/* ============================== 新手模式 ============================== */
function plainAdvice(sig) {
  if (!sig) {
    return { tone: "wait", action: "正在读取行情…", sub: "正在连接 Gate 行情，请稍等几秒。", risk: "" };
  }
  const score = Number(sig.score || 0);
  const thr = Number(sig.threshold || 0);
  const side = sig.side || "FLAT";
  const bull = (sig.agreement && sig.agreement.bull) || 0;
  const bear = (sig.agreement && sig.agreement.bear) || 0;
  const regime = (sig.regime && sig.regime.trend) || "";
  const vol = (sig.regime && sig.regime.volatility) || "";
  if (!sig.ready) {
    return {
      tone: "wait", action: "先等一等，数据还不够",
      sub: "系统需要足够的历史 K 线来计算指标，再等几分钟就好。",
      risk: "现在看到的评分还不能作为操作依据。",
    };
  }
  if (signalIsWeak(sig)) {
    const long = side === "LONG";
    return {
      tone: "wait", action: `${long ? "多头" : "空头"}动能减弱 · 不要追单`,
      sub: `评分 ${score > 0 ? "+" : ""}${score.toFixed(0)} 已回到入场门槛 ±${thr.toFixed(0)} 内，但迟滞方向仍显示为${long ? "偏多" : "偏空"}。`,
      risk: `已有${long ? "多" : "空"}单建议收紧止损、考虑分批止盈；空仓则等待评分重新站上门槛或方向正式转变。当前行情：${regime}、${vol}。`,
    };
  }
  if (side === "LONG") {
    return {
      tone: "long", action: "偏看涨 · 可以考虑轻仓做多",
      sub: `${(sig.agreement && sig.agreement.total) || 0} 个当前有效信号里有 ${bull} 个看涨、${bear} 个看跌，综合评分 +${score.toFixed(0)}。`,
      risk: `若开仓，系统建议止损 ${fmtPrice(sig.stop_loss)}、止盈 ${fmtPrice(sig.take_profit)}。当前行情：${regime}、${vol}。`,
    };
  }
  if (side === "SHORT") {
    return {
      tone: "short", action: "偏看跌 · 可以考虑轻仓做空",
      sub: `${(sig.agreement && sig.agreement.total) || 0} 个当前有效信号里有 ${bear} 个看跌、${bull} 个看涨，综合评分 ${score.toFixed(0)}。`,
      risk: `若开仓，系统建议止损 ${fmtPrice(sig.stop_loss)}、止盈 ${fmtPrice(sig.take_profit)}。当前行情：${regime}、${vol}。`,
    };
  }
  return {
    tone: "wait", action: "建议观望 · 现在别急着动手",
    sub: `多空力量比较接近（评分 ${score > 0 ? "+" : ""}${score.toFixed(0)}，门槛 ±${thr.toFixed(0)}），没有明确方向。`,
    risk: `等待信号更清晰再操作，是新手更稳的选择。当前行情：${regime}、${vol}。`,
  };
}

function renderGuide(sig, engine) {
  const el = $("guideAction");
  if (!el) return;
  const advice = plainAdvice(sig);
  el.textContent = advice.action;
  el.className = "guide-action " + advice.tone;
  $("guideSub").textContent = advice.sub;

  const pill = $("guideSide");
  if (!sig) {
    pill.textContent = "等待信号";
    pill.className = "pill";
  } else if (signalIsWeak(sig)) {
    pill.textContent = sig.side === "LONG" ? "多头减弱" : "空头减弱";
    pill.className = "pill warn";
  } else {
    pill.textContent = sig.side === "LONG" ? "偏看涨" : sig.side === "SHORT" ? "偏看跌" : "观望";
    pill.className = "pill " + (sig.side === "LONG" ? "long" : sig.side === "SHORT" ? "short" : "");
  }

  const score = Number((sig && sig.score) || 0);
  const thr = Number((sig && sig.threshold) || 38);
  $("guideScore").textContent = (score > 0 ? "+" : "") + score.toFixed(0);
  const fill = $("guideFill");
  const w = Math.min(100, Math.abs(score)) / 2;
  fill.style.left = score >= 0 ? "50%" : (50 - w) + "%";
  fill.style.width = w + "%";
  $("guideThrL").style.left = (50 - thr / 2) + "%";
  $("guideThrR").style.left = (50 + thr / 2) + "%";

  const votes = $("guideVotes");
  if (votes) {
    const list = ((sig && sig.strategies) || []).filter((x) => x.enabled);
    votes.innerHTML = list.map((x) => {
      const cls = x.score > 5 ? "long" : x.score < -5 ? "short" : "hold";
      const s = `${x.score > 0 ? "+" : ""}${Number(x.score).toFixed(0)}`;
      return `<i class="${cls}" title="${escapeHtml(x.label)} ${s}" aria-label="${escapeHtml(x.label)} ${s} 分"></i>`;
    }).join("");
    votes.hidden = !list.length;
  }

  const items = [];
  if (sig && sig.strategies) {
    items.push(`综合评分 ${score > 0 ? "+" : ""}${score.toFixed(0)}，门槛 ±${thr.toFixed(0)}，${(sig.agreement && sig.agreement.total) || 5} 个策略参与打分`);
    const top = sig.strategies
      .filter((x) => x.enabled && Math.abs(x.score) >= 10)
      .sort((x, y) => Math.abs(y.score * y.weight) - Math.abs(x.score * x.weight))
      .slice(0, 2);
    for (const t of top) {
      if (t.reasons && t.reasons.length) items.push(`${t.label}：${t.reasons[0]}`);
    }
    if (items.length < 3) items.push(`行情状态：${(sig.regime && sig.regime.trend) || "--"} · ${(sig.regime && sig.regime.volatility) || "--"}`);
  }
  $("guideReasons").innerHTML = items.length
    ? items.map((x) => `<li>${escapeHtml(x)}</li>`).join("")
    : `<li>等待第一根 K 线收盘后生成建议</li>`;

  let risk = advice.risk;
  if (engine && engine.paused_reason === "daily_loss") {
    risk += " 已触发当日亏损上限，自动交易暂停，明天再战。";
  } else if (engine && engine.auto_trade) {
    risk += " 自动模拟交易已开启：系统会自动在下单，但只动虚拟资金。";
  } else {
    risk += " 自动交易关闭中：系统只负责提示，不会替你下单。";
  }
  $("guideRisk").textContent = risk;
  $("guideRisk").className = "guide-risk" + (engine && engine.paused_reason ? " alert" : "");
  $("cbAutoSimple").checked = !!(engine && engine.auto_trade);
}

function quickLevels() {
  const price = (S.snapshot && S.snapshot.price) || S.lastPrice || 0;
  const sig = S.snapshot && S.snapshot.signal;
  if (sig && sig.side === S.qside && sig.stop_loss && sig.take_profit) {
    return { price, stop: Number(sig.stop_loss), tp: Number(sig.take_profit) };
  }
  const a = S.analysis;
  const atr = a && a.atr && a.atr.length ? a.atr[a.atr.length - 1] : null;
  if (!price || !atr || !S.cfg) return { price, stop: 0, tp: 0 };
  const dist = atr * Number(S.cfg.risk.stop_atr_mult);
  const long = S.qside === "LONG";
  return {
    price,
    stop: price + (long ? -1 : 1) * dist,
    tp: price + (long ? 1 : -1) * dist * Number(S.cfg.risk.tp_rr),
  };
}

function calcQuick() {
  const el = $("quickCalc");
  if (!el) return;
  const { price, stop, tp } = quickLevels();
  const eq = (S.snapshot && S.snapshot.account && S.snapshot.account.equity) || (S.cfg && S.cfg.paper.initial_balance) || 0;
  const riskAmt = eq * S.riskPreset / 100;
  const dist = Math.abs(price - stop);
  const cap = price > 0 && S.cfg ? (eq * Number(S.cfg.risk.max_leverage)) / price : 0;
  const qty = dist > 0 ? Math.min(riskAmt / dist, cap) : 0;
  const notional = qty * price;
  const btn = $("btnQuickTrade");
  if (!price || !dist) {
    el.textContent = "行情加载中，等价格和止损算好就可以下单。";
    btn.disabled = true;
    return;
  }
  btn.disabled = qty <= 0;
  el.innerHTML =
    `预计${S.qside === "LONG" ? "买入" : "卖出"} <b>${qty.toFixed(4)}</b> ${S.base}（约 ${fmt(notional, 1)} USDT）<br>` +
    `止损 <b style="color:var(--down)">${fmtPrice(stop)}</b> · 止盈 <b style="color:var(--up)">${fmtPrice(tp)}</b> · 最多亏约 <b>${fmt(riskAmt, 1)}</b> USDT`;
}

function setQSide(side) {
  S.qside = side;
  S.side = side;
  document.querySelectorAll("#quickSide button").forEach((b) => {
    b.classList.toggle("active", b.dataset.qside === side);
  });
  calcQuick();
}

async function quickTrade() {
  const { price, stop, tp } = quickLevels();
  if (!price || !stop) {
    toast("价格或止损还没算好，稍等一下", "error");
    return;
  }
  const btn = $("btnQuickTrade");
  btn.disabled = true;
  const old = btn.textContent;
  btn.innerHTML = `<span class="spin"></span> 下单中`;
  try {
    const r = await api("/api/paper/order", {
      method: "POST",
      body: { side: S.qside, risk_pct: S.riskPreset, stop, tp },
    });
    toast(`模拟${S.qside === "LONG" ? "买入" : "卖出"}成功：${r.position.qty.toFixed(4)} ${S.base} @ ${fmt(r.position.entry_price)}`, "ok");
    if (S.snapshot) { S.snapshot.account = r.account; renderAccount(r.account); }
    scheduleAnalysisReload(800);
  } catch (e) {
    toast(e.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = old;
    calcQuick();
  }
}

function openWelcome() { $("welcomeModal").classList.add("open"); }
function closeWelcome(mark = true) {
  if (mark) localStorage.setItem("eth.onboarded", "1");
  $("welcomeModal").classList.remove("open");
}
function openGlossary() { $("glossaryModal").classList.add("open"); }
function closeGlossary() { $("glossaryModal").classList.remove("open"); }
function renderAccount(acc, engine) {
  if (!acc) return;
  const eq = Number(acc.equity || 0);
  $("accEquity").textContent = fmt(eq);
  $("accFree").textContent = fmt(acc.free_margin);
  const upnl = Number(acc.unrealized || 0);
  $("accUpnl").textContent = fmtSigned(upnl);
  $("accUpnl").className = upnl > 0 ? "up" : upnl < 0 ? "down" : "";
  const ret = Number(acc.total_return_pct || 0);
  $("accRet").textContent = fmtSigned(ret, 2, "%");
  $("accRet").className = ret > 0 ? "up" : ret < 0 ? "down" : "";
  const st = acc.stats || {};
  $("accWin").textContent = `${st.win_rate_pct ?? 0}% / ${st.closed_trades ?? 0}`;
  $("accPf").textContent = fmt(st.profit_factor, 2);
  if (engine) {
    $("autoNote").textContent = engine.auto_note || "--";
    $("cbAuto").checked = !!engine.auto_trade;
    $("cbAutoSimple").checked = !!engine.auto_trade;
    $("cbEngine").checked = !!engine.enabled;
  }

  const box = $("posBox");
  const positions = acc.positions || [];
  if (!positions.length) {
    box.innerHTML = `<div class="empty"><b>空仓</b><span>信号明确后，这里会显示持仓、止损和浮动盈亏</span></div>`;
    return;
  }
  box.innerHTML = positions.map((p) => {
    const long = p.side === "LONG";
    const roe = Number(p.roe_pct || 0);
    return `
      <div class="pos">
        <div class="pos-head">
          <b class="${long ? "up" : "down"}" style="background:var(${long ? "--up-dim" : "--down-dim"})">${long ? "多单" : "空单"}<span class="pro-only"> ${p.leverage}x</span></b>
          <span>${p.qty.toFixed(4)} ${S.base}</span>
          <span class="muted small">#${p.id} · ${({ manual: "手动", auto: "自动", composite: "综合策略" }[p.strategy] || p.strategy || "手动")}</span>
          <span class="${roe >= 0 ? "up" : "down"}" style="margin-left:auto;font-variant-numeric:tabular-nums">${fmtSigned(roe, 2, "%")}</span>
        </div>
        <div class="pos-body">
          <div><span>开仓价</span><b>${fmtPrice(p.entry_price)}</b></div>
          <div><span>标记价</span><b>${fmtPrice(p.mark_price)}</b></div>
          <div><span>浮动盈亏</span><b class="${p.unrealized >= 0 ? "up" : "down"}">${fmtSigned(p.unrealized)}</b></div>
          <div><span>止损 / 止盈</span><b>${p.stop ? fmtPrice(p.stop) : "--"} / ${p.take_profit ? fmtPrice(p.take_profit) : "--"}</b></div>
          <div><span>保证金</span><b>${fmt(p.margin)}</b></div>
          <div class="adv-pos"><span>预估强平</span><b>${fmtPrice(p.liq_price)}</b></div>
        </div>
        <div class="pos-actions">
          <span class="muted small">开仓 ${fmtHM(p.opened_at)}</span>
          <button class="btn ghost tiny" data-close="${p.id}">平仓</button>
        </div>
      </div>`;
  }).join("");
}

function renderAlerts(alerts) {
  const box = $("alertList");
  const list = (alerts || []).slice().sort((a, b) => b.id - a.id);
  if (!list.length) {
    box.innerHTML = `<div class="empty"><b>暂无告警</b><span>价格触发、信号翻转和成交记录会出现在这里</span></div>`;
    return;
  }
  const html = list.slice(0, 12).map((a) => `
    <div class="alert ${a.level}">
      <i></i>
      <div class="msg">${escapeHtml(a.message)}</div>
      <time>${fmtHM(a.ts)}</time>
    </div>`).join("");
  if (box.dataset.hash !== String(list[0].id)) {
    box.dataset.hash = String(list[0].id);
    box.innerHTML = html;
  }
}

async function translateNews(items) {
  if (S.newsShowOriginal || S.newsTranslating) return;
  const ids = (items || []).slice(0, 30)
    .map((item) => String(item.id || ""))
    .filter((id) => id && !S.newsZh[id]);
  if (!ids.length) return;
  S.newsTranslating = true;
  S.newsTranslateError = "";
  renderNews(S.news || {});
  try {
    const retry = [];
    for (let i = 0; i < ids.length; i += 4) {
      const r = await api("/api/news/translate", { method: "POST", body: { ids: ids.slice(i, i + 4) } });
      if (r.translations) Object.assign(S.newsZh, r.translations);
      if (r.missing?.length) retry.push(...r.missing);
      renderNews(S.news || {});
      if (S.newsShowOriginal) break;
    }
    if (retry.length && !S.newsShowOriginal) {
      await new Promise((resolve) => setTimeout(resolve, 800));
      for (let i = 0; i < retry.length; i += 4) {
        const r = await api("/api/news/translate", { method: "POST", body: { ids: retry.slice(i, i + 4) } });
        if (r.translations) Object.assign(S.newsZh, r.translations);
        renderNews(S.news || {});
      }
    }
    const missingCount = ids.filter((id) => !S.newsZh[id]).length;
    S.newsTranslateError = missingCount ? `${missingCount} 条暂未翻译` : "";
  } catch (e) {
    S.newsTranslateError = e.message || "翻译失败";
    throw e;
  } finally {
    S.newsTranslating = false;
    renderNews(S.news || {});
  }
}

async function loadNews() {
  if (S.newsLoading) return;
  S.newsLoading = true;
  try {
    const data = await api("/api/news?limit=60");
    S.news = data;
    if (data.translations) Object.assign(S.newsZh, data.translations);
    renderNews(data);
    translateNews(data.items || []).catch(() => {});
  } catch (e) {
    const status = $("newsStatus");
    if (status) status.textContent = "获取失败";
    const box = $("newsList");
    if (box) box.innerHTML = `<div class="news-empty">资讯加载失败：${escapeHtml(e.message)}</div>`;
  } finally {
    S.newsLoading = false;
  }
}

function renderNews(data) {
  const items = data?.items || [];
  const cat = S.newsCat || "all";
  const filtered = items.filter((item) => {
    if (cat === "all") return true;
    if (cat === "crypto_media") return item.category === "crypto_media" || item.category === "market";
    return item.category === cat || (item.tags || []).includes(cat);
  });
  const status = $("newsStatus");
  if (status) {
    const when = data?.last_refresh ? fmtHM(data.last_refresh) : "加载中";
    const translatedCount = filtered.filter((item) => S.newsZh[String(item.id || "")]?.title).length;
    const translateState = S.newsTranslating ? ` · 翻译 ${translatedCount}/${Math.min(filtered.length, 30)}` : "";
    status.textContent = `${filtered.length} 条 · ${when}${translateState}${S.newsTranslateError ? " · " + S.newsTranslateError : ""}`;
    status.title = data?.last_error || "";
  }
  const hint = $("newsHint");
  if (hint) {
    hint.textContent = S.newsTranslateError
      ? `翻译异常：${S.newsTranslateError}`
      : data?.last_error
        ? `部分源异常：${data.last_error.slice(0, 120)}`
        : "Cointelegraph · Decrypt · SEC · Fed · Ethereum Foundation · Blockworks · The Block";
  }
  const box = $("newsList");
  if (!box) return;
  if (!filtered.length) {
    box.innerHTML = `<div class="news-empty">暂无匹配资讯</div>`;
    return;
  }
  box.innerHTML = filtered.slice(0, 30).map((item) => {
    const impact = Number(item.impact || 0);
    const impactText = impact >= 4 ? "高影响" : impact >= 3 ? "中影响" : "低影响";
    const high = impact >= 4 ? " high" : "";
    const senti = Number(item.sentiment || 0);
    const sentiClass = senti > 0.05 ? " positive" : senti < -0.05 ? " negative" : "";
    const sentiText = senti > 0.05 ? `情绪 +${senti.toFixed(2)}` : senti < -0.05 ? `情绪 ${senti.toFixed(2)}` : "情绪中性";
    const tags = (item.tags || []).slice(0, 3).map((t) => `<span class="news-tag">${escapeHtml(t)}</span>`).join("");
    const translated = S.newsZh[String(item.id || "")] || {};
    const useZh = !S.newsShowOriginal && translated.title;
    const title = useZh ? translated.title : (item.title || "");
    const summary = useZh ? (translated.summary || item.summary || "") : (item.summary || "");
    const zhTag = useZh ? `<span class="news-tag news-zh">中文</span>` : "";
    return `<article class="news-item${high}">
      <div class="news-top">
        <span class="news-source">${escapeHtml(item.source || "未知来源")}</span>
        <span class="news-impact${high}">${impactText}</span>
      </div>
      <a class="news-title" href="${escapeHtml(item.url || "#")}" target="_blank" rel="noopener noreferrer">${escapeHtml(title)}</a>
      <div class="news-summary">${escapeHtml(summary.slice(0, 180))}</div>
      <div class="news-meta">
        <span>${fmtHM(item.published_at)}</span>
        <span class="news-sentiment${sentiClass}">${sentiText}</span>
        ${zhTag}${tags}
      </div>
    </article>`;
  }).join("");
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/* ============================== WebSocket ============================== */
function connectWS() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  try {
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    S.ws = ws;
    ws.onopen = () => { S.wsReady = true; };
    ws.onclose = () => {
      S.wsReady = false;
      $("wsStatus").className = "ws-status off";
      $("wsText").textContent = "重连中";
      setTimeout(connectWS, 2000);
    };
    ws.onerror = () => { S.wsReady = false; };
    ws.onmessage = (ev) => {
      if (typeof ev.data !== "string") return;
      try {
        const s = JSON.parse(ev.data);
        handleSnapshot(s);
      } catch (e) { /* 忽略非 JSON */ }
    };
  } catch (e) {
    setTimeout(connectWS, 3000);
  }
}

function handleSnapshot(s) {
  S.snapshot = s;
  if (s.symbol) setSymbolUI(s.symbol, s.base);
  renderHeader(s);
  if (s.signal) {
    renderSignal(s.signal, s.engine);
    renderStrategies(s.signal);
    if (s.signal.bar_time && s.signal.bar_time !== S.lastSignalBar) {
      S.lastSignalBar = s.signal.bar_time;
      if (s.engine && s.engine.interval === S.interval) scheduleAnalysisReload(1500);
    }
  }
  renderAccount(s.account, s.engine);
  renderGuide(s.signal, s.engine);
  renderAlerts(s.alerts);
  calcQuick();

  const maxId = (s.alerts || []).reduce((m, a) => Math.max(m, a.id), 0);
  if (S.lastAlertId && maxId > S.lastAlertId) {
    const fresh = s.alerts.filter((a) => a.id > S.lastAlertId);
    if (fresh.some((a) => a.level !== "info")) beep();
  }
  if (maxId > S.lastAlertId) S.lastAlertId = maxId;

  if (s.price) livePriceTick(s.price);
  syncOrderFromSignal(s.signal);
  updateCountdown(s);
}

function updateCountdown(s) {
  if (!s || !s.engine) return;
  const remain = Math.max(0, (s.engine.bar_close_in || 0) - (Date.now() / 1000 - s.ts));
  const mm = Math.floor(remain / 60), ss = Math.floor(remain % 60);
  $("sigCountdown").textContent = `${pad(mm)}:${pad(ss)}`;
}

function tickClock() {
  $("clock").textContent = `${pad(new Date().getHours())}:${pad(new Date().getMinutes())}:${pad(new Date().getSeconds())}`;
  if (S.snapshot) {
    updateCountdown(S.snapshot);
    const remain = Math.max(0, (S.snapshot.engine?.bar_close_in || 0) - (Date.now() / 1000 - S.snapshot.ts));
    if (remain <= 0.5 && S.snapshot.engine?.interval === S.interval) scheduleAnalysisReload(1200);
  }
  calcOrder();
}

async function pollFallback() {
  try {
    const [acc, sig] = await Promise.all([api("/api/account"), api("/api/signals")]);
    if (!S.snapshot) {
      S.snapshot = {
        ts: Math.floor(Date.now() / 1000), price: S.analysis?.price || 0,
        account: acc.paper, alerts: sig.alerts, signal: sig.signal,
        engine: S.cfg ? { ...S.cfg.engine, auto_note: "--" } : {},
      };
      handleSnapshot(S.snapshot);
    }
  } catch (e) { /* 静默 */ }
}

/* ============================== 下单 ============================== */
function syncOrderFromSignal(sig) {
  if (!sig || S.levelsDirty) return;
  if (sig.side === S.side && sig.stop_loss && sig.take_profit) {
    if (S.levelSide !== sig.side) {
      $("ordStop").value = Number(sig.stop_loss).toFixed(2);
      $("ordTp").value = Number(sig.take_profit).toFixed(2);
      S.levelSide = sig.side;
    }
    return;
  }
  if (S.levelSide !== S.side) fillLevelsFromAtr();
}

function fillLevelsFromAtr() {
  const a = S.analysis;
  const price = S.snapshot?.price || S.lastPrice;
  const atr = a && a.atr && a.atr.length ? a.atr[a.atr.length - 1] : null;
  if (!price || !atr || !S.cfg) return;
  const risk = S.cfg.risk;
  const dist = atr * Number(risk.stop_atr_mult);
  const long = S.side === "LONG";
  $("ordStop").value = (price + (long ? -1 : 1) * dist).toFixed(2);
  $("ordTp").value = (price + (long ? 1 : -1) * dist * Number(risk.tp_rr)).toFixed(2);
  S.levelSide = S.side;
  calcOrder();
}

function calcOrder() {
  const price = S.snapshot?.price || S.lastPrice || 0;
  const eq = S.snapshot?.account?.equity ?? (S.cfg ? S.cfg.paper.initial_balance : 0);
  const riskPct = Number($("ordRisk").value) || 0;
  const stop = Number($("ordStop").value) || 0;
  const lev = S.cfg ? Number(S.cfg.paper.leverage) : 3;
  const dist = Math.abs(price - stop);
  let qty = 0;
  if (price > 0 && dist > 0 && eq > 0) {
    qty = (eq * riskPct / 100) / dist;
    const cap = (eq * (S.cfg?.risk.max_leverage || 3)) / price;
    qty = Math.min(qty, cap);
  }
  const notional = qty * price;
  $("ordCalc").innerHTML =
    `预计 <b>${qty.toFixed(4)}</b> ${S.base} · 名义 ${fmt(notional, 0)} USDT · 保证金 ${fmt(notional / lev, 0)} USDT` +
    (dist ? `<br/><span class="muted">止损距离 ${fmt(dist)} (${(dist / price * 100).toFixed(2)}%)</span>` : `<br/><span class="muted">请填写止损价</span>`);
}

async function applyAutoTrade(checked, el) {
  try {
    await api("/api/config", { method: "PUT", body: { engine: { auto_trade: checked } } });
    S.cfg.engine.auto_trade = checked;
    $("cbAuto").checked = checked;
    $("cbAutoSimple").checked = checked;
    toast(checked ? "自动模拟交易已开启：只用虚拟资金，不会动真钱" : "自动模拟交易已关闭", "ok");
  } catch (err) {
    toast(err.message, "error");
    if (el) el.checked = !checked;
  }
}

async function submitOrder() {
  const btn = $("btnOrder");
  const stop = Number($("ordStop").value) || 0;
  const tp = Number($("ordTp").value) || 0;
  if (!stop) { toast("请先填写止损价（风控要求）", "error"); return; }
  btn.disabled = true; btn.innerHTML = `<span class="spin"></span> 提交中`;
  try {
    const r = await api("/api/paper/order", {
      method: "POST",
      body: {
        side: S.side, risk_pct: Number($("ordRisk").value) || 1,
        stop, tp: tp || null,
      },
    });
    toast(`已开仓 ${r.position.qty.toFixed(4)} ${S.base} @ ${fmt(r.position.entry_price)}`, "ok");
    if (S.snapshot) { S.snapshot.account = r.account; renderAccount(r.account); }
    scheduleAnalysisReload(800);
  } catch (e) {
    toast(e.message, "error");
  } finally {
    btn.disabled = false; btn.textContent = "模拟开仓";
  }
}

async function closeAll() {
  try {
    const r = await api("/api/paper/close", { method: "POST", body: {} });
    const pnl = r.closed.reduce((s, c) => s + c.pnl, 0);
    toast(`已平仓，盈亏 ${fmtSigned(pnl)} USDT`, "ok");
    if (S.snapshot) { S.snapshot.account = r.account; renderAccount(r.account); }
    scheduleAnalysisReload(800);
  } catch (e) { toast(e.message, "error"); }
}

/* ============================== 回测 ============================== */
function btPayload() {
  return {
    interval: $("btInterval").value,
    limit: Number($("btLimit").value) || 800,
    strategy: $("btStrategy").value,
    initial_equity: Number($("btEquity").value) || 10000,
    overrides: {
      threshold: Number($("btThreshold").value) || 38,
      risk_per_trade_pct: Number($("btRisk").value) || 1,
      stop_atr_mult: Number($("btStop").value) || 2,
      tp_rr: Number($("btRr").value) || 2,
      trailing_atr_mult: Number($("btTrail").value) || 0,
    },
  };
}

async function runBacktest() {
  const btn = $("btnBacktest");
  btn.disabled = true; const old = btn.textContent; btn.innerHTML = `<span class="spin"></span> 回测中`;
  $("btNote").textContent = "正在拉取历史 K 线并逐根撮合…";
  try {
    localStorage.setItem("eth.btInterval", $("btInterval").value);
    localStorage.setItem("eth.btStrategy", $("btStrategy").value);
    const r = await api("/api/backtest", { method: "POST", body: btPayload() });
    if (!r.ok) { $("btNote").textContent = r.error || "回测失败"; return; }
    S.btResult = r;
    renderBacktest(r);
  } catch (e) {
    $("btNote").textContent = "回测失败：" + e.message;
    toast(e.message, "error");
  } finally {
    btn.disabled = false; btn.textContent = old;
  }
}

function openResearchModal(id) {
  const modal = $(id);
  if (!modal) return;
  modal.classList.add("open");
  if (id === "backtestModal" && S.eqChart) {
    setTimeout(() => S.eqChart && S.eqChart.resize(), 120);
  }
  if (id === "validationModal" && typeof loadHistoryStatus === "function") {
    loadHistoryStatus();
  }
}

function closeResearchModal(id) {
  const modal = $(id);
  if (modal) modal.classList.remove("open");
}

async function simpleTest() {
  if (!S.cfg) { toast("配置还在加载，稍等一下", "error"); return; }
  $("btInterval").value = "1h";
  $("btLimit").value = "800";
  $("btStrategy").value = "composite";
  $("btEquity").value = S.cfg.paper.initial_balance;
  $("btThreshold").value = S.cfg.engine.threshold;
  $("btRisk").value = S.cfg.risk.risk_per_trade_pct;
  $("btStop").value = S.cfg.risk.stop_atr_mult;
  $("btRr").value = S.cfg.risk.tp_rr;
  $("btTrail").value = S.cfg.risk.trailing_atr_mult;
  await runBacktest();
  if (S.eqChart) S.eqChart.resize();
}

function renderBacktest(r) {
  const m = r.metrics;
  const L = S.mode === "beginner"
    ? { "总收益率": "赚了多少", "最大回撤": "最差亏损", "胜率": "赚钱概率", "盈亏比": "赚亏比例", "交易数": "交易次数", "夏普": "稳定性", "Calmar": "收益 / 回撤", "买入持有": "同期买入不动" }
    : {};
  const cards = [
    ["总收益率", fmtSigned(m.total_return_pct, 2, "%"), m.total_return_pct >= 0 ? "up" : "down"],
    ["最大回撤", "-" + fmt(m.max_drawdown_pct, 2) + "%", "down"],
    ["胜率", fmt(m.win_rate_pct, 1) + "%", ""],
    ["盈亏比", fmt(m.profit_factor, 2), ""],
    ["交易数", `${m.trades} / ${m.bars}根`, ""],
    ["夏普", fmt(m.sharpe, 2), ""],
    ["Calmar", fmt(m.calmar, 2), ""],
    ["买入持有", fmtSigned(m.buy_hold_pct, 2, "%"), m.buy_hold_pct >= 0 ? "up" : "down"],
  ];
  $("btMetrics").innerHTML = cards.map(([k, v, c]) =>
    `<div class="metric"><span>${L[k] || k}</span><b class="${c}">${v}</b></div>`).join("");

  const verdict = $("btSimpleVerdict");
  if (verdict) {
    const good = m.total_return_pct > 0 && m.profit_factor >= 1.05 && m.max_drawdown_pct <= 20;
    let text;
    if (m.trades < 5) {
      text = `只产生了 ${m.trades} 笔交易，样本太少，参考价值有限。可以换个周期再试。`;
    } else {
      text = `过去 ${m.bars} 根 ${String(r.interval).toUpperCase()} K 线：这套策略${m.total_return_pct >= 0 ? "赚了" : "亏了"} ${Math.abs(m.total_return_pct).toFixed(2)}%，` +
        `最大回撤 ${m.max_drawdown_pct.toFixed(2)}%，交易 ${m.trades} 次，胜率 ${m.win_rate_pct.toFixed(1)}%，盈亏比 ${m.profit_factor.toFixed(2)}。` +
        `同期买入不动是 ${fmtSigned(m.buy_hold_pct, 2, "%")}。`;
      text += good
        ? " 历史表现尚可，但过去不代表未来——先用模拟盘跑一周看看。"
        : " 历史表现一般或偏弱。可以到专业模式调参数，或先只观察信号、不急着下单。";
    }
    verdict.className = "bt-simple-verdict beginner-only " + (good ? "good" : m.total_return_pct < 0 ? "bad" : "");
    verdict.textContent = text;
  }

  const C = chartColors();
  const times = r.equity_curve.map((x) => fmtAxis(x[0], r.interval));
  const eq = r.equity_curve.map((x) => x[1]);
  let peak = -Infinity;
  const dd = eq.map((v) => { peak = Math.max(peak, v); return -((peak - v) / peak * 100); });
  S.eqChart.setOption({
    animation: false,
    backgroundColor: "transparent",
    textStyle: { color: C.text, fontSize: 11.5 },
    grid: [{ left: 64, right: 54, top: 26, bottom: 44 }],
    tooltip: {
      trigger: "axis", backgroundColor: C.tooltipBg, borderColor: C.tooltipBorder,
      textStyle: { color: C.text, fontSize: 12 },
      formatter: (ps) => {
        const i = ps[0].dataIndex;
        return `<div style="font-size:11px;color:var(--muted)">${times[i]}</div>
          <div>权益 <b>${fmt(eq[i])}</b></div>
          <div>回撤 <b style="color:var(--down)">${fmt(dd[i], 2)}%</b></div>`;
      },
    },
    legend: { show: false },
    xAxis: {
      type: "category", data: times, boundaryGap: false,
      axisLine: { lineStyle: { color: C.gridStrong } }, axisTick: { show: false },
      axisLabel: { color: C.label, fontSize: 11, hideOverlap: true },
    },
    yAxis: [
      { type: "value", scale: true, axisLabel: { color: C.label, fontSize: 11 }, splitLine: { lineStyle: { color: C.grid } } },
      { type: "value", scale: true, max: 0, axisLabel: { show: false }, splitLine: { show: false } },
    ],
    dataZoom: [{ type: "inside", start: 0, end: 100 }],
    series: [
      {
        name: "权益", type: "line", data: eq, showSymbol: false, smooth: true,
        lineStyle: { color: C.eq, width: 1.8 },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: C.eqA },
            { offset: 1, color: C.eqA0 },
          ]),
        },
        markLine: {
          silent: true, symbol: "none",
          lineStyle: { color: C.gridStrong, type: "dashed" },
          label: { color: C.label, fontSize: 11, formatter: "初始资金" },
          data: [{ yAxis: r.metrics.initial_equity }],
        },
      },
      {
        name: "回撤", type: "line", yAxisIndex: 1, data: dd, showSymbol: false,
        lineStyle: { color: C.dd, width: 1 },
        areaStyle: { color: C.ddFill },
      },
    ],
  }, { notMerge: true });

  const trades = (r.trades || []).slice().reverse();
  const rows = trades.map((t) => `
    <tr>
      <td class="side-${t.side}">${t.side === "LONG" ? "多" : "空"}</td>
      <td>${fmtFull(t.entry_time)}</td>
      <td>${fmtFull(t.exit_time)}</td>
      <td>${fmt(t.entry_price)}</td>
      <td>${fmt(t.exit_price)}</td>
      <td>${t.qty.toFixed(4)}</td>
      <td class="${t.pnl >= 0 ? "up" : "down"}">${fmtSigned(t.pnl)}</td>
      <td class="${t.pnl_pct >= 0 ? "up" : "down"}">${fmtSigned(t.pnl_pct, 2, "%")}</td>
      <td>${t.bars}</td>
      <td>${t.reason}</td>
    </tr>`).join("");
  $("btTable").innerHTML = trades.length ? `
    <table class="bt-table">
      <thead><tr><th>方向</th><th>开仓</th><th>平仓</th><th>开仓价</th><th>平仓价</th><th>数量</th><th>盈亏</th><th>收益率</th><th>K线</th><th>原因</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>` : `<div class="empty">区间内没有产生交易</div>`;

  $("btNote").textContent =
    `${r.strategy_label} · ${r.interval.toUpperCase()} · ${r.limit} 根（${fmtFull(r.from_ts)} → ${fmtFull(r.to_ts)}）· ` +
    `耗时 ${r.elapsed_ms}ms · 手续费 ${fmt(r.metrics.fees_paid)} · 平均持仓 ${r.metrics.avg_bars_held} 根 · 暴露 ${r.metrics.exposure_pct}%`;
  S.eqChart.resize();
}

async function runOptimize() {
  const btn = $("btnOptimize");
  btn.disabled = true; const old = btn.textContent; btn.innerHTML = `<span class="spin"></span> 寻优中`;
  $("btNote").textContent = "正在对 363 组参数组合做小网格搜索（约需数秒）…";
  try {
    const r = await api("/api/optimize", {
      method: "POST",
      body: {
        interval: $("btInterval").value,
        limit: Math.max(300, Number($("btLimit").value) || 800),
        strategy: $("btStrategy").value,
        initial_equity: Number($("btEquity").value) || 10000,
        objective: $("btObjective").value,
      },
    });
    if (!r.ok) { $("btNote").textContent = r.error || "寻优失败"; return; }
    renderOptimize(r);
  } catch (e) {
    $("btNote").textContent = "寻优失败：" + e.message;
    toast(e.message, "error");
  } finally {
    btn.disabled = false; btn.textContent = old;
  }
}

function renderOptimize(r) {
  const best = r.best;
  $("btMetrics").innerHTML = best ? [
    ["最优收益", fmtSigned(best.total_return_pct, 2, "%"), best.total_return_pct >= 0 ? "up" : "down"],
    ["最大回撤", "-" + fmt(best.max_drawdown_pct, 2) + "%", "down"],
    ["胜率", fmt(best.win_rate_pct, 1) + "%", ""],
    ["盈亏比", fmt(best.profit_factor, 2), ""],
    ["交易数", best.trades, ""],
    ["阈值", fmt(best.threshold, 0), ""],
    ["ATR止损", best.stop_atr_mult.toFixed(1) + "x", ""],
    ["盈亏比目标", best.tp_rr.toFixed(1), ""],
  ].map(([k, v, c]) => `<div class="metric"><span>${k}</span><b class="${c}">${v}</b></div>`).join("") : "";

  const rows = r.results.map((x, i) => `
    <tr class="${i === 0 ? "best" : ""}">
      <td>${i + 1}</td>
      <td>${x.threshold.toFixed(0)}</td>
      <td>${x.stop_atr_mult.toFixed(1)}</td>
      <td>${x.tp_rr.toFixed(1)}</td>
      <td>${x.trailing_atr_mult.toFixed(1)}</td>
      <td class="${x.total_return_pct >= 0 ? "up" : "down"}">${fmtSigned(x.total_return_pct, 1, "%")}</td>
      <td>${fmt(x.max_drawdown_pct, 1)}%</td>
      <td>${fmt(x.win_rate_pct, 0)}%</td>
      <td>${fmt(x.profit_factor, 2)}</td>
      <td>${x.trades}</td>
      <td class="up">${fmt(x.score, 2)}</td>
      <td><button class="btn ghost" data-apply="${i}">应用</button></td>
    </tr>`).join("");
  $("btTable").innerHTML = r.results.length ? `
    <table class="bt-table">
      <thead><tr><th>#</th><th>阈值</th><th>止损x</th><th>盈亏比</th><th>移动x</th><th>收益</th><th>回撤</th><th>胜率</th><th>PF</th><th>笔数</th><th>${r.objective}</th><th></th></tr></thead>
      <tbody>${rows}</tbody>
    </table>` : `<div class="empty">无满足条件的参数组合</div>`;

  $("btTable").querySelectorAll("[data-apply]").forEach((b) => {
    b.addEventListener("click", () => {
      const x = r.results[Number(b.dataset.apply)];
      $("btThreshold").value = x.threshold;
      $("btStop").value = x.stop_atr_mult;
      $("btRr").value = x.tp_rr;
      $("btTrail").value = x.trailing_atr_mult;
      toast("已填入最优参数，点击「运行回测」验证", "ok");
    });
  });

  $("btNote").textContent =
    `寻优目标：${r.objective} · 组合 ${r.grid_size} 组（有效 ${r.evaluated} 组）· 耗时 ${r.elapsed_ms}ms · ` +
    `${r.interval.toUpperCase()} ${r.limit} 根。${r.note || ""}`;
  S.eqChart.clear();
}

/* ============================== 设置弹窗 ============================== */
const CFG_LABELS = {
  "engine.enabled": "引擎启用", "engine.auto_trade": "自动交易（模拟盘）", "engine.interval": "信号周期",
  "engine.threshold": "信号阈值", "engine.exit_threshold": "退出迟滞阈值",
  "engine.regime_filter": "趋势/震荡自适应权重", "engine.trend_adx": "趋势模式 ADX",
  "engine.range_adx": "震荡模式 ADX", "engine.cooldown_bars": "开仓冷却（K线）",
  "engine.close_on_flat": "中性信号平仓", "engine.min_score_flip": "反向信号分差",
  "engine.mtf.enabled": "多周期状态机", "engine.mtf.bias_interval": "4h 方向周期",
  "engine.mtf.confirm_interval": "1h 确认周期", "engine.mtf.risk_interval": "15m 风险周期",
  "engine.mtf.require_confirmation_for_trade": "1h 确认约束交易",
  "engine.mtf.confirmation_bars": "确认 K 线数", "engine.mtf.zone_atr": "观察区 ATR",
  "engine.mtf.exit_atr": "失效区 ATR", "engine.mtf.bias_adx_min": "4h Bias ADX",
  "engine.mtf.min_provisional_bars": "临时 4h 最少 1h 根数",
  "engine.mtf.watch_timeout_bars": "观察超时（1h）", "engine.mtf.cooldown_bars": "失效冷却（1h）",
  "engine.mtf.failed_action_cooldown_bars": "连续失效冷却（1h）",
  "engine.mtf.failed_action_window_hours": "失效统计窗口（小时）",
  "engine.mtf.max_action_failures": "连续失效次数",
  "engine.mtf.risk_atr_lookback": "风险 ATR 回看根数", "engine.mtf.risk_atr_spike": "风险 ATR 放大倍数",
  "engine.mtf.risk_veto": "15m 风险否决操作",
  "engine.mtf.risk_cooldown_sec": "15m 风险冷却（秒）", "engine.mtf.stale_repeat_sec": "行情异常重复（秒）",
  "engine.mtf.stale_after_sec": "行情延迟确认（秒）", "engine.mtf.recovery_confirm_sec": "恢复确认（秒）",
  "notify.events.watch": "通知观察区", "notify.events.actionable": "通知可操作",
  "notify.events.invalidated": "通知失效", "notify.events.risk": "通知 15m 风险",
  "notify.events.data_stale": "通知行情异常",
  "risk.risk_per_trade_pct": "单笔风险 %", "risk.max_leverage": "最大杠杆", "risk.stop_atr_mult": "ATR 止损倍数",
  "risk.tp_rr": "盈亏比", "risk.trailing_atr_mult": "移动止损 ATR", "risk.fee_rate": "手续费率",
  "risk.slippage_bps": "滑点（bps）", "risk.max_daily_loss_pct": "日亏损上限 %",
  "paper.initial_balance": "初始资金", "paper.leverage": "模拟杠杆",
  "live.enabled": "实盘启用", "live.api_key": "API Key", "live.api_secret": "API Secret",
  "live.leverage": "实盘杠杆", "live.max_contracts": "单笔最大张数", "live.allow_no_stop": "允许无止损",
  "alerts.price_upper": "价格上限告警（0=关）", "alerts.price_lower": "价格下限告警（0=关）",
  "alerts.rsi_upper": "RSI 超买阈值", "alerts.rsi_lower": "RSI 超卖阈值",
  "alerts.signal_alert": "信号翻转告警", "alerts.sound": "声音提醒",
  "notify.enabled": "启用 Server酱", "notify.min_level": "推送级别", "notify.sendkey": "SendKey",
  "notify.email.enabled": "启用邮件通知", "notify.email.action_reminders": "操作提醒", "notify.email.legacy_weakening": "旧版评分减弱提醒", "notify.email.smtp_host": "SMTP 服务器",
  "notify.email.smtp_port": "SMTP 端口", "notify.email.security": "SMTP 加密",
  "notify.email.username": "邮箱账号", "notify.email.password": "邮箱授权码",
  "notify.email.from": "发件人", "notify.email.to": "收件人（逗号分隔）",
  "strategies.trend.fast": "快线 EMA", "strategies.trend.slow": "慢线 EMA",
  "strategies.trend.trend_filter": "趋势过滤 EMA", "strategies.trend.adx_min": "ADX 门槛",
  "strategies.macd.fast": "MACD 快", "strategies.macd.slow": "MACD 慢", "strategies.macd.signal": "MACD 信号",
  "strategies.rsi.period": "RSI 周期", "strategies.rsi.oversold": "超卖", "strategies.rsi.overbought": "超买",
  "strategies.rsi.bb_period": "布林周期", "strategies.rsi.bb_std": "布林倍数",
  "strategies.breakout.lookback": "突破回看根数", "strategies.breakout.vol_mult": "量能确认倍数",
  "strategies.momentum.obv_period": "OBV 斜率周期", "strategies.momentum.roc_period": "ROC 周期",
  "strategies.momentum.vol_period": "量能均线周期",
};
const STRAT_DESC = {
  trend: "EMA 趋势跟随", macd: "MACD 动能", rsi: "RSI 均值回归",
  breakout: "区间突破", momentum: "量价动能",
};

function fieldHtml(path, value) {
  const label = CFG_LABELS[path] || path;
  if (path === "engine.interval" || path === "engine.mtf.bias_interval" ||
      path === "engine.mtf.confirm_interval" || path === "engine.mtf.risk_interval") {
    const opts = Object.keys(SEC).map((iv) =>
      `<option value="${iv}" ${iv === value ? "selected" : ""}>${iv.toUpperCase()}</option>`).join("");
    return `<label>${label}<select class="select" data-path="${path}" data-type="text">${opts}</select></label>`;
  }
  if (path === "notify.min_level") {
    const items = [["info", "全部"], ["signal", "信号及以上"], ["warn", "告警及以上"], ["risk", "仅风险"]];
    const opts = items.map(([v, t]) =>
      `<option value="${v}" ${v === value ? "selected" : ""}>${t}</option>`).join("");
    return `<label>${label}<select class="select" data-path="${path}" data-type="text">${opts}</select></label>`;
  }
  if (path === "notify.email.security") {
    const items = [["ssl", "SSL（QQ 465）"], ["starttls", "STARTTLS（587）"], ["none", "不加密"]];
    const opts = items.map(([v, t]) =>
      `<option value="${v}" ${v === value ? "selected" : ""}>${t}</option>`).join("");
    return `<label>${label}<select class="select" data-path="${path}" data-type="text">${opts}</select></label>`;
  }
  const secret = path === "notify.sendkey" || path === "notify.email.password";
  if (secret && typeof value === "string" && value.includes("••")) value = "";
  if (typeof value === "boolean") {
    return `<label class="check" style="flex-direction:row;align-items:center;gap:7px;padding-top:14px">
      <input type="checkbox" data-path="${path}" data-type="bool" ${value ? "checked" : ""}/> ${label}</label>`;
  }
  if (typeof value === "number") {
    return `<label>${label}<input type="number" step="any" data-path="${path}" data-type="number" value="${value}"/></label>`;
  }
  const isSecret = path.includes("api_secret") || path.includes("api_key") || path === "notify.email.password";
  return `<label>${label}<input type="${isSecret ? "password" : "text"}" data-path="${path}" data-type="text" value="${escapeHtml(value ?? "")}" placeholder="${isSecret ? "留空不修改" : ""}"/></label>`;
}

function renderSettings() {
  const cfg = S.cfg;
  if (!cfg) return;
  const engineKeys = ["enabled", "auto_trade", "interval", "threshold", "exit_threshold",
    "regime_filter", "trend_adx", "range_adx", "cooldown_bars", "min_score_flip", "close_on_flat"];
  const riskKeys = ["risk_per_trade_pct", "max_leverage", "stop_atr_mult", "tp_rr", "trailing_atr_mult",
    "fee_rate", "slippage_bps", "max_daily_loss_pct"];
  const alertKeys = ["price_upper", "price_lower", "rsi_upper", "rsi_lower", "signal_alert", "sound"];
  const paperKeys = ["initial_balance", "leverage"];
  const liveKeys = ["enabled", "api_key", "api_secret", "leverage", "max_contracts", "allow_no_stop"];

  let html = `<div class="cfg-group"><h4>引擎</h4><div class="cfg-grid">`;
  html += engineKeys.map((k) => fieldHtml(`engine.${k}`, cfg.engine[k])).join("");
  html += `</div></div>`;

  const mtfKeys = ["enabled", "bias_interval", "confirm_interval", "risk_interval",
    "require_confirmation_for_trade", "confirmation_bars", "zone_atr", "exit_atr",
    "bias_adx_min", "min_provisional_bars", "watch_timeout_bars", "cooldown_bars",
    "failed_action_cooldown_bars", "failed_action_window_hours", "max_action_failures",
    "risk_atr_lookback", "risk_atr_spike", "risk_veto", "risk_cooldown_sec",
    "stale_after_sec", "recovery_confirm_sec", "stale_repeat_sec"];
  html += `<div class="cfg-group pro-only"><h4>多周期状态机</h4><div class="cfg-grid">`;
  html += mtfKeys.map((k) => fieldHtml(`engine.mtf.${k}`, cfg.engine.mtf?.[k] ?? "")).join("");
  html += `</div><div class="hint" style="padding-top:8px">4h 定方向，1h 确认，15m 只做风险提示。默认只影响通知；开启“1h 确认约束交易”前请先跑影子验证。</div></div>`;

  html += `<div class="cfg-group pro-only"><h4>策略与权重</h4><div class="cfg-grid">`;
  for (const key of Object.keys(cfg.strategies)) {
    const st = cfg.strategies[key];
    html += fieldHtml(`strategies.${key}.enabled`, st.enabled);
    html += fieldHtml(`strategies.${key}.weight`, st.weight);
  }
  html += `</div>`;
  for (const key of Object.keys(cfg.strategies)) {
    const st = cfg.strategies[key];
    html += `<div class="cfg-sub">${STRAT_DESC[key] || key}</div><div class="cfg-grid">`;
    html += Object.keys(st).filter((k) => k !== "enabled" && k !== "weight")
      .map((k) => fieldHtml(`strategies.${key}.${k}`, st[k])).join("");
    html += `</div>`;
  }
  html += `</div>`;

  html += `<div class="cfg-group pro-only"><h4>风控</h4><div class="cfg-grid">`;
  html += riskKeys.map((k) => fieldHtml(`risk.${k}`, cfg.risk[k])).join("");
  html += `</div></div>`;

  html += `<div class="cfg-group"><h4>告警</h4><div class="cfg-grid">`;
  html += alertKeys.map((k) => fieldHtml(`alerts.${k}`, cfg.alerts[k])).join("");
  html += `</div></div>`;

  html += `<div class="cfg-group"><h4>模拟账户</h4><div class="cfg-grid">`;
  html += paperKeys.map((k) => fieldHtml(`paper.${k}`, cfg.paper[k])).join("");
  html += `</div></div>`;

  const eventKeys = ["watch", "actionable", "invalidated", "risk", "data_stale"];
  html += `<div class="cfg-group"><h4>多周期通知事件</h4><div class="cfg-grid">`;
  html += eventKeys.map((k) => fieldHtml(`notify.events.${k}`, cfg.notify.events?.[k] ?? false)).join("");
  html += `</div></div>`;

  html += `<div class="cfg-group"><h4>邮件通知 · 操作提醒</h4><div class="cfg-grid">`;
  const emailKeys = ["enabled", "action_reminders", "legacy_weakening", "smtp_host", "smtp_port", "security", "username", "password", "from", "to"];
  html += emailKeys.map((k) => fieldHtml(`notify.email.${k}`, cfg.notify.email[k] ?? "")).join("");
  html += `</div><div style="display:flex;align-items:center;gap:10px;margin-top:10px;flex-wrap:wrap">`;
  html += `<button type="button" class="btn ghost small" id="btnTestEmail">发送测试邮件</button>`;
  html += `<span class="hint" id="emailTestStatus"></span></div>`;
  html += `<div class="hint" style="padding-top:8px">方向变动始终发送；“操作提醒”还会发送动能减弱、止损止盈、价格/RSI 和风控告警。QQ 邮箱请使用 SMTP 授权码，不是登录密码。</div></div>`;

  html += `<div class="cfg-group pro-only"><h4>实盘（Gate API · 默认关闭）</h4><div class="cfg-grid">`;
  html += liveKeys.map((k) => {
    if (k === "api_key" && cfg.live.api_key) {
      return `<label>API Key<input type="password" data-path="live.api_key" data-type="text" value="${escapeHtml(cfg.live.api_key)}" placeholder="留空不修改"/></label>`;
    }
    if (k === "api_secret" && cfg.live.has_secret) {
      return `<label>API Secret<input type="password" data-path="live.api_secret" data-type="text" value="" placeholder="留空不修改"/></label>`;
    }
    return fieldHtml(`live.${k}`, cfg.live[k] ?? "");
  }).join("");
  html += `</div><div class="hint" style="padding:8px 0 0">实盘下单必须人工点击确认，策略引擎不会自动调用实盘接口。首次建议 1 张测试。</div></div>`;

  $("settingsForm").innerHTML = html;
  $("btnTestEmail")?.addEventListener("click", testEmail);
}

function collectSettings() {
  const patch = {};
  $("settingsForm").querySelectorAll("[data-path]").forEach((el) => {
    const path = el.dataset.path.split(".");
    const type = el.dataset.type;
    let value;
    if (type === "bool") value = el.checked;
    else if (type === "number") {
      value = Number(el.value);
      if (Number.isNaN(value)) return;
    } else value = el.value;
    let cur = patch;
    for (let i = 0; i < path.length - 1; i++) {
      cur[path[i]] = cur[path[i]] || {};
      cur = cur[path[i]];
    }
    cur[path[path.length - 1]] = value;
  });
  return patch;
}

async function testEmail() {
  const btn = $("btnTestEmail");
  const status = $("emailTestStatus");
  if (!btn || !status) return;
  btn.disabled = true;
  const old = btn.textContent;
  btn.textContent = "发送中…";
  status.textContent = "";
  try {
    const saved = await api("/api/config", { method: "PUT", body: collectSettings() });
    S.cfg = saved.config;
    const r = await api("/api/notify/email/test", { method: "POST", body: {} });
    if (!r.ok) throw new Error(r.error || "测试邮件发送失败");
    status.textContent = `已发送至 ${r.to || "配置邮箱"}，请检查收件箱`;
    toast("测试邮件已发送", "ok");
  } catch (e) {
    status.textContent = e.message;
    toast("邮件测试失败：" + e.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
}

async function saveSettings() {
  const btn = $("btnSaveSettings");
  btn.disabled = true; const old = btn.textContent; btn.innerHTML = `<span class="spin"></span> 保存中`;
  try {
    const patch = collectSettings();
    const r = await api("/api/config", { method: "PUT", body: patch });
    S.cfg = r.config;
    $("settingsModal").classList.remove("open");
    toast("配置已保存并生效", "ok");
    await loadConfig();
    S.stratCacheKey = "";
    await loadAnalysis();
  } catch (e) {
    toast("保存失败：" + e.message, "error");
  } finally {
    btn.disabled = false; btn.textContent = old;
  }
}

/* ============================== 事件绑定 ============================== */
function bindEvents() {
  $("btnRefresh").addEventListener("click", () => loadAnalysis().catch((e) => toast(e.message, "error")));
  $("cbEma").addEventListener("change", (e) => {
    S.overlay.ema = e.target.checked;
    localStorage.setItem("eth.ema", S.overlay.ema ? "1" : "0");
    if (S.analysis) renderChart(S.analysis);
  });
  $("cbBoll").addEventListener("change", (e) => {
    S.overlay.boll = e.target.checked;
    localStorage.setItem("eth.boll", S.overlay.boll ? "1" : "0");
    if (S.analysis) renderChart(S.analysis);
  });
  $("cbEma200").addEventListener("change", (e) => {
    S.overlay.ema200 = e.target.checked;
    localStorage.setItem("eth.ema200", S.overlay.ema200 ? "1" : "0");
    if (S.analysis) renderChart(S.analysis);
  });
  $("oscSelect").addEventListener("change", (e) => {
    S.osc = e.target.value;
    localStorage.setItem("eth.osc", S.osc);
    if (S.analysis) renderChart(S.analysis);
  });

  $("sideSeg").querySelectorAll("button").forEach((b) => {
    b.addEventListener("click", () => {
      S.side = b.dataset.side;
      S.levelsDirty = false;
      S.levelSide = null;
      $("sideSeg").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      $("btnOrder").textContent = S.side === "LONG" ? "模拟开多" : "模拟开空";
      $("btnOrder").className = "btn block " + (S.side === "LONG" ? "primary" : "danger");
      fillLevelsFromAtr();
      calcOrder();
    });
  });
  ["ordRisk", "ordStop", "ordTp"].forEach((id) => {
    $(id).addEventListener("input", () => {
      if (id !== "ordRisk") S.levelsDirty = true;
      calcOrder();
    });
  });
  $("btnOrder").addEventListener("click", submitOrder);
  $("btnCloseAll").addEventListener("click", closeAll);
  $("btnReset").addEventListener("click", async () => {
    if (!confirm("重置模拟账本？将清空持仓、成交与权益曲线，且不可恢复。")) return;
    try {
      await api("/api/paper/reset", { method: "POST", body: {} });
      toast("模拟账本已重置", "ok");
      await loadAnalysis(true);
      const acc = await api("/api/account");
      if (S.snapshot) { S.snapshot.account = acc.paper; renderAccount(acc.paper); }
    } catch (e) { toast(e.message, "error"); }
  });
  $("posBox").addEventListener("click", async (ev) => {
    const btn = ev.target.closest("[data-close]");
    if (!btn) return;
    try {
      const r = await api("/api/paper/close", { method: "POST", body: { id: Number(btn.dataset.close) } });
      toast(`已平仓，盈亏 ${fmtSigned(r.closed[0].pnl)} USDT`, "ok");
      if (S.snapshot) { S.snapshot.account = r.account; renderAccount(r.account); }
    } catch (e) { toast(e.message, "error"); }
  });

  $("cbEngine").addEventListener("change", async (e) => {
    try {
      await api("/api/config", { method: "PUT", body: { engine: { enabled: e.target.checked } } });
      S.cfg.engine.enabled = e.target.checked;
      toast(e.target.checked ? "信号引擎已启用" : "信号引擎已暂停", "ok");
    } catch (err) { toast(err.message, "error"); }
  });
  $("cbAuto").addEventListener("change", (e) => applyAutoTrade(e.target.checked, e.target));
  $("cbAutoSimple").addEventListener("change", (e) => applyAutoTrade(e.target.checked, e.target));
  $("btnSound").addEventListener("click", () => {
    S.sound = !S.sound;
    localStorage.setItem("eth.sound", S.sound ? "1" : "0");
    $("btnSound").textContent = S.sound ? "声音 开" : "声音 关";
  });
  $("btnAck").addEventListener("click", async () => {
    await api("/api/alerts/ack", { method: "POST", body: {} });
    $("alertList").dataset.hash = "";
    toast("已全部标记为已读", "ok");
  });

  $("btnNewsTranslate").addEventListener("click", () => {
    S.newsShowOriginal = !S.newsShowOriginal;
    $("btnNewsTranslate").textContent = S.newsShowOriginal ? "看中文" : "看原文";
    renderNews(S.news || {});
    if (!S.newsShowOriginal) translateNews((S.news?.items || [])).catch(() => {});
  });
  document.querySelectorAll("#newsFilters button").forEach((b) => {
    b.addEventListener("click", () => {
      S.newsCat = b.dataset.newsCat || "all";
      document.querySelectorAll("#newsFilters button").forEach((x) => x.classList.toggle("active", x === b));
      renderNews(S.news || {});
    });
  });
  $("btnNewsRefresh").addEventListener("click", async () => {
    const btn = $("btnNewsRefresh");
    btn.disabled = true;
    btn.textContent = "刷新中…";
    try {
      await api("/api/news/refresh", { method: "POST", body: {} });
      await loadNews();
      toast("资讯已刷新", "ok");
    } catch (e) {
      toast("资讯刷新失败：" + e.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "刷新";
    }
  });

  $("btnOpenBacktest").addEventListener("click", () => openResearchModal("backtestModal"));
  $("btnOpenValidation").addEventListener("click", () => openResearchModal("validationModal"));
  $("btnCloseBacktest").addEventListener("click", () => closeResearchModal("backtestModal"));
  $("btnCloseValidation").addEventListener("click", () => closeResearchModal("validationModal"));
  ["backtestModal", "validationModal"].forEach((id) => {
    $(id).addEventListener("click", (e) => {
      if (e.target === $(id)) closeResearchModal(id);
    });
  });
  $("btnBacktest").addEventListener("click", runBacktest);
  $("btnOptimize").addEventListener("click", runOptimize);
  $("btnSimpleTest").addEventListener("click", simpleTest);

  document.querySelectorAll("#sideTabs button").forEach((b) => {
    b.addEventListener("click", () => setSideTab(b.dataset.sideTab));
  });
  document.querySelectorAll("#modeSwitch button").forEach((b) => {
    b.addEventListener("click", () => setMode(b.dataset.mode));
  });
  document.querySelectorAll("#quickSide button").forEach((b) => {
    b.addEventListener("click", () => setQSide(b.dataset.qside));
  });
  document.querySelectorAll("#riskSeg button").forEach((b) => {
    b.addEventListener("click", () => {
      S.riskPreset = Number(b.dataset.risk);
      document.querySelectorAll("#riskSeg button").forEach((x) => x.classList.toggle("active", x === b));
      calcQuick();
    });
  });
  $("btnQuickTrade").addEventListener("click", quickTrade);
  $("strategyList").addEventListener("click", (e) => {
    if (S.mode !== "beginner") return;
    const card = e.target.closest(".strat");
    if (card) card.classList.toggle("open");
  });

  $("btnHelp").addEventListener("click", openGlossary);
  $("symbolBtn").addEventListener("click", openSymbolModal);
  $("btnCloseSymbol").addEventListener("click", closeSymbolModal);
  $("symbolModal").addEventListener("click", (e) => { if (e.target === $("symbolModal")) closeSymbolModal(); });
  $("symbolSearch").addEventListener("input", (e) => renderSymbolList(e.target.value, S.symCat || "all", S.symSort || "vol"));
  $("symSort").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-sort]");
    if (!b) return;
    S.symSort = b.dataset.sort;
    document.querySelectorAll("#symSort button").forEach((x) => x.classList.toggle("active", x === b));
    renderSymbolList($("symbolSearch").value, S.symCat || "all", S.symSort);
  });
  $("symCats").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-cat]");
    if (!b) return;
    S.symCat = b.dataset.cat;
    document.querySelectorAll("#symCats button").forEach((x) => x.classList.toggle("active", x === b));
    renderSymbolList($("symbolSearch").value, S.symCat, S.symSort || "vol");
  });
  $("symbolList").addEventListener("click", (e) => {
    const row = e.target.closest("[data-sym]");
    if (row) switchSymbol(row.dataset.sym);
  });
  $("symbolList").addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    const row = e.target.closest("[data-sym]");
    if (row) switchSymbol(row.dataset.sym);
  });
  $("btnWelcomeStart").addEventListener("click", () => closeWelcome(true));
  $("btnWelcomeGlossary").addEventListener("click", () => { closeWelcome(true); openGlossary(); });
  $("btnCloseGlossary").addEventListener("click", closeGlossary);
  $("btnGlossaryStart").addEventListener("click", closeGlossary);
  ["welcomeModal", "glossaryModal"].forEach((id) => {
    $(id).addEventListener("click", (e) => { if (e.target === $(id)) $(id).classList.remove("open"); });
  });

  $("btnSettings").addEventListener("click", () => {
    renderSettings();
    $("settingsModal").classList.add("open");
  });
  $("btnCloseSettings").addEventListener("click", () => $("settingsModal").classList.remove("open"));
  $("settingsModal").addEventListener("click", (e) => {
    if (e.target === $("settingsModal")) $("settingsModal").classList.remove("open");
  });
  $("btnSaveSettings").addEventListener("click", saveSettings);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      $("settingsModal").classList.remove("open");
      $("welcomeModal").classList.remove("open");
      $("glossaryModal").classList.remove("open");
      $("symbolModal").classList.remove("open");
      $("backtestModal").classList.remove("open");
      $("validationModal").classList.remove("open");
    }
  });
}

init();






