"""策略引擎：5 个子策略 → 加权综合评分 → 方向 / 止损止盈建议。

每个子策略输出 -100 ~ +100 的连续评分（正=多，负=空），0 表示没有观点/不满足条件。
综合评分按权重归一化，绝对值超过阈值才给出方向，避免"永远有信号"。
所有策略都只依赖已计算好的指标序列，因此回测与实时使用同一套逻辑。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from . import indicators as ta

REGISTRY_ORDER = ["trend", "macd", "rsi", "breakout", "momentum"]

LABELS = {
    "trend": "EMA 趋势跟随",
    "macd": "MACD 动能",
    "rsi": "RSI 均值回归",
    "breakout": "区间突破",
    "momentum": "量价动能",
}

DESCRIPTIONS = {
    "trend": "EMA 快慢线结构 + EMA200 过滤 + ADX/-DI 趋势强度",
    "macd": "MACD 柱状体方向、动能变化、零轴位置与金叉死叉",
    "rsi": "RSI 超买超卖 + 布林带极值 + 回归触发，强趋势中自动降权",
    "breakout": "突破前 N 根 K 线高点/低点，并要求成交量与 ADX 确认",
    "momentum": "OBV 斜率 + ROC 动量 + 短均线斜率 + 量能扩张",
}


def build_context(candles: Sequence[dict[str, Any]], cfg: dict[str, Any]) -> dict[str, Any]:
    """一次性计算所有指标，返回供策略与前端共用的大字典。"""
    n = len(candles)
    closes = [float(c["c"]) for c in candles]
    highs = [float(c["h"]) for c in candles]
    lows = [float(c["l"]) for c in candles]
    vols = [float(c.get("v") or 0.0) for c in candles]
    times = [int(c["t"]) for c in candles]

    sp = cfg["strategies"]
    tr = sp["trend"]
    mc = sp["macd"]
    rs = sp["rsi"]
    bo = sp["breakout"]
    mo = sp["momentum"]

    ema_fast = ta.ema(closes, int(tr["fast"]))
    ema_slow = ta.ema(closes, int(tr["slow"]))
    ema_trend = ta.ema(closes, int(tr["trend_filter"]))
    ema10 = ta.ema(closes, 10)
    ema20 = ta.ema(closes, 20)
    ema50 = ta.ema(closes, 50)
    ema200 = ta.ema(closes, 200)
    macd_line, macd_sig, macd_hist = ta.macd(closes, int(mc["fast"]), int(mc["slow"]), int(mc["signal"]))
    rsi_s = ta.rsi(closes, int(rs["period"]))
    bb_up, bb_mid, bb_dn = ta.bollinger(closes, int(rs["bb_period"]), float(rs["bb_std"]))
    atr_s = ta.atr(highs, lows, closes, 14)
    adx_s, pdi, mdi = ta.adx(highs, lows, closes, 14)
    don_up, don_dn = ta.donchian(highs, lows, int(bo["lookback"]))
    vol_ma = ta.sma(vols, int(mo["vol_period"]))
    obv_s = ta.obv(closes, vols)
    obv_slope = ta.slope_pct(obv_s, int(mo["obv_period"]))
    roc_s = ta.roc(closes, int(mo["roc_period"]))
    ema10_slope = ta.slope_pct(ema10, 5)
    atr_pct = [
        (atr_s[i] / closes[i] * 100.0) if atr_s[i] is not None and closes[i] else None
        for i in range(n)
    ]

    return {
        "n": n,
        "candles": list(candles),
        "times": times,
        "closes": closes,
        "highs": highs,
        "lows": lows,
        "vols": vols,
        "ema_fast": ema_fast,
        "ema_slow": ema_slow,
        "ema_trend": ema_trend,
        "ema10": ema10,
        "ema20": ema20,
        "ema50": ema50,
        "ema200": ema200,
        "macd": macd_line,
        "macd_sig": macd_sig,
        "macd_hist": macd_hist,
        "rsi": rsi_s,
        "bb_up": bb_up,
        "bb_mid": bb_mid,
        "bb_dn": bb_dn,
        "atr": atr_s,
        "adx": adx_s,
        "pdi": pdi,
        "mdi": mdi,
        "don_up": don_up,
        "don_dn": don_dn,
        "vol_ma": vol_ma,
        "obv": obv_s,
        "obv_slope": obv_slope,
        "roc": roc_s,
        "ema10_slope": ema10_slope,
        "atr_pct": atr_pct,
        "params": sp,
    }


def _ok(*values: Optional[float]) -> bool:
    return all(v is not None for v in values)


def _f(v: Optional[float], digits: int = 2) -> str:
    if v is None:
        return "--"
    return f"{v:,.{digits}f}"


# --------------------------------------------------------------------------- #
# 子策略评分
# --------------------------------------------------------------------------- #
def trend_score(ctx: dict[str, Any], i: int) -> float:
    p = ctx["params"]["trend"]
    ef, es, et = ctx["ema_fast"][i], ctx["ema_slow"][i], ctx["ema_trend"][i]
    if not _ok(ef, es, et):
        return 0.0
    score = 0.0
    score += 35.0 if ef > es else -35.0
    score += 25.0 if ctx["closes"][i] > et else -25.0
    if i >= 10 and _ok(es, ctx["ema_slow"][i - 10]) and ctx["ema_slow"][i - 10] != 0:
        slope = (es - ctx["ema_slow"][i - 10]) / abs(ctx["ema_slow"][i - 10]) * 100.0
        if slope > 0.02:
            score += 20.0
        elif slope < -0.02:
            score -= 20.0
    adx_v, plus, minus = ctx["adx"][i], ctx["pdi"][i], ctx["mdi"][i]
    if _ok(adx_v, plus, minus):
        strength = min(1.0, adx_v / max(1.0, float(p["adx_min"])))
        score += (20.0 if plus > minus else -20.0) * strength
    return max(-100.0, min(100.0, score))


def macd_score(ctx: dict[str, Any], i: int) -> float:
    hist, sig = ctx["macd_hist"][i], ctx["macd"][i]
    if not _ok(hist, sig):
        return 0.0
    score = 30.0 if hist > 0 else -30.0
    prev = ctx["macd_hist"][i - 1] if i >= 1 else None
    if prev is not None:
        if hist > prev:
            score += 25.0
        elif hist < prev:
            score -= 25.0
        if hist > 0 and prev <= 0:
            score += 20.0
        elif hist < 0 and prev >= 0:
            score -= 20.0
    score += 25.0 if sig > 0 else -25.0
    return max(-100.0, min(100.0, score))


def rsi_score(ctx: dict[str, Any], i: int) -> float:
    p = ctx["params"]["rsi"]
    r = ctx["rsi"][i]
    if r is None:
        return 0.0
    os_, ob_ = float(p["oversold"]), float(p["overbought"])
    score = 0.0
    if r < os_:
        score += 45.0
    elif r > ob_:
        score -= 45.0
    close, up, dn = ctx["closes"][i], ctx["bb_up"][i], ctx["bb_dn"][i]
    if _ok(up, dn):
        if close < dn:
            score += 25.0
        elif close > up:
            score -= 25.0
    prev = ctx["rsi"][i - 1] if i >= 1 else None
    if prev is not None:
        if prev <= os_ and r > os_:
            score += 30.0
        elif prev >= ob_ and r < ob_:
            score -= 30.0
    adx_v = ctx["adx"][i]
    if adx_v is not None and adx_v > 28:
        score *= 0.5
    return max(-100.0, min(100.0, score))


def breakout_score(ctx: dict[str, Any], i: int) -> float:
    p = ctx["params"]["breakout"]
    up, dn = ctx["don_up"][i], ctx["don_dn"][i]
    if not _ok(up, dn):
        return 0.0
    close = ctx["closes"][i]
    score = 0.0
    if close > up:
        score += 70.0
    elif close < dn:
        score -= 70.0
    else:
        return 0.0
    vol, vma = ctx["vols"][i], ctx["vol_ma"][i]
    if _ok(vma) and vma > 0 and vol >= vma * float(p["vol_mult"]):
        score += 15.0 if score > 0 else -15.0
    adx_v = ctx["adx"][i]
    if adx_v is not None and adx_v >= 20:
        score += 15.0 if score > 0 else -15.0
    return max(-100.0, min(100.0, score))


def momentum_score(ctx: dict[str, Any], i: int) -> float:
    obv_sl, roc, esl = ctx["obv_slope"][i], ctx["roc"][i], ctx["ema10_slope"][i]
    if not _ok(obv_sl, roc, esl):
        return 0.0
    score = 0.0
    if abs(obv_sl) > 0.05:
        score += 40.0 if obv_sl > 0 else -40.0
    score += max(-30.0, min(30.0, roc * 10.0))
    score += max(-30.0, min(30.0, esl * 15.0))
    return max(-100.0, min(100.0, score))


SCORERS = {
    "trend": trend_score,
    "macd": macd_score,
    "rsi": rsi_score,
    "breakout": breakout_score,
    "momentum": momentum_score,
}


def score_series(ctx: dict[str, Any], key: str) -> list[float]:
    fn = SCORERS[key]
    return [fn(ctx, i) for i in range(ctx["n"])]


# --------------------------------------------------------------------------- #
# 解释文案
# --------------------------------------------------------------------------- #
def explain(ctx: dict[str, Any], key: str, i: int = -1) -> list[str]:
    i = i if i >= 0 else ctx["n"] + i
    if not (0 <= i < ctx["n"]):
        return []
    p = ctx["params"][key]
    out: list[str] = []
    close = ctx["closes"][i]

    if key == "trend":
        ef, es, et = ctx["ema_fast"][i], ctx["ema_slow"][i], ctx["ema_trend"][i]
        if _ok(ef, es):
            out.append(f"EMA{int(p['fast'])} {_f(ef)} {'高于' if ef > es else '低于'} EMA{int(p['slow'])} {_f(es)}")
        if _ok(et):
            out.append(f"价格 {_f(close)} {'站上' if close > et else '跌破'} 趋势线 EMA{int(p['trend_filter'])} {_f(et)}")
        adx_v, plus, minus = ctx["adx"][i], ctx["pdi"][i], ctx["mdi"][i]
        if _ok(adx_v, plus, minus):
            out.append(f"ADX {_f(adx_v, 1)}，+DI {_f(plus, 1)} / -DI {_f(minus, 1)}，"
                       + ("多头动能占优" if plus > minus else "空头动能占优"))
        if i >= 10 and _ok(es, ctx["ema_slow"][i - 10]) and ctx["ema_slow"][i - 10]:
            slope = (es - ctx["ema_slow"][i - 10]) / abs(ctx["ema_slow"][i - 10]) * 100.0
            out.append(f"EMA{int(p['slow'])} 近 10 根斜率 {slope:+.2f}%")

    elif key == "macd":
        line, sig, hist = ctx["macd"][i], ctx["macd_sig"][i], ctx["macd_hist"][i]
        if _ok(line, sig, hist):
            out.append(f"MACD {_f(line, 3)} / 信号 {_f(sig, 3)} / 柱 {_f(hist, 3)}")
            out.append("柱状体在零轴" + ("上方，多头动能" if hist > 0 else "下方，空头动能"))
            if i >= 1 and ctx["macd_hist"][i - 1] is not None:
                prev = ctx["macd_hist"][i - 1]
                if hist > 0 and prev <= 0:
                    out.append("刚刚形成金叉")
                elif hist < 0 and prev >= 0:
                    out.append("刚刚形成死叉")
                elif abs(hist) > abs(prev):
                    out.append("柱体放大，动能增强")
                else:
                    out.append("柱体收缩，动能减弱")

    elif key == "rsi":
        r = ctx["rsi"][i]
        if r is not None:
            zone = "超卖区" if r < float(p["oversold"]) else ("超买区" if r > float(p["overbought"]) else "中性区")
            out.append(f"RSI{int(p['period'])} = {_f(r, 1)}（{zone}，超卖 {p['oversold']:.0f} / 超买 {p['overbought']:.0f}）")
        up, dn = ctx["bb_up"][i], ctx["bb_dn"][i]
        if _ok(up, dn):
            pos = "下轨下方" if close < dn else ("上轨上方" if close > up else "带内")
            out.append(f"布林带（{int(p['bb_period'])},{p['bb_std']:.1f}）位置：{pos}，下轨 {_f(dn)} / 上轨 {_f(up)}")
        if i >= 1 and ctx["rsi"][i - 1] is not None:
            prev = ctx["rsi"][i - 1]
            if prev <= float(p["oversold"]) < r:
                out.append("RSI 自超卖区向上突破，回归信号触发")
            elif prev >= float(p["overbought"]) > r:
                out.append("RSI 自超买区向下回落，回归信号触发")
        adx_v = ctx["adx"][i]
        if adx_v is not None and adx_v > 28:
            out.append(f"ADX {_f(adx_v, 1)} 偏高，强趋势中均值回归已自动降权")

    elif key == "breakout":
        up, dn = ctx["don_up"][i], ctx["don_dn"][i]
        if _ok(up, dn):
            out.append(f"近 {int(p['lookback'])} 根区间：上沿 {_f(up)} / 下沿 {_f(dn)}")
            if close > up:
                out.append("收盘价突破区间上沿")
            elif close < dn:
                out.append("收盘价跌破区间下沿")
            else:
                out.append("价格仍在区间内，无突破信号")
        vol, vma = ctx["vols"][i], ctx["vol_ma"][i]
        if _ok(vma) and vma > 0:
            ratio = vol / vma
            out.append(f"成交量 {ratio:.2f}x 均量（确认阈值 {float(p['vol_mult']):.1f}x）")

    elif key == "momentum":
        obv_sl, roc, esl = ctx["obv_slope"][i], ctx["roc"][i], ctx["ema10_slope"][i]
        if _ok(obv_sl):
            out.append(f"OBV 斜率 {obv_sl:+.2f}%，{'资金流入' if obv_sl > 0 else '资金流出'}")
        if _ok(roc):
            out.append(f"{int(p['roc_period'])} 根 ROC {roc:+.2f}%")
        if _ok(esl):
            out.append(f"EMA10 斜率 {esl:+.2f}%")
    return out


# --------------------------------------------------------------------------- #
# 综合决策
# --------------------------------------------------------------------------- #
def _regime(ctx: dict[str, Any], i: int) -> dict[str, Any]:
    adx_v = ctx["adx"][i]
    atr_p = ctx["atr_pct"][i]
    if adx_v is None:
        label, tone = "数据不足", "muted"
    elif adx_v >= 27:
        label, tone = "强趋势", "trend"
    elif adx_v >= 20:
        label, tone = "趋势形成", "trend"
    elif adx_v >= 15:
        label, tone = "震荡过渡", "range"
    else:
        label, tone = "窄幅震荡", "range"
    vol_label = "波动正常"
    if atr_p is not None:
        if atr_p >= 2.5:
            vol_label = "高波动"
        elif atr_p <= 0.7:
            vol_label = "低波动"
    return {"trend": label, "tone": tone, "volatility": vol_label,
            "adx": adx_v, "atr_pct": atr_p}


def evaluate(ctx: dict[str, Any], cfg: dict[str, Any], i: int = -1) -> dict[str, Any]:
    """返回完整信号面板数据（默认取最后一根 K 线）。"""
    i = i if i >= 0 else ctx["n"] + i
    sp = cfg["strategies"]
    details = []
    weighted = 0.0
    total_w = 0.0
    bull = bear = 0
    for key in REGISTRY_ORDER:
        p = sp[key]
        score = SCORERS[key](ctx, i)
        enabled = bool(p["enabled"])
        weight = float(p["weight"])
        side = "LONG" if score > 5 else ("SHORT" if score < -5 else "FLAT")
        if enabled:
            weighted += score * weight
            total_w += weight
            if score > 5:
                bull += 1
            elif score < -5:
                bear += 1
        details.append({
            "key": key,
            "label": LABELS[key],
            "description": DESCRIPTIONS[key],
            "enabled": enabled,
            "weight": weight,
            "score": round(score, 1),
            "side": side,
            "reasons": explain(ctx, key, i),
            "params": {k: v for k, v in p.items() if k not in ("enabled", "weight")},
        })
    net = (weighted / total_w) if total_w > 0 else 0.0
    net = max(-100.0, min(100.0, net))
    thr = float(cfg["engine"]["threshold"])
    if net >= thr:
        side = "LONG"
    elif net <= -thr:
        side = "SHORT"
    else:
        side = "FLAT"
    price = ctx["closes"][i] if ctx["n"] else 0.0
    atr_v = ctx["atr"][i] if ctx["n"] else None
    risk = cfg["risk"]
    sl = tp = None
    if atr_v is not None and price:
        dist = atr_v * float(risk["stop_atr_mult"])
        if side == "LONG":
            sl, tp = price - dist, price + dist * float(risk["tp_rr"])
        elif side == "SHORT":
            sl, tp = price + dist, price - dist * float(risk["tp_rr"])
    snapshot = {
        "time": ctx["times"][i] if ctx["n"] else 0,
        "price": price,
        "score": round(net, 1),
        "side": side,
        "threshold": thr,
        "confidence": round(min(100.0, abs(net)), 1),
        "agreement": {
            "bull": bull,
            "bear": bear,
            "total": sum(1 for k in REGISTRY_ORDER if sp[k]["enabled"]),
        },
        "regime": _regime(ctx, i),
        "atr": atr_v,
        "indicators": {
            "rsi": ctx["rsi"][i],
            "macd_hist": ctx["macd_hist"][i],
            "adx": ctx["adx"][i],
            "atr_pct": ctx["atr_pct"][i],
            "ema_fast": ctx["ema_fast"][i],
            "ema_slow": ctx["ema_slow"][i],
            "ema_trend": ctx["ema_trend"][i],
            "bb_up": ctx["bb_up"][i],
            "bb_dn": ctx["bb_dn"][i],
        },
        "stop_loss": sl,
        "take_profit": tp,
        "strategies": details,
        "ready": ctx["n"] > 60 and atr_v is not None,
    }
    return snapshot


def composite_series(ctx: dict[str, Any], cfg: dict[str, Any], keys: Optional[Sequence[str]] = None) -> list[float]:
    """按权重合成整段评分序列，用于回测。"""
    sp = cfg["strategies"]
    keys = list(keys or REGISTRY_ORDER)
    total_w = sum(float(sp[k]["weight"]) for k in keys if sp[k]["enabled"]) or 1.0
    series = {k: score_series(ctx, k) for k in keys}
    n = ctx["n"]
    out = [0.0] * n
    for i in range(n):
        acc = 0.0
        for k in keys:
            if sp[k]["enabled"]:
                acc += series[k][i] * float(sp[k]["weight"])
        out[i] = max(-100.0, min(100.0, acc / total_w))
    return out


def series_for(ctx: dict[str, Any], cfg: dict[str, Any], key: str) -> list[float]:
    if key == "composite":
        return composite_series(ctx, cfg)
    return score_series(ctx, key)