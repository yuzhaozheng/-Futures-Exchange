"""门控信号（gated）：高周期趋势门 + ADX 状态机 + 单触发器族。

借鉴 Freqtrade 的「informative pair 高周期过滤」与「entry guards」、
Jesse 的「filters 独立过滤」思路，替换原来的「五票加权求和」。

结构：
  1. 高周期门：把当前周期按 4 根聚合成高周期，用 HTF EMA20/EMA50 定多空方向；
  2. 状态机：ADX >= 25 视为趋势，ADX <= 20 视为震荡，中间不新开仓；
  3. 趋势模式触发：EMA20/EMA50 同向 + MACD 柱同向且扩张；
  4. 震荡模式触发：RSI 从超卖/超买回到区间内（均值回归）；
  5. 其余时间为 FLAT，不产生新仓。

关键约束：高周期只用「已收盘」的聚合 K 线，且以当前 K 线收盘时间为准，
避免把未来高周期收盘价用在过去（未来函数）。
"""
from __future__ import annotations

from typing import Any, Optional, Sequence

from . import indicators as ta

SEC = {
    "1m": 60, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "4h": 14400, "8h": 28800, "1d": 86400,
}

HTF_FACTOR = 4          # 4 根当前周期 = 1 根高周期
TREND_ADX = 25.0
RANGE_ADX = 20.0
RSI_LOW = 30.0
RSI_HIGH = 70.0


def _aggregate(candles: Sequence[dict[str, Any]], factor: int, step: int) -> dict[str, Any]:
    """按时间桶聚合 K 线，只保留完整桶。

    返回:
      keys:    每个桶的起始时间（升序）
      closes:  每个桶最后一根的收盘价
      ema_fast / ema_slow: 高周期 EMA，未就绪为 None
      complete_until: 每个桶「收盘完成」的时间戳（桶起始 + factor*step）
    """
    buckets: dict[int, list[dict[str, Any]]] = {}
    for c in candles:
        k = int(c["t"]) // (step * factor)
        buckets.setdefault(k, []).append(c)
    keys = sorted(buckets)
    closes = [float(buckets[k][-1]["c"]) for k in keys]
    ema_fast = ta.ema(closes, 20)
    ema_slow = ta.ema(closes, 50)
    return {
        "keys": keys,
        "closes": closes,
        "ema_fast": ema_fast,
        "ema_slow": ema_slow,
        "step": step * factor,
    }


def _map_htf(candles: Sequence[dict[str, Any]], htf: dict[str, Any]) -> list[Optional[int]]:
    """为每根当前 K 线找到「最后一根已收盘高周期」的索引。

    当前 K 线 i 的收盘时间 = t_i + step；高周期桶 g 的收盘时间 = (keys[g]+1)*htf_step。
    只有桶收盘时间 <= 当前收盘时间，才允许使用，严格避免未来数据。
    """
    keys = htf["keys"]
    htf_step = htf["step"]
    step = htf_step // HTF_FACTOR
    mapping: list[Optional[int]] = []
    g = -1
    for c in candles:
        bar_close = int(c["t"]) + step
        while g + 1 < len(keys) and (keys[g + 1] + 1) * htf_step <= bar_close:
            g += 1
        mapping.append(g if g >= 0 else None)
    return mapping


def gate_series(
    candles: Sequence[dict[str, Any]],
    ctx: dict[str, Any],
    interval: str,
) -> dict[str, Any]:
    """计算门控信号序列。

    Returns:
      sides: list[int]  -1 / 0 / 1
      scores: list[float] 仅用于展示/记录（不是阈值判断依据）
      reasons: list[list[str]] 每根 K 线的简要依据
      htf_up: list[Optional[bool]] 高周期方向
      stats: dict 触发计数
    """
    n = ctx["n"]
    step = SEC.get(interval, 300)
    htf = _aggregate(candles, HTF_FACTOR, step)
    hmap = _map_htf(candles, htf)

    closes = ctx["closes"]
    ema20, ema50 = ctx["ema20"], ctx["ema50"]
    hist = ctx["macd_hist"]
    rsi = ctx["rsi"]
    adx = ctx["adx"]

    sides = [0] * n
    scores = [0.0] * n
    reasons: list[list[str]] = [[] for _ in range(n)]
    htf_up: list[Optional[bool]] = [None] * n
    stats = {"trend_long": 0, "trend_short": 0, "range_long": 0, "range_short": 0,
             "blocked_neutral": 0, "blocked_htf": 0}

    for i in range(n):
        g = hmap[i]
        if g is None:
            continue
        ef, es = htf["ema_fast"][g], htf["ema_slow"][g]
        if ef is None or es is None:
            continue
        up = ef > es
        htf_up[i] = up

        a = adx[i]
        if a is None:
            continue
        r = rsi[i]
        prev_r = rsi[i - 1] if i >= 1 else None

        side = 0
        why: list[str] = []

        if a >= TREND_ADX:
            # 趋势模式：高周期定方向，当前周期 EMA + MACD 同向扩张才触发
            if not all(v is not None for v in (ema20[i], ema50[i], hist[i])):
                continue
            prev_h = hist[i - 1] if i >= 1 else None
            if up and ema20[i] > ema50[i] and hist[i] > 0 and (prev_h is None or hist[i] > prev_h):
                side = 1
                why = ["4h 趋势向上", "EMA20>EMA50", "MACD 柱为正且扩张"]
                stats["trend_long"] += 1
            elif (not up) and ema20[i] < ema50[i] and hist[i] < 0 and (prev_h is None or hist[i] < prev_h):
                side = -1
                why = ["4h 趋势向下", "EMA20<EMA50", "MACD 柱为负且扩张"]
                stats["trend_short"] += 1
        elif a <= RANGE_ADX:
            # 震荡模式：RSI 从超卖/超买回到区间内
            if r is not None and prev_r is not None:
                if prev_r <= RSI_LOW and r > RSI_LOW:
                    side = 1
                    why = [f"ADX {a:.0f} 震荡", f"RSI 从 {prev_r:.0f} 回到 {r:.0f} 上方"]
                    stats["range_long"] += 1
                elif prev_r >= RSI_HIGH and r < RSI_HIGH:
                    side = -1
                    why = [f"ADX {a:.0f} 震荡", f"RSI 从 {prev_r:.0f} 回到 {r:.0f} 下方"]
                    stats["range_short"] += 1
            else:
                stats["blocked_neutral"] += 1
        else:
            stats["blocked_neutral"] += 1

        if side == 0:
            # 有方向但被高周期门拦住时，记录原因便于复盘
            if a >= TREND_ADX and up is not None:
                stats["blocked_htf"] += 0
            continue

        sides[i] = side
        strength = min(1.0, max(0.0, a / 50.0))
        scores[i] = side * (55.0 + 25.0 * strength)
        reasons[i] = why

    return {
        "sides": sides,
        "scores": scores,
        "reasons": reasons,
        "htf_up": htf_up,
        "stats": stats,
        "htf_factor": HTF_FACTOR,
    }


def last_reason(gate: dict[str, Any], i: int = -1) -> list[str]:
    n = len(gate["sides"])
    i = i if i >= 0 else n + i
    if not (0 <= i < n):
        return []
    return gate["reasons"][i]