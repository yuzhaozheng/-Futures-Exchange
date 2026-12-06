"""验证模块：滚动样本外（Walk-Forward）、蒙特卡洛、参数敏感性。

依赖 Phase 1 的共享规则（rules.py）与回测函数（backtest.py）。
所有计算都是 CPU 密集，由 main.py 放到 asyncio.to_thread 里执行。
"""
from __future__ import annotations

import copy
import logging
import math
import random
from typing import Any, Callable, Optional, Sequence

from . import strategies as st
from .backtest import run_backtest, optimize

log = logging.getLogger("validation")


def _cfg_with(cfg: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(cfg)
    for k in ("threshold", "cooldown_bars", "min_score_flip", "close_on_flat"):
        if k in params:
            out["engine"][k] = params[k]
    for k in ("stop_atr_mult", "tp_rr", "trailing_atr_mult", "risk_per_trade_pct"):
        if k in params:
            out["risk"][k] = params[k]
    return out


def walk_forward(
    candles: Sequence[dict[str, Any]],
    cfg: dict[str, Any],
    strategy: str = "composite",
    train_bars: int = 4000,
    test_bars: int = 800,
    step_bars: int = 800,
    warmup_bars: int = 250,
    initial_equity: float = 10000.0,
    interval: str = "1h",
    max_combos: int = 200,
    progress: Optional[Callable[[float, str], None]] = None,
) -> dict[str, Any]:
    """滚动样本外：每段只在训练窗口寻优，冻结参数后在未见过的测试窗口评估。"""
    n = len(candles)
    train_bars = max(600, int(train_bars))
    test_bars = max(200, int(test_bars))
    step_bars = max(100, int(step_bars))
    need = train_bars + test_bars + warmup_bars
    if n < need:
        return {
            "ok": False,
            "error": f"数据不足：需要至少 {need} 根，当前 {n} 根。请同步更长历史或缩短训练窗口。",
            "segments": [], "summary": {},
        }

    def report(pct: float, msg: str) -> None:
        if progress:
            try:
                progress(min(100.0, max(0.0, pct)), msg)
            except Exception:  # noqa: BLE001
                pass

    segments: list[dict[str, Any]] = []
    offset = 0
    seg_idx = 0
    total = max(1, (n - need) // step_bars + 1)

    while offset + train_bars + test_bars <= n:
        train = candles[offset: offset + train_bars]
        test = candles[offset + train_bars: offset + train_bars + test_bars]

        # 1) 训练段寻优（复用 optimize 的 200 组网格）
        opt = optimize(
            train, cfg, strategy=strategy, initial_equity=initial_equity,
            interval=interval, objective="calmar", min_trades=4,
            max_combos=max_combos,
        )
        if opt.get("ok") and opt.get("best"):
            best = opt["best"]
            params = {
                "threshold": best["threshold"],
                "stop_atr_mult": best["stop_atr_mult"],
                "tp_rr": best["tp_rr"],
                "trailing_atr_mult": best["trailing_atr_mult"],
            }
            in_sample = {
                "return": best.get("total_return_pct"), "dd": best.get("max_drawdown_pct"),
                "trades": best.get("trades"), "sharpe": best.get("sharpe"),
            }
        else:
            # 训练段没有满足条件的参数：不强行挑，标记为无解并跳过该段
            params = {}
            in_sample = None

        # 2) 参数冻结到测试段（测试段前 warmup 根只预热不出信号）
        seg_cfg = _cfg_with(cfg, params)
        r = run_backtest(
            test, seg_cfg, strategy=strategy, initial_equity=initial_equity,
            interval=interval, warmup_bars=warmup_bars,
        )
        m = r.get("metrics", {})
        segments.append({
            "index": seg_idx,
            "train_from": train[0]["t"], "train_to": train[-1]["t"],
            "test_from": test[0]["t"], "test_to": test[-1]["t"],
            "params": params,
            "in_sample": in_sample,
            "test": {
                "return": m.get("total_return_pct"), "dd": m.get("max_drawdown_pct"),
                "trades": m.get("trades"), "win_rate": m.get("win_rate_pct"),
                "profit_factor": m.get("profit_factor"), "sharpe": m.get("sharpe"),
            },
            "equity_curve": r.get("equity_curve", []),
        })
        seg_idx += 1
        report(95 * seg_idx / total, f"第 {seg_idx}/{total} 段完成")
        offset += step_bars

    return _wf_summary(segments, "ok")


def _wf_summary(segments: list[dict[str, Any]], status: str) -> dict[str, Any]:
    if not segments:
        return {
            "ok": False, "error": "没有生成任何样本外分段", "segments": [], "summary": {},
        }
    rets = [float(s["test"]["return"] or 0) for s in segments]
    profits = sum(1 for r in rets if r > 0)
    prof_rate = profits / len(rets)
    sorted_rets = sorted(rets)
    median = sorted_rets[len(sorted_rets) // 2]
    worst = sorted_rets[0]

    # 参数稳定性：允许落在同一参数平台内的小幅漂移，避免网格边界造成假阴性。
    tolerances = {
        "threshold": 5.0,
        "stop_atr_mult": 0.5,
        "tp_rr": 0.5,
        "trailing_atr_mult": 1.0,
    }
    stable_pairs = 0
    pairs = 0
    for a, b in zip(segments, segments[1:]):
        if not a["params"] or not b["params"]:
            continue
        pairs += 1
        similar = True
        for key, tol in tolerances.items():
            av, bv = a["params"].get(key), b["params"].get(key)
            if av is None or bv is None or abs(float(av) - float(bv)) > tol:
                similar = False
                break
        if similar:
            stable_pairs += 1
    param_stability = (stable_pairs / pairs) if pairs else 0.0

    if prof_rate >= 0.6 and median > 0 and worst > -10 and param_stability >= 0.4:
        verdict = "stable"
        verdict_text = "样本外表现较稳定：多数分段盈利，参数没有明显漂移。"
    elif prof_rate >= 0.5 and median > 0:
        verdict = "unstable"
        verdict_text = "样本外结果不稳定：整体略盈利但分段差异大，参数存在漂移。"
    else:
        verdict = "unstable"
        verdict_text = "样本外表现不佳：多数分段亏损，当前参数很可能过拟合，不建议实盘。"

    return {
        "ok": True,
        "segments": segments,
        "summary": {
            "segments": len(segments),
            "profitable_segments": profits,
            "profitable_rate": round(prof_rate, 3),
            "median_return": round(median, 2),
            "worst_return": round(worst, 2),
            "param_stability": round(param_stability, 3),
            "verdict": verdict,
            "verdict_text": verdict_text,
        },
    }


DEFAULT_WINDOWS = [(3000, 600, 600), (4000, 800, 800), (5000, 1000, 1000)]


def walk_forward_multi(
    candles: Sequence[dict[str, Any]],
    cfg: dict[str, Any],
    strategy: str = "composite",
    windows: Optional[Sequence[Sequence[int]]] = None,
    warmup_bars: int = 250,
    initial_equity: float = 10000.0,
    interval: str = "4h",
    max_combos: int = 96,
    progress: Optional[Callable[[float, str], None]] = None,
) -> dict[str, Any]:
    """多窗口聚合：同一份数据用多组 train/test/step 切分，全部通过才判 stable。

    单次切分很容易「换一组就从 stable 变 unstable」，这是判定脆弱，不是策略稳定。
    """
    n = len(candles)
    presets = list(windows or DEFAULT_WINDOWS)
    usable = [tuple(map(int, w)) for w in presets
              if len(w) == 3 and n >= w[0] + w[1] + warmup_bars + 50]
    if not usable:
        return {"ok": False, "error": f"数据不足：{n} 根，至少需要 {min(w[0]+w[1] for w in presets)+warmup_bars} 根", "windows": [], "aggregate": {}}

    def report(pct: float, msg: str) -> None:
        if progress:
            try:
                progress(min(100.0, max(0.0, pct)), msg)
            except Exception:  # noqa: BLE001
                pass

    per: list[dict[str, Any]] = []
    for idx, (tr, te, stp) in enumerate(usable):
        sub_cb = None
        if progress:
            def sub_cb(p, m, idx=idx, total=len(usable)):
                report((idx + p / 100.0) / total * 100.0, f"窗口 {idx+1}/{total}：{m}")
        r = walk_forward(
            candles, cfg, strategy=strategy,
            train_bars=tr, test_bars=te, step_bars=stp,
            warmup_bars=warmup_bars, initial_equity=initial_equity,
            interval=interval, max_combos=max_combos, progress=sub_cb,
        )
        per.append({
            "train_bars": tr, "test_bars": te, "step_bars": stp,
            "ok": bool(r.get("ok")),
            "summary": r.get("summary", {}),
            "segments": r.get("segments", []),
            "error": r.get("error", ""),
        })
        report((idx + 1) / len(usable) * 100.0, f"窗口 {idx+1}/{len(usable)} 完成")

    ok_ones = [p for p in per if p["ok"] and p["summary"]]
    if not ok_ones:
        return {"ok": False, "error": "所有窗口都没有生成有效分段", "windows": per, "aggregate": {}}

    rates = [p["summary"]["profitable_rate"] for p in ok_ones]
    medians = sorted(p["summary"]["median_return"] for p in ok_ones)
    worst = min(p["summary"]["worst_return"] for p in ok_ones)
    stabs = [p["summary"]["param_stability"] for p in ok_ones]
    all_stable = all(p["summary"]["verdict"] == "stable" for p in ok_ones)
    mean_rate = sum(rates) / len(rates)
    med = medians[len(medians) // 2]
    mean_stab = sum(stabs) / len(stabs)

    if len(ok_ones) < 2:
        verdict = "insufficient"
        text = "可用窗口不足 2 组，无法做聚合判定；请同步更长历史。"
    elif all_stable and mean_rate >= 0.55 and med > 0 and worst > -12 and mean_stab >= 0.4:
        verdict = "stable"
        text = (f"多窗口聚合通过：{len(ok_ones)} 组切分全部稳定，平均盈利段 {mean_rate*100:.0f}%，"
                f"中位收益 {med:+.2f}%，最差 {worst:+.2f}%。")
    else:
        verdict = "unstable"
        reasons = []
        if not all_stable:
            reasons.append(f"{sum(1 for p in ok_ones if p['summary']['verdict']=='stable')}/{len(ok_ones)} 组窗口稳定")
        if mean_rate < 0.55:
            reasons.append(f"平均盈利段仅 {mean_rate*100:.0f}%")
        if med <= 0:
            reasons.append(f"中位收益 {med:+.2f}%")
        if worst <= -12:
            reasons.append(f"最差段 {worst:+.2f}%")
        if mean_stab < 0.4:
            reasons.append(f"平均参数稳定度 {mean_stab:.0%}")
        text = "多窗口聚合未通过：" + "、".join(reasons) + "。当前策略不具备稳定样本外优势。"

    report(100, "聚合判定完成")
    return {
        "ok": True,
        "strategy": strategy,
        "windows": per,
        "aggregate": {
            "windows": len(ok_ones),
            "all_stable": all_stable,
            "mean_profitable_rate": round(mean_rate, 3),
            "median_of_medians": round(med, 2),
            "worst_return": round(worst, 2),
            "mean_param_stability": round(mean_stab, 3),
            "verdict": verdict,
            "verdict_text": text,
        },
        # 兼容前端旧表格：给出最后一个窗口的分段
        "segments": per[-1]["segments"],
        "summary": per[-1]["summary"],
    }


def walk_forward_fixed(
    candles: Sequence[dict[str, Any]],
    cfg: dict[str, Any],
    strategy: str = "composite",
    windows: Optional[Sequence[Sequence[int]]] = None,
    warmup_bars: int = 250,
    initial_equity: float = 10000.0,
    interval: str = "4h",
    progress: Optional[Callable[[float, str], None]] = None,
) -> dict[str, Any]:
    """固定参数多窗口验证：不逐段寻优，用同一组参数在所有样本外窗口评估。

    逐段寻优会引入参数漂移（每段选到不同的最优），固定参数才反映「一次性选定后长期使用」的真实表现。
    """
    n = len(candles)
    presets = list(windows or DEFAULT_WINDOWS)
    usable = [tuple(map(int, w)) for w in presets if len(w) == 3 and n >= w[0] + w[1] + warmup_bars + 50]
    if not usable:
        return {"ok": False, "error": f"数据不足：{n} 根，至少需要 {min(w[0]+w[1] for w in presets)+warmup_bars} 根", "windows": [], "aggregate": {}}

    def report(pct: float, msg: str) -> None:
        if progress:
            try:
                progress(min(100.0, max(0.0, pct)), msg)
            except Exception:  # noqa: BLE001
                pass

    per: list[dict[str, Any]] = []
    all_rets: list[float] = []
    for idx, (tr, te, stp) in enumerate(usable):
        rets: list[float] = []
        segs: list[dict[str, Any]] = []
        off = 0
        while off + tr + te <= n:
            test = candles[off + tr: off + tr + te]
            r = run_backtest(test, cfg, strategy=strategy, initial_equity=initial_equity,
                             interval=interval, warmup_bars=warmup_bars)
            if r.get("ok"):
                m = r["metrics"]
                rets.append(float(m.get("total_return_pct") or 0))
                segs.append({
                    "test_from": test[0]["t"], "test_to": test[-1]["t"],
                    "return": m.get("total_return_pct"),
                    "dd": m.get("max_drawdown_pct"),
                    "trades": m.get("trades"),
                })
            off += stp
        all_rets += rets
        subs = [x["return"] for x in segs]
        per.append({
            "train_bars": tr, "test_bars": te, "step_bars": stp,
            "segments": segs,
            "summary": {
                "segments": len(segs),
                "profitable_segments": sum(1 for x in rets if x > 0),
                "profitable_rate": round(sum(1 for x in rets if x > 0) / len(rets), 3) if rets else 0,
                "median_return": round(_median(subs), 2) if subs else 0,
                "worst_return": round(min(subs), 2) if subs else 0,
            },
        })
        report((idx + 1) / len(usable) * 100.0, f"窗口 {idx+1}/{len(usable)} 完成")

    if not all_rets:
        return {"ok": False, "error": "没有生成有效分段", "windows": per, "aggregate": {}}

    prof = sum(1 for x in all_rets if x > 0)
    rate = prof / len(all_rets)
    med = _median(all_rets)
    worst = min(all_rets)
    if rate >= 0.6 and med > 0 and worst > -12:
        verdict = "stable"
        text = (f"固定参数多窗口通过：{prof}/{len(all_rets)} 段盈利（{rate*100:.0f}%），"
                f"中位 {med:+.2f}%，最差 {worst:+.2f}%。")
    else:
        reasons = []
        if rate < 0.6:
            reasons.append(f"盈利段仅 {rate*100:.0f}%")
        if med <= 0:
            reasons.append(f"中位 {med:+.2f}%")
        if worst <= -12:
            reasons.append(f"最差 {worst:+.2f}%")
        verdict = "unstable"
        text = "固定参数多窗口未通过：" + "、".join(reasons) + "。"

    return {
        "ok": True,
        "mode": "fixed",
        "strategy": strategy,
        "windows": per,
        "aggregate": {
            "mode": "fixed",
            "segments": len(all_rets),
            "profitable_segments": prof,
            "profitable_rate": round(rate, 3),
            "median_return": round(med, 2),
            "worst_return": round(worst, 2),
            "verdict": verdict,
            "verdict_text": text,
        },
        "segments": per[-1]["segments"] if per else [],
        "summary": per[-1]["summary"] if per else {},
    }


def _median(vals: Sequence[float]) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    return s[len(s) // 2]


def monte_carlo(
    trades: Sequence[dict[str, Any]],
    equity_curve: Sequence[list[float]],
    candles: Optional[Sequence[dict[str, Any]]] = None,
    cfg: Optional[dict[str, Any]] = None,
    strategy: str = "composite",
    interval: str = "1h",
    runs: int = 200,
    mode: str = "bootstrap",
    initial_equity: float = 10000.0,
    warmup_bars: int = 250,
    progress: Optional[Callable[[float, str], None]] = None,
) -> dict[str, Any]:
    """蒙特卡洛：bootstrap 抽样交易 或 K 线路径扰动，回答"收益是不是运气"。

    - bootstrap: 有放回地抽取 N 笔交易，得到收益分布（顺序打乱在复利下数学等价，
      不产生波动，因此改用有放回抽样）——检验"样本内这笔收益是否依赖少数大赚交易"。
    - candles: 对历史 close 加小幅噪声重跑回测——检验"收益是否依赖特定价格路径"。
    """
    runs = max(20, min(1000, int(runs)))
    if not trades:
        return {"ok": False, "error": "没有可模拟的交易", "results": {}}

    def report(pct: float, msg: str) -> None:
        if progress:
            try:
                progress(min(100.0, max(0.0, pct)), msg)
            except Exception:  # noqa: BLE001
                pass

    pnls = [float(t.get("pnl") or 0) for t in trades]
    actual = float(equity_curve[-1][1]) if equity_curve else initial_equity
    actual_ret = (actual / initial_equity - 1.0) * 100.0

    finals: list[float] = []
    if mode == "bootstrap":
        # 有放回抽样 N 笔交易；pnl 是固定 USDT，最终权益 = 初始 + Σ抽样pnl
        n = len(pnls)
        for i in range(runs):
            sample = [pnls[random.randrange(n)] for _ in range(n)]
            finals.append(initial_equity + sum(sample))
            if i % 20 == 0:
                report(100 * i / runs, f"第 {i+1}/{runs} 次")
    elif mode == "candles":
        if candles is None or cfg is None:
            return {"ok": False, "error": "K 线扰动模式需要 candles 与 cfg", "results": {}}
        # 保持 OHLC 关系：按同一比例扰动 o/h/l/c 与成交量
        for i in range(runs):
            noisy = []
            for bar in candles:
                noise = 1.0 + random.uniform(-0.003, 0.003)
                b = dict(bar)
                for k in ("o", "h", "l", "c"):
                    b[k] = float(bar[k]) * noise
                b["v"] = float(bar.get("v") or 0) * (1.0 + random.uniform(-0.1, 0.1))
                noisy.append(b)
            r = run_backtest(noisy, cfg, strategy, initial_equity, interval,
                             warmup_bars=warmup_bars)
            eq = r.get("metrics", {}).get("final_equity", initial_equity) if r.get("ok") else initial_equity
            finals.append(float(eq))
            if i % 5 == 0:
                report(100 * i / runs, f"第 {i+1}/{runs} 次")
    else:
        return {"ok": False, "error": f"未知蒙特卡洛模式 {mode}", "results": {}}

    finals.sort()
    pos = sum(1 for f in finals if f > initial_equity)
    below = sum(1 for f in finals if f < actual)
    percentile = 100.0 * below / len(finals) if finals else 50.0
    n = len(finals)
    def q(p: float) -> float:
        return finals[min(n - 1, int(n * p))]

    if mode == "bootstrap":
        if percentile >= 75:
            interp = (f"实际收益位于抽样分布前 {100 - percentile:.0f}%：少数大赚交易贡献显著，"
                      "收益对个别运气依赖较高。")
        elif percentile <= 25:
            interp = (f"实际收益位于抽样分布后 {percentile:.0f}%：当前具体交易 selection 拖累表现，"
                      "随机抽同样多的交易反而更好。")
        else:
            interp = (f"实际收益位于抽样分布中部（第 {percentile:.0f} 百分位）：收益主要来自单笔期望，"
                      "对特定几笔大赚的依赖不高。")
    else:
        if percentile >= 75:
            interp = "实际收益优于多数扰动路径：策略对价格噪声较敏感，存在路径依赖。"
        elif percentile <= 25:
            interp = "实际收益弱于多数扰动路径：当前价格路径对策略不利，但策略本身期望尚可。"
        else:
            interp = "实际收益接近扰动分布中部：收益对小幅价格路径变化不敏感，稳健性尚可。"

    report(100, "完成")
    return {
        "ok": True,
        "results": {
            "mode": mode,
            "runs": runs,
            "actual_return_pct": round(actual_ret, 2),
            "median_return_pct": round((q(0.5) / initial_equity - 1) * 100, 2),
            "p5_return_pct": round((q(0.05) / initial_equity - 1) * 100, 2),
            "p95_return_pct": round((q(0.95) / initial_equity - 1) * 100, 2),
            "win_probability": round(pos / runs, 3),
            "actual_percentile": round(percentile, 1),
            "interpretation": interp,
            "distribution": [round((f / initial_equity - 1) * 100, 2) for f in finals],
        },
    }


def sensitivity(
    candles: Sequence[dict[str, Any]],
    cfg: dict[str, Any],
    strategy: str = "composite",
    param: str = "threshold",
    initial_equity: float = 10000.0,
    interval: str = "1h",
    warmup_bars: int = 250,
) -> dict[str, Any]:
    """单参数扫描：判断最优点是稳定平台还是过拟合尖峰。"""
    grids = {
        "threshold": [25 + 2 * i for i in range(16)],
        "stop_atr_mult": [round(1.2 + 0.2 * i, 1) for i in range(11)],
        "tp_rr": [round(1.2 + 0.2 * i, 1) for i in range(11)],
    }
    if param not in grids:
        return {"ok": False, "error": f"不支持的参数 {param}", "points": []}
    # 复用指标上下文，只改一个参数
    ctx = st.build_context(candles, cfg)
    points = []
    for val in grids[param]:
        c2 = _cfg_with(cfg, {param: val})
        r = run_backtest(candles, c2, strategy, initial_equity, interval, ctx=ctx,
                         warmup_bars=warmup_bars)
        m = r.get("metrics", {})
        points.append({
            "x": val,
            "score": m.get("calmar", 0),
            "return": m.get("total_return_pct", 0),
            "dd": m.get("max_drawdown_pct", 0),
            "trades": m.get("trades", 0),
        })
    valid = [p for p in points if p["trades"] >= 3]
    best = max(valid, key=lambda p: p["score"]) if valid else None
    if best:
        idx = points.index(best)
        neighbors = [p["score"] for p in points[max(0, idx - 1): idx + 2]]
        spread = max(neighbors) - min(neighbors)
        plateau = spread < max(1.0, abs(best["score"]) * 0.5)
        note = "最优点附近分数接近，处于稳定平台区。" if plateau else "最优点是尖峰，邻近参数表现明显更差，过拟合风险高。"
    else:
        note = "没有足够交易数的参数点。"
    return {
        "ok": True, "param": param, "points": points, "best": best,
        "plateau": bool(best and spread < max(1.0, abs(best["score"]) * 0.5)) if best else False,
        "note": note,
    }
