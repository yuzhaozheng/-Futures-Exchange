"""技术指标库：纯 Python 实现，返回与输入等长的序列，预热期为 None。

不依赖 numpy/pandas，保证在最小依赖下可运行，且计算结果与常见图表库一致：
- EMA 用 SMA 播种
- RSI / ATR / ADX 用 Wilder 平滑
- BOLL 用总体标准差（与 TradingView 默认一致）
"""
from __future__ import annotations

import math
from typing import Optional, Sequence

Series = list[Optional[float]]


def sma(values: Sequence[float], period: int) -> Series:
    out: Series = [None] * len(values)
    if period <= 0:
        return out
    acc = 0.0
    for i, v in enumerate(values):
        acc += v
        if i >= period:
            acc -= values[i - period]
        if i >= period - 1:
            out[i] = acc / period
    return out


def ema(values: Sequence[Optional[float]], period: int) -> Series:
    out: Series = [None] * len(values)
    if period <= 0:
        return out
    k = 2.0 / (period + 1)
    seed: list[float] = []
    prev: Optional[float] = None
    for i, v in enumerate(values):
        if v is None:
            continue
        if prev is None:
            seed.append(float(v))
            if len(seed) == period:
                prev = sum(seed) / period
                out[i] = prev
        else:
            prev = float(v) * k + prev * (1 - k)
            out[i] = prev
    return out


def wilder(values: Sequence[Optional[float]], period: int) -> Series:
    """Wilder 平滑（RMA）：首值用 SMA 播种，之后 prev*(n-1)/n + v/n。"""
    out: Series = [None] * len(values)
    if period <= 0:
        return out
    seed: list[float] = []
    prev: Optional[float] = None
    for i, v in enumerate(values):
        if v is None:
            continue
        if prev is None:
            seed.append(float(v))
            if len(seed) == period:
                prev = sum(seed) / period
                out[i] = prev
        else:
            prev = (prev * (period - 1) + float(v)) / period
            out[i] = prev
    return out


def rsi(closes: Sequence[float], period: int = 14) -> Series:
    out: Series = [None] * len(closes)
    if period <= 0 or len(closes) <= period:
        return out
    gains = [0.0] * len(closes)
    losses = [0.0] * len(closes)
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        if d > 0:
            gains[i] = d
        else:
            losses[i] = -d
    avg_g = sum(gains[1:period + 1]) / period
    avg_l = sum(losses[1:period + 1]) / period

    def _val(g: float, l: float) -> float:
        if l == 0 and g == 0:
            return 50.0
        if l == 0:
            return 100.0
        return 100.0 - 100.0 / (1.0 + g / l)

    out[period] = _val(avg_g, avg_l)
    for i in range(period + 1, len(closes)):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
        out[i] = _val(avg_g, avg_l)
    return out


def macd(closes: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9):
    ef = ema(closes, fast)
    es = ema(closes, slow)
    line: Series = [None] * len(closes)
    for i in range(len(closes)):
        if ef[i] is not None and es[i] is not None:
            line[i] = ef[i] - es[i]
    sig = ema(line, signal)
    hist: Series = [None] * len(closes)
    for i in range(len(closes)):
        if line[i] is not None and sig[i] is not None:
            hist[i] = line[i] - sig[i]
    return line, sig, hist


def bollinger(closes: Sequence[float], period: int = 20, k: float = 2.0):
    mid = sma(closes, period)
    up: Series = [None] * len(closes)
    dn: Series = [None] * len(closes)
    for i in range(len(closes)):
        if mid[i] is None:
            continue
        window = closes[i - period + 1:i + 1]
        m = mid[i]
        var = sum((x - m) ** 2 for x in window) / period
        sd = math.sqrt(var)
        up[i] = m + k * sd
        dn[i] = m - k * sd
    return up, mid, dn


def true_range(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float]) -> list[float]:
    out = [0.0] * len(closes)
    for i in range(len(closes)):
        if i == 0:
            out[i] = highs[i] - lows[i]
        else:
            pc = closes[i - 1]
            out[i] = max(highs[i] - lows[i], abs(highs[i] - pc), abs(lows[i] - pc))
    return out


def atr(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14) -> Series:
    return wilder(true_range(highs, lows, closes), period)


def adx(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14):
    n = len(closes)
    plus_dm: Series = [None] * n
    minus_dm: Series = [None] * n
    for i in range(1, n):
        up = highs[i] - highs[i - 1]
        dn = lows[i - 1] - lows[i]
        plus_dm[i] = up if (up > dn and up > 0) else 0.0
        minus_dm[i] = dn if (dn > up and dn > 0) else 0.0
    tr = true_range(highs, lows, closes)
    atr_s = wilder(tr, period)
    pdm_s = wilder(plus_dm, period)
    mdm_s = wilder(minus_dm, period)

    plus_di: Series = [None] * n
    minus_di: Series = [None] * n
    dx: Series = [None] * n
    for i in range(n):
        if atr_s[i] is None or pdm_s[i] is None or mdm_s[i] is None:
            continue
        if atr_s[i] == 0:
            continue
        plus_di[i] = 100.0 * pdm_s[i] / atr_s[i]
        minus_di[i] = 100.0 * mdm_s[i] / atr_s[i]
        denom = plus_di[i] + minus_di[i]
        if denom > 0:
            dx[i] = 100.0 * abs(plus_di[i] - minus_di[i]) / denom
    adx_s = wilder(dx, period)
    return adx_s, plus_di, minus_di


def donchian(highs: Sequence[float], lows: Sequence[float], period: int = 20):
    """返回前 period 根（不含当前）的最高/最低，用于突破判定。"""
    n = len(highs)
    up: Series = [None] * n
    dn: Series = [None] * n
    for i in range(n):
        if i < period:
            continue
        up[i] = max(highs[i - period:i])
        dn[i] = min(lows[i - period:i])
    return up, dn


def obv(closes: Sequence[float], volumes: Sequence[float]) -> list[float]:
    out = [0.0] * len(closes)
    for i in range(1, len(closes)):
        if closes[i] > closes[i - 1]:
            out[i] = out[i - 1] + volumes[i]
        elif closes[i] < closes[i - 1]:
            out[i] = out[i - 1] - volumes[i]
        else:
            out[i] = out[i - 1]
    return out


def roc(values: Sequence[float], period: int = 10) -> Series:
    out: Series = [None] * len(values)
    for i in range(period, len(values)):
        prev = values[i - period]
        if prev:
            out[i] = (values[i] / prev - 1.0) * 100.0
    return out


def slope_pct(values: Sequence[Optional[float]], period: int = 10) -> Series:
    """相对变化率，用于判断均线/OBV 斜率方向。"""
    out: Series = [None] * len(values)
    for i in range(period, len(values)):
        a, b = values[i], values[i - period]
        if a is None or b is None or b == 0:
            continue
        out[i] = (a - b) / abs(b) * 100.0
    return out


def stdev(values: Sequence[float], period: int) -> Series:
    out: Series = [None] * len(values)
    for i in range(period - 1, len(values)):
        window = values[i - period + 1:i + 1]
        m = sum(window) / period
        out[i] = math.sqrt(sum((x - m) ** 2 for x in window) / period)
    return out