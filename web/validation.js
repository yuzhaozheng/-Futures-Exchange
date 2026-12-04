/* ============================== Phase 2 验证面板 ============================== */
function setProgress(id, pct) {
  const el = $(id);
  if (el) el.style.width = `${Math.min(100, Math.max(0, pct))}%`;
}

async function pollJob(jobId, statusEl, progressEl, onDone) {
  const st = statusEl ? $(statusEl) : null;
  for (let i = 0; i < 600; i++) {
    try {
      const job = await api(`/api/job/${jobId}`);
      if (st) st.textContent = job.message || job.status;
      setProgress(progressEl, job.progress || 0);
      if (job.status === "done") { onDone(job.result); return; }
      if (job.status === "error") { toast(job.error || "任务失败", "error"); if (st) st.textContent = "失败"; return; }
    } catch (e) {
      toast(e.message, "error");
      return;
    }
    await new Promise((r) => setTimeout(r, 700));
  }
  toast("任务超时，请稍后查看结果", "error");
}

async function loadHistoryStatus() {
  try {
    const r = await api("/api/history/status");
    const mine = (r.items || []).filter((x) => x.symbol === S.symbol);
    const el = $("histStatus");
    if (!el) return;
    if (!mine.length) { el.textContent = "本地无缓存"; return; }
    const cur = mine.find((x) => x.interval === S.interval);
    if (!cur) { el.textContent = `已缓存 ${mine.map((x) => `${x.interval}:${x.bars}`).join(" ")}`; return; }
    el.textContent = `${cur.bars} / ${cur.max_bars} 根 · ${fmtFull(cur.from_ts)} 起`;
  } catch (e) { /* 静默 */ }
}

async function syncHistory() {
  const btn = $("btnSyncHistory");
  btn.disabled = true;
  try {
    const r = await api("/api/history/sync", {
      method: "POST",
      body: { symbol: S.symbol, interval: $("valInterval").value, target_bars: Number($("valTarget").value) || 8760 },
    });
    await pollJob(r.job_id, "histStatus", "histProgress", (res) => {
      toast(`同步完成：${res.bars} 根${res.truncated ? "（已到上限）" : ""}`, "ok");
      loadHistoryStatus();
    });
  } catch (e) { toast(e.message, "error"); }
  finally { btn.disabled = false; }
}

function renderWalkForward(r) {
  const box = $("wfVerdict");
  const agg = r.aggregate;
  let s = r.summary || {};
  if (agg && agg.mode === "fixed") {
    box.className = "val-verdict " + (agg.verdict === "stable" ? "stable" : "unstable");
    box.textContent = agg.verdict_text;
    const rows = (r.windows || []).map((w) => {
      const ws = w.summary || {};
      return `<tr>
        <td>${w.train_bars}/${w.test_bars}/${w.step_bars}</td>
        <td>${ws.segments ?? "--"}</td>
        <td>${ws.profitable_segments ?? "--"}/${ws.segments ?? "--"}</td>
        <td class="${(ws.median_return || 0) >= 0 ? "up" : "down"}">${fmtSigned(ws.median_return, 2, "%")}</td>
        <td>${fmtSigned(ws.worst_return, 2, "%")}</td>
      </tr>`;
    }).join("");
    $("wfTable").innerHTML = `<table class="val-table"><thead><tr><th>训练/测试/步进</th><th>段数</th><th>盈利段</th><th>中位</th><th>最差</th></tr></thead><tbody>${rows}</tbody></table>`;
    return;
  }
  if (agg) {
    box.className = "val-verdict " + (agg.verdict === "stable" ? "stable" : "unstable");
    box.textContent = agg.verdict_text;
    const rows = (r.windows || []).map((w) => {
      const ws = w.summary || {};
      return `<tr>
        <td>${w.train_bars}/${w.test_bars}/${w.step_bars}</td>
        <td>${ws.segments ?? "--"}</td>
        <td>${ws.profitable_segments ?? "--"}/${ws.segments ?? "--"}</td>
        <td class="${(ws.median_return || 0) >= 0 ? "up" : "down"}">${fmtSigned(ws.median_return, 2, "%")}</td>
        <td>${fmtSigned(ws.worst_return, 2, "%")}</td>
        <td>${((ws.param_stability || 0) * 100).toFixed(0)}%</td>
        <td>${ws.verdict ?? "--"}</td>
      </tr>`;
    }).join("");
    $("wfTable").innerHTML = `<table class="val-table"><thead><tr><th>训练/测试/步进</th><th>段数</th><th>盈利段</th><th>中位</th><th>最差</th><th>参数稳定</th><th>判定</th></tr></thead><tbody>${rows}</tbody></table>`;
    return;
  }
  box.className = "val-verdict " + (s.verdict || "");
  box.textContent = r.ok
    ? `${s.verdict_text} 样本外 ${s.profitable_segments}/${s.segments} 段盈利 · 中位数 ${fmtSigned(s.median_return, 2, "%")} · 最差 ${fmtSigned(s.worst_return, 2, "%")} · 参数稳定度 ${(s.param_stability * 100).toFixed(0)}%`
    : (r.error || "验证失败");

  const rows = (r.segments || []).map((x) => {
    const p = x.params || {};
    return `<tr>
      <td>#${x.index}</td>
      <td>${fmtFull(x.test_from)} ~ ${fmtFull(x.test_to)}</td>
      <td>${p.threshold ?? "--"} / ${p.stop_atr_mult ?? "--"} / ${p.tp_rr ?? "--"}</td>
      <td class="${(x.test.return || 0) >= 0 ? "up" : "down"}">${fmtSigned(x.test.return, 2, "%")}</td>
      <td>${fmt(x.test.dd, 2)}%</td>
      <td>${x.test.trades}</td>
      <td>${fmt(x.test.profit_factor, 2)}</td>
    </tr>`;
  }).join("");
  $("wfTable").innerHTML = rows
    ? `<table class="val-table"><thead><tr><th>段</th><th>测试区间</th><th>阈值/止损/盈亏比</th><th>收益</th><th>回撤</th><th>交易</th><th>盈亏比</th></tr></thead><tbody>${rows}</tbody></table>`
    : "";
}

async function runWalkForward() {
  const btn = $("btnWalkForward");
  btn.disabled = true;
  $("wfVerdict").textContent = "准备中…";
  try {
    const r = await api("/api/walkforward", {
      method: "POST",
      body: {
        symbol: S.symbol, interval: $("valInterval").value,
        strategy: $("valStrategy").value,
        multi: $("valMulti").checked,
        mode: $("valMode").value,
        train_bars: Number($("valTrain").value) || 4000,
        test_bars: Number($("valTest").value) || 800,
        step_bars: Number($("valStep").value) || 800,
      },
    });
    await pollJob(r.job_id, null, "wfProgress", renderWalkForward);
  } catch (e) { toast(e.message, "error"); }
  finally { btn.disabled = false; }
}

function renderMonteCarlo(r) {
  if (!r.ok) { $("mcResult").textContent = r.error || "模拟失败"; return; }
  const x = r.results;
  const vals = x.distribution || [];
  const bins = 24;
  const lo = Math.min(...vals, x.actual_return_pct);
  const hi = Math.max(...vals, x.actual_return_pct);
  const counts = new Array(bins).fill(0);
  vals.forEach((v) => { counts[Math.min(bins - 1, Math.floor((v - lo) / (hi - lo || 1) * bins))]++; });
  const mx = Math.max(...counts, 1);
  const actualBin = Math.min(bins - 1, Math.floor((x.actual_return_pct - lo) / (hi - lo || 1) * bins));
  const bars = counts.map((c, i) =>
    `<i class="${i === actualBin ? "actual" : lo + (hi - lo) * i / bins < 0 ? "neg" : ""}" style="height:${Math.max(1, c / mx * 100)}%" title="${(lo + (hi - lo) * i / bins).toFixed(1)}%"></i>`).join("");
  $("mcResult").innerHTML = `
    <div class="histogram">${bars}</div>
    <div>${x.interpretation}</div>
    <div>实际 <b>${fmtSigned(x.actual_return_pct, 2, "%")}</b> · 分位 <b>${x.actual_percentile}%</b> · 盈利概率 <b>${(x.win_probability * 100).toFixed(0)}%</b> · 5% 分位 <b>${fmtSigned(x.p5_return_pct, 2, "%")}</b> · 95% 分位 <b>${fmtSigned(x.p95_return_pct, 2, "%")}</b></div>`;
}

async function runMonteCarlo() {
  const btn = $("btnMonteCarlo");
  btn.disabled = true;
  try {
    const r = await api("/api/montecarlo", {
      method: "POST",
      body: {
        symbol: S.symbol, interval: $("valInterval").value,
        strategy: $("valStrategy").value,
        runs: Number($("mcRuns").value) || 200, limit: 800, mode: $("mcMode").value,
      },
    });
    await pollJob(r.job_id, "mcStatus", "mcProgress", renderMonteCarlo);
  } catch (e) { toast(e.message, "error"); }
  finally { btn.disabled = false; }
}

function renderSensitivity(r) {
  if (!r.ok) { $("sensResult").textContent = r.error || "扫描失败"; return; }
  const best = r.best;
  const points = r.points || [];
  const lo = Math.min(...points.map((p) => p.score));
  const hi = Math.max(...points.map((p) => p.score));
  const rows = points.map((p) => {
    const w = (p.score - lo) / (hi - lo || 1) * 100;
    const isBest = best && p.x === best.x;
    return `<div class="sens-row"><span>${p.x}</span><i class="${isBest ? "best" : ""}" style="width:${Math.max(2, w)}%"></i><span style="width:auto;text-align:left">${fmt(p.score, 2)} · ${p.trades}笔</span></div>`;
  }).join("");
  $("sensResult").innerHTML = `<div>${r.note}</div>${rows}`;
}

async function runSensitivity() {
  const btn = $("btnSensitivity");
  btn.disabled = true;
  $("sensStatus").textContent = "扫描中…";
  try {
    const r = await api("/api/sensitivity", {
      method: "POST",
      body: { symbol: S.symbol, interval: $("valInterval").value, strategy: $("valStrategy").value, param: $("sensParam").value, limit: 800 },
    });
    renderSensitivity(r);
    $("sensStatus").textContent = "完成";
  } catch (e) { toast(e.message, "error"); $("sensStatus").textContent = "失败"; }
  finally { btn.disabled = false; }
}

function bindValidationEvents() {
  const sel = $("valInterval");
  if (!sel) return;
  sel.innerHTML = Object.keys(SEC).map((iv) => `<option value="${iv}" ${iv === (S.cfg?.engine.interval || "4h") ? "selected" : ""}>${iv.toUpperCase()}</option>`).join("");
  $("btnSyncHistory").addEventListener("click", syncHistory);
  $("btnWalkForward").addEventListener("click", runWalkForward);
  $("btnMonteCarlo").addEventListener("click", runMonteCarlo);
  $("btnSensitivity").addEventListener("click", runSensitivity);
  loadHistoryStatus();
}

// 独立初始化：脚本位于 body 末尾，DOM 已就绪
bindValidationEvents();
