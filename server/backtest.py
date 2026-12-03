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

from . import strategies as st

INTERVAL_SECONDS = {
    "1m": 60, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "4h": 14400, "8h": 28800, "1d": 86400,
}

STRATEGY_LABELS = {
    "composite": "综合策略",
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


def _direction_sides(scores: Sequence[float], threshold: float, allow_short: bool = True) -> list[int]:
    out = [0] * len(scores)
    for i, s in enumerate(scores):
        if s >= threshold:
            out[i] = 1
        elif s <= -threshold and allow_short:
            out[i] = -1
    return out


def run_backtest(
    candles: Sequence[dict[str, Any]],
    cfg: dict[str, Any],
    strategy: str = "composite",
    initial_equity: float = 10000.0,
    interval: str = "5m",
    ctx: Optional[dict[str, Any]] = None,
    allow_short: bool = True,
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

    scores = st.series_for(ctx, cfg, strategy)
    sides = _direction_sides(scores, thr, allow_short)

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

    start = next((i for i in range(n) if atr[i] is not None), n)
    if start >= n - 2:
        return {"ok": False, "error": "有效数据不足（无法计算 ATR）", "trades": [],
                "metrics": {}, "equity_curve": [], "markers": []}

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
        sl = price - direction * stop_dist
        tp = price + direction * stop_dist * tp_rr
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

        # 1) 上一根收盘信号在开盘执行
        if pos is not None and pending_exit:
            px = o * (1 - slip) if pos["dir"] > 0 else o * (1 + slip)
            _exit(i, px, pending_exit)
            pending_exit = None
        if pos is None and pending_entry != 0:
            _enter(i, pending_entry, scores[i - 1])
            pending_entry = 0

        # 2) 盘中止损/止盈
        if pos is not None:
            d = pos["dir"]
            if d > 0:
                if l <= pos["sl"]:
                    _exit(i, min(o, pos["sl"]) * (1 - slip),
                          "移动止损" if pos["stop_is_trail"] else "止损")
                elif h >= pos["tp"]:
                    _exit(i, max(o, pos["tp"]), "止盈")
            else:
                if h >= pos["sl"]:
                    _exit(i, max(o, pos["sl"]) * (1 + slip),
                          "移动止损" if pos["stop_is_trail"] else "止损")
                elif l <= pos["tp"]:
                    _exit(i, min(o, pos["tp"]), "止盈")

        # 3) 收盘结算权益
        unreal = (c - pos["entry"]) * pos["qty"] * pos["dir"] if pos else 0.0
        equity = balance + unreal
        equity_curve.append([int(times[i]), round(equity, 2)])
        peak_equity = max(peak_equity, equity)
        if peak_equity > 0:
            max_dd = max(max_dd, (peak_equity - equity) / peak_equity * 100.0)
        if pos is not None:
            exposure += 1
            # 4) 移动止损（下一根生效）
            if trail_mult > 0 and atr[i] is not None:
                if pos["dir"] > 0:
                    pos["extreme"] = max(pos["extreme"], h)
                    cand = pos["extreme"] - atr[i] * trail_mult
                    if cand > pos["sl"]:
                        pos["sl"] = cand
                        pos["stop_is_trail"] = True
                else:
                    pos["extreme"] = min(pos["extreme"], l)
                    cand = pos["extreme"] + atr[i] * trail_mult
                    if cand < pos["sl"]:
                        pos["sl"] = cand
                        pos["stop_is_trail"] = True
            # 5) 反向/中性信号 → 下一根开盘平仓
            direction = sides[i]
            if direction == -pos["dir"]:
                pending_exit = "反向信号"
            elif direction == 0 and cfg["engine"].get("close_on_flat", True):
                pending_exit = "信号中性"
        elif sides[i] != 0 and i + 1 < n:
            pending_entry = sides[i]

    if pos is not None:
        _exit(n - 1, float(closes[n - 1]), "回测结束")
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
        "metrics": metrics,
        "trades": [asdict(t) for t in trades][-200:],
        "equity_curve": equity_curve,
        "markers": markers,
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