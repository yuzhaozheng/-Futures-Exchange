"""交易规则：实时模拟盘与回测共用的纯决策逻辑。

这里只做判断，不做 IO / 网络 / 数据库操作，因此可以被引擎和回测同时调用，
保证两边的开平仓条件、冷却、反向门槛、日亏暂停完全一致。

标的规则：
1. 权益耗尽 → STOP
2. 当日亏损触发上限 → PAUSE
3. 信号 FLAT → 按 close_on_flat 决定平仓或观望
4. 持仓方向与信号相反 → 先平仓；若强度不足 threshold+min_score_flip 则只平不反手
5. 无持仓 → 冷却期内不开仓；缺止损不开仓
6. 其余 → OPEN / FLIP
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class DecisionCtx:
    side: str                  # 信号方向 LONG / SHORT / FLAT
    score: float
    pos_side: Optional[str]    # 当前持仓方向，空仓为 None
    threshold: float
    min_score_flip: float
    close_on_flat: bool
    cooldown_bars: int
    bars_since_entry: int      # 距上一次开仓的 K 线根数
    daily_paused: bool
    equity_ok: bool
    has_stop: bool


@dataclass(frozen=True)
class Decision:
    action: str                # STOP / PAUSE / CLOSE / FLIP / OPEN / HOLD
    note: str


def decide(ctx: DecisionCtx) -> Decision:
    """根据上下文返回唯一动作。无副作用，可逐条比对。"""
    pos = ctx.pos_side
    if not ctx.equity_ok:
        if pos:
            return Decision("CLOSE", "权益耗尽，风险平仓")
        return Decision("STOP", "权益耗尽，停止交易")
    if ctx.daily_paused:
        if pos:
            return Decision("CLOSE", "触发当日亏损上限，风险平仓")
        return Decision("PAUSE", "触发当日亏损上限，暂停")

    want = ctx.side

    if want == "FLAT":
        if pos and ctx.close_on_flat:
            return Decision("CLOSE", "信号转中性，平仓")
        return Decision("HOLD", "信号中性，空仓等待" if not pos else "信号中性，保持持仓")

    # 方向相同：持有，不重复开仓
    if pos == want:
        return Decision("HOLD", "持仓中，等待离场信号")

    # 空仓时，即使迟滞状态仍保留方向，也必须重新达到入场阈值才能开仓。
    if pos is None and abs(float(ctx.score)) < float(ctx.threshold):
        return Decision("HOLD", "信号强度不足，等待重新达到入场阈值")

    # 方向相反：先平仓，再判断是否允许反手
    flipped = False
    if pos is not None:
        flipped = True
        need = float(ctx.threshold) + float(ctx.min_score_flip)
        if abs(float(ctx.score)) < need:
            return Decision("CLOSE", "反向信号强度不足，已平仓不反手")

    if not ctx.has_stop:
        return Decision("CLOSE" if flipped else "HOLD",
                        "缺少止损价，跳过反手" if flipped else "缺少止损价，跳过")

    if ctx.bars_since_entry < int(ctx.cooldown_bars):
        return Decision("CLOSE" if flipped else "HOLD",
                        "冷却中，等待下一根 K 线" + ("（已平仓）" if flipped else ""))

    if flipped:
        return Decision("FLIP", "反向信号，平仓后反手")
    return Decision("OPEN", f"开{('多' if want == 'LONG' else '空')}")


def apply_slip(price: float, direction: int, bps: float) -> float:
    """成交价加滑点：买入向上偏，卖出向下偏。direction 为 1 多 / -1 空。"""
    rate = float(bps) / 10000.0
    return float(price) * (1.0 + rate if direction > 0 else 1.0 - rate)


def build_protection(
    side: str,
    entry_price: float,
    atr: float,
    stop_atr_mult: float,
    tp_rr: float,
) -> tuple[float, float]:
    """以实际成交价为基准生成止损/止盈，回测与模拟盘共用。"""
    direction = 1 if str(side).upper() == "LONG" else -1
    dist = abs(float(atr)) * float(stop_atr_mult)
    if dist <= 0:
        raise ValueError("ATR 必须大于 0")
    stop = float(entry_price) - direction * dist
    take_profit = float(entry_price) + direction * dist * float(tp_rr)
    return stop, take_profit


def close_slip(price: float, direction: int, bps: float) -> float:
    """平仓滑点方向与开仓相反。"""
    return apply_slip(price, -int(direction), bps)


def check_stop_tp(
    side: str,
    price: float,
    high: float,
    low: float,
    stop: Optional[float],
    tp: Optional[float],
    slip_bps: float = 0.0,
    open_price: Optional[float] = None,
) -> Optional[tuple[str, float]]:
    """返回 (原因, 成交价)；未触发返回 None。止损优先于止盈。

    提供 open_price 时模拟跳空：若开盘已越过止损/止盈，按开盘价成交，
    而不是仍按理论触发价成交。实时调用可不传。
    """
    long = str(side).upper() == "LONG"
    op = float(open_price) if open_price is not None else None
    if stop:
        s = float(stop)
        if long and low <= s:
            fill = s if op is None or op > s else op
            return "止损", close_slip(fill, 1, slip_bps)
        if not long and high >= s:
            fill = s if op is None or op < s else op
            return "止损", close_slip(fill, -1, slip_bps)
    if tp:
        t = float(tp)
        if long and high >= t:
            fill = op if op is not None and op >= t else t
            return "止盈", close_slip(fill, 1, slip_bps)
        if not long and low <= t:
            fill = op if op is not None and op <= t else t
            return "止盈", close_slip(fill, -1, slip_bps)
    return None


def update_trailing(
    side: str,
    extreme: float,
    high: float,
    low: float,
    atr: Optional[float],
    mult: float,
    cur_stop: Optional[float],
) -> tuple[float, bool]:
    """更新移动止损，返回 (新止损, 是否移动过)。下一根 K 线生效。"""
    if not mult or not atr or atr <= 0:
        return float(cur_stop or 0.0), False
    long = str(side).upper() == "LONG"
    if long:
        new_extreme = max(float(extreme), float(high))
        cand = new_extreme - float(atr) * float(mult)
        moved = cur_stop is None or cand > float(cur_stop)
    else:
        new_extreme = min(float(extreme), float(low))
        cand = new_extreme + float(atr) * float(mult)
        moved = cur_stop is None or cand < float(cur_stop)
    return (cand, True) if moved else (float(cur_stop or 0.0), False)


def day_key(ts: float) -> str:
    """把 unix 秒转成 YYYY-MM-DD（本地时区），用于日亏判定。"""
    import datetime as _dt

    return _dt.datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d")


def daily_breached(equity: float, day_start: Optional[float], max_loss_pct: float) -> bool:
    if not day_start or day_start <= 0:
        return False
    return (1.0 - float(equity) / float(day_start)) * 100.0 >= float(max_loss_pct)
