"""回测引擎：单仓位、事件驱动、逐根 K 线撮合，含手续费/滑点/盘中止损止盈。

规则（避免未来函数）：
- 第 i 根 K 线收盘产生信号 → 第 i+1 根开盘成交（含滑点）
- 盘中止损/止盈用该根 K 线 high/low 判定，止损优先（保守假设）
- 仓位 = 权益 × 单笔风险% ÷ 止损距离，并受最大杠杆约束
- 同一时间只持有一个方向
"""
from __future__ import annotations

import copy
import math
import time
from dataclasses import dataclass, asdict
from typing import Any, Optional, Sequence

from . import rules as R
from . import signals as sg
from . import strategies as st

INTERVAL_SECONDS = {
    "1m": 60, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "4h": 14400, "8h": 28800, "1d": 86400,
}

STRATEGY_LABELS = {
    "composite": "综合策略",
    "gated": "门控策略（4x 高周期 + 状态机）",
    "trend": "EMA 趋势跟随",
    "macd": "MACD 动能",
    "rsi": "RSI 均值回归",
    "breakout": "区间突破",
    "momentum": "量价动能",
}


@dataclass
class Trade:
    side: str
    entry_time: int
    exit_time: int
    entry_price: float
    exit_price: float
    qty: float
    notional: float
    pnl: float
    pnl_pct: float
    fee: float
    bars: int
    reason: str
    entry_score: float


def _apply(cfg: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(cfg)
    for key, value in (overrides or {}).items():
        if key in ("threshold", "cooldown_bars"):
            out["engine"][key] = value
        elif key in out["risk"]:
            out["risk"][key] = value
        elif key in out["strategies"].get("trend", {}):
            out["strategies"]["trend"][key] = value
        elif key == "initial_equity":
            pass
        else:
            out["risk"][key] = value
    return out


def run_backtest(
    candles: Sequence[dict[str, Any]],
    cfg: dict[str, Any],
    strategy: str = "composite",
    initial_equity: float = 10000.0,
    interval: str = "5m",
    ctx: Optional[dict[str, Any]] = None,
    allow_short: bool = True,
    warmup_bars: int = 250,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    n = len(candles)
    if n < 40:
        return {"ok": False, "error": "K 线数量不足（至少 40 根）", "trades": [],
                "metrics": {}, "equity_curve": [], "markers": []}

    ctx = ctx if ctx is not None else st.build_context(candles, cfg)
    risk = cfg["risk"]
    thr = float(cfg["engine"]["threshold"])
    fee_rate = float(risk["fee_rate"])
    slip = float(risk["slippage_bps"]) / 10000.0
    stop_mult = float(risk["stop_atr_mult"])
    tp_rr = float(risk["tp_rr"])
    trail_mult = float(risk["trailing_atr_mult"])
    risk_pct = float(risk["risk_per_trade_pct"]) / 100.0
    max_lev = float(risk["max_leverage"])

    gate_stats: dict[str, Any] = {}
    if strategy == "gated":
        gate = sg.gate_series(candles, ctx, interval)
        sides = gate["sides"]
        scores = gate["scores"]
        gate_stats = gate["stats"]
    else:
        scores = st.series_for(ctx, cfg, strategy)
        sides = st.direction_series(scores, cfg, allow_short=allow_short)

    closes, highs, lows, times = ctx["closes"], ctx["highs"], ctx["lows"], ctx["times"]
    atr = ctx["atr"]

    balance = float(initial_equity)
    equity_curve: list[list[float]] = []
    trades: list[Trade] = []
    pos: Optional[dict[str, Any]] = None
    pending_entry = 0
    pending_exit: Optional[str] = None
    peak_equity = initial_equity
    max_dd = 0.0
    exposure = 0
    fee_total = 0.0

    # 预热：ATR 可用 + EMA200 等长周期指标稳定后才允许产生信号。
    # 与实时引擎的「只交易已收盘 K 线」一致，但额外要求指标充分预热。
    atr_start = next((i for i in range(n) if atr[i] is not None), n)
    warm = max(0, int(warmup_bars))
    start = max(atr_start, warm)
    if start >= n - 2:
        return {"ok": False,
                "error": f"有效数据不足：需要至少 {warm} 根预热 + 2 根交易 K 线（当前 {n} 根）",
                "trades": [], "metrics": {}, "equity_curve": [], "markers": []}

    # 与实时引擎一致的风控状态
    cooldown_bars = int(cfg["engine"].get("cooldown_bars", 0))
    min_score_flip = float(cfg["engine"].get("min_score_flip", 0))
    close_on_flat = bool(cfg["engine"].get("close_on_flat", True))
    max_daily_loss_pct = float(risk.get("max_daily_loss_pct", 6.0))
    last_entry_idx: Optional[int] = None
    cur_day_key = ""
    day_start_equity: Optional[float] = None
    daily_paused = False
    rules_applied = ["warmup", "cooldown", "min_score_flip", "daily_loss",
                     "trailing_stop", "slippage", "stop_priority"]

    def _enter(i: int, direction: int, score: float) -> None:
        nonlocal balance, pos
        bar = candles[i]
        raw = float(bar["o"])
        price = raw * (1 + slip) if direction > 0 else raw * (1 - slip)
        a = atr[i - 1] if i > 0 and atr[i - 1] is not None else atr[i]
        if a is None or a <= 0:
            return
        stop_dist = a * stop_mult
        eq = balance
        qty = (eq * risk_pct) / stop_dist if stop_dist > 0 else 0.0
        notional = qty * price
        cap = eq * max_lev
        if notional > cap:
            qty = cap / price
            notional = cap
        if qty <= 0:
            return
        fee = notional * fee_rate
        balance -= fee
        sl, tp = R.build_protection(
            "LONG" if direction > 0 else "SHORT", price, a, stop_mult, tp_rr,
        )
        pos = {
            "dir": direction,
            "qty": qty,
            "entry": price,
            "entry_time": int(times[i]),
            "entry_idx": i,
            "sl": sl,
            "tp": tp,
            "trail": 0.0,
            "extreme": price,
            "entry_fee": fee,
            "entry_score": score,
            "entry_notional": notional,
            "stop_is_trail": False,
        }

    def _exit(i: int, price: float, reason: str) -> None:
        nonlocal balance, pos, fee_total
        if pos is None:
            return
        d = pos["dir"]
        qty = pos["qty"]
        pnl_gross = (price - pos["entry"]) * qty * d
        fee = abs(price * qty) * fee_rate
        balance += pnl_gross - fee
        fee_total += pos["entry_fee"] + fee
        pnl = pnl_gross - fee - pos["entry_fee"]
        pnl_pct = pnl / max(1e-9, balance - pnl) * 100.0
        trades.append(Trade(
            side="LONG" if d > 0 else "SHORT",
            entry_time=pos["entry_time"],
            exit_time=int(times[i]),
            entry_price=round(pos["entry"], 4),
            exit_price=round(price, 4),
            qty=round(qty, 6),
            notional=round(pos["entry_notional"], 2),
            pnl=round(pnl, 2),
            pnl_pct=round(pnl_pct, 2),
            fee=round(pos["entry_fee"] + fee, 4),
            bars=i - pos["entry_idx"],
            reason=reason,
            entry_score=round(pos["entry_score"], 1),
        ))
        pos = None

    for i in range(start, n):
        bar = candles[i]
        o, h, l, c = float(bar["o"]), float(bar["h"]), float(bar["l"]), float(bar["c"])

        # 1) 上一根收盘信号在开盘执行（含止损优先与滑点，复用共享函数）
        if pos is not None and pending_exit:
            px = R.close_slip(o, pos["dir"], float(risk["slippage_bps"]))
            _exit(i, px, pending_exit)
            pending_exit = None
        # FLIP：pending_exit 在同根先平仓，随后 pending_entry 同根反手开仓
        if pos is None and pending_entry != 0:
            _enter(i, pending_entry, scores[i - 1])
            if pos is not None:
                last_entry_idx = i
            pending_entry = 0

        # 2) 盘中止损/止盈（共享判定，止损优先）
        if pos is not None:
            hit = R.check_stop_tp(
                "LONG" if pos["dir"] > 0 else "SHORT",
                c, h, l, pos["sl"], pos["tp"], float(risk["slippage_bps"]),
                open_price=o,
            )
            if hit:
                reason, px = hit
                if reason == "止损" and pos["stop_is_trail"]:
                    reason = "移动止损"
                _exit(i, px, reason)
                last_entry_idx = None

        # 3) 收盘结算权益 + 日亏守卫（与实时引擎同规则）
        unreal = (c - pos["entry"]) * pos["qty"] * pos["dir"] if pos else 0.0
        equity = balance + unreal
        equity_curve.append([int(times[i]), round(equity, 2)])
        # 回撤同时考虑盘内最差权益；只按收盘算会低估真实风险。
        best_intrabar = equity
        worst_intrabar = equity
        if pos is not None:
            if pos["dir"] > 0:
                best_intrabar = balance + (h - pos["entry"]) * pos["qty"]
                worst_intrabar = balance + (l - pos["entry"]) * pos["qty"]
            else:
                best_intrabar = balance + (pos["entry"] - l) * pos["qty"]
                worst_intrabar = balance + (pos["entry"] - h) * pos["qty"]
        peak_equity = max(peak_equity, best_intrabar, equity)
        if peak_equity > 0:
            max_dd = max(max_dd, (peak_equity - min(worst_intrabar, equity)) / peak_equity * 100.0)
        dk = R.day_key(times[i])
        if dk != cur_day_key:
            cur_day_key = dk
            day_start_equity = equity
            daily_paused = False
        if day_start_equity and day_start_equity > 0:
            dd_pct = (1.0 - equity / day_start_equity) * 100.0
            if dd_pct >= max_daily_loss_pct:
                daily_paused = True

        if pos is not None:
            exposure += 1
            # 4) 移动止损（共享函数，下一根生效）
            if trail_mult > 0 and atr[i] is not None:
                new_stop, moved = R.update_trailing(
                    "LONG" if pos["dir"] > 0 else "SHORT",
                    pos["extreme"], h, l, atr[i], trail_mult, pos["sl"],
                )
                pos["extreme"] = max(pos["extreme"], h) if pos["dir"] > 0 else min(pos["extreme"], l)
                if moved:
                    pos["sl"] = new_stop
                    pos["stop_is_trail"] = True

        # 5) 收盘信号 → 共享决策（含冷却/反向门槛/日亏暂停）→ 下一根开盘执行
        # 有仓位时也调用 decide()，与实时引擎完全一致：
        # HOLD 持有；CLOSE 下一根平仓；FLIP 下一根先平后开（与实时同根反手等价）。
        direction = sides[i]
        want = "LONG" if direction > 0 else ("SHORT" if direction < 0 else "FLAT")
        pos_side = ("LONG" if pos["dir"] > 0 else "SHORT") if pos else None
        bars_since = (i - last_entry_idx) if last_entry_idx is not None else 999999
        if pending_exit or pending_entry:
            continue  # 已有待执行动作，本根不再重复决策
        decision = R.decide(R.DecisionCtx(
            side=want,
            score=float(scores[i]),
            pos_side=pos_side,
            threshold=thr,
            min_score_flip=min_score_flip,
            close_on_flat=close_on_flat,
            cooldown_bars=cooldown_bars,
            bars_since_entry=bars_since,
            daily_paused=daily_paused,
            equity_ok=equity > 0,
            has_stop=bool(atr[i] is not None and atr[i] > 0),
        ))
        if decision.action in ("CLOSE", "FLIP"):
            pending_exit = decision.note
        if decision.action in ("OPEN", "FLIP"):
            pending_entry = direction

    if pos is not None:
        px = R.close_slip(float(closes[n - 1]), pos["dir"], float(risk["slippage_bps"]))
        _exit(n - 1, px, "回测结束")
    final_equity = balance

    # ---------------- 统计 ----------------
    wins = [t for t in trades if t.pnl > 0]
    losses = [t for t in trades if t.pnl <= 0]
    gross_win = sum(t.pnl for t in wins)
    gross_loss = abs(sum(t.pnl for t in losses))
    bar_ret: list[float] = []
    for i in range(1, len(equity_curve)):
        prev = equity_curve[i - 1][1]
        if prev > 0:
            bar_ret.append(equity_curve[i][1] / prev - 1.0)
    mean_r = sum(bar_ret) / len(bar_ret) if bar_ret else 0.0
    var_r = sum((r - mean_r) ** 2 for r in bar_ret) / len(bar_ret) if len(bar_ret) > 1 else 0.0
    sd_r = math.sqrt(var_r)
    bars_per_year = 365 * 24 * 3600 / INTERVAL_SECONDS.get(interval, 300)
    sharpe = (mean_r / sd_r * math.sqrt(bars_per_year)) if sd_r > 0 else 0.0
    neg = [r for r in bar_ret if r < 0]
    sd_down = math.sqrt(sum(r * r for r in neg) / len(neg)) if neg else 0.0
    sortino = (mean_r / sd_down * math.sqrt(bars_per_year)) if sd_down > 0 else 0.0
    total_return = (final_equity / initial_equity - 1.0) * 100.0
    bh_start = closes[start] if start < n else closes[0]
    buy_hold = (closes[-1] / bh_start - 1.0) * 100.0 if bh_start else 0.0

    metrics = {
        "initial_equity": round(initial_equity, 2),
        "final_equity": round(final_equity, 2),
        "total_return_pct": round(total_return, 2),
        "buy_hold_pct": round(buy_hold, 2),
        "max_drawdown_pct": round(max_dd, 2),
        "calmar": round(total_return / max_dd, 2) if max_dd > 0.1 else round(total_return, 2),
        "trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(len(wins) / len(trades) * 100.0, 1) if trades else 0.0,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else (round(gross_win, 2) if gross_win else 0.0),
        "avg_pnl": round(sum(t.pnl for t in trades) / len(trades), 2) if trades else 0.0,
        "avg_win": round(gross_win / len(wins), 2) if wins else 0.0,
        "avg_loss": round(-gross_loss / len(losses), 2) if losses else 0.0,
        "sharpe": round(sharpe, 2),
        "sortino": round(sortino, 2),
        "avg_bars_held": round(sum(t.bars for t in trades) / len(trades), 1) if trades else 0.0,
        "exposure_pct": round(exposure / max(1, len(equity_curve)) * 100.0, 1),
        "fees_paid": round(fee_total, 2),
        "bars": len(equity_curve),
    }
    markers = []
    for t in trades:
        markers.append({"t": t.entry_time, "price": t.entry_price, "side": t.side, "kind": "entry"})
        markers.append({"t": t.exit_time, "price": t.exit_price, "side": t.side, "kind": "exit",
                        "reason": t.reason, "pnl": t.pnl})
    return {
        "ok": True,
        "strategy": strategy,
        "strategy_label": STRATEGY_LABELS.get(strategy, strategy),
        "gate": gate_stats,
        "metrics": metrics,
        "trades": [asdict(t) for t in trades][-200:],
        "equity_curve": equity_curve,
        "markers": markers,
        "warmup_bars": warm,
        "start_bar": start,
        "rules_applied": rules_applied,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def optimize(
    candles: Sequence[dict[str, Any]],
    cfg: dict[str, Any],
    strategy: str = "composite",
    initial_equity: float = 10000.0,
    interval: str = "5m",
    objective: str = "calmar",
    min_trades: int = 6,
    top_n: int = 8,
    max_combos: int = 200,
) -> dict[str, Any]:
    """小网格寻优：阈值 × 止损 ATR × 盈亏比 × 移动止损。

    只调整与交易管理相关的参数（指标参数固定），复用同一份指标上下文，速度可控。
    """
    t0 = time.perf_counter()
    if len(candles) < 80:
        return {"ok": False, "error": "K 线数量不足（至少 80 根）"}
    ctx = st.build_context(candles, cfg)
    thresholds = [25.0, 30.0, 35.0, 40.0, 45.0, 50.0]
    if strategy == "gated":
        # 门控策略由条件决定方向，阈值不参与判断，只扫止损/盈亏比/移动止损
        thresholds = [float(cfg["engine"]["threshold"])]
    stop_mults = [1.5, 2.0, 2.5, 3.0]
    tp_rrs = [1.5, 2.0, 2.5, 3.0]
    trails = [0.0, 2.0, 3.0]
    combos = [(t, s, r, tr) for t in thresholds for s in stop_mults for r in tp_rrs for tr in trails]
    combos = combos[:max_combos]

    results = []
    for thr, sm, rr, trail in combos:
        c2 = copy.deepcopy(cfg)
        c2["engine"]["threshold"] = thr
        c2["risk"]["stop_atr_mult"] = sm
        c2["risk"]["tp_rr"] = rr
        c2["risk"]["trailing_atr_mult"] = trail
        res = run_backtest(candles, c2, strategy=strategy, initial_equity=initial_equity,
                           interval=interval, ctx=ctx)
        if not res.get("ok"):
            continue
        m = res["metrics"]
        if m["trades"] < min_trades:
            continue
        if objective == "return":
            score = m["total_return_pct"]
        elif objective == "profit_factor":
            score = m["profit_factor"] * (1.0 if m["total_return_pct"] > 0 else -1.0)
        elif objective == "sharpe":
            score = m["sharpe"]
        else:
            score = m["calmar"]
        results.append({
            "threshold": thr, "stop_atr_mult": sm, "tp_rr": rr, "trailing_atr_mult": trail,
            "score": round(score, 2),
            "total_return_pct": m["total_return_pct"],
            "max_drawdown_pct": m["max_drawdown_pct"],
            "win_rate_pct": m["win_rate_pct"],
            "profit_factor": m["profit_factor"],
            "trades": m["trades"],
            "sharpe": m["sharpe"],
        })
    results.sort(key=lambda r: r["score"], reverse=True)
    best = results[0] if results else None
    return {
        "ok": bool(results),
        "error": None if results else f"没有组合满足最少 {min_trades} 笔交易，请放宽数据范围或降低阈值",
        "objective": objective,
        "grid_size": len(combos),
        "evaluated": len(results),
        "best": best,
        "results": results[:top_n],
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "note": "样本内寻优容易过拟合，请用不同时间段复核，并优先选择交易数充足、回撤可控的参数。",
    }