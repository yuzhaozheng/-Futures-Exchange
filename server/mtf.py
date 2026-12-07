"""多周期机会状态机。

设计目标：
- 4h 只负责方向（Bias）；
- 1h 只负责对 4h 方向做确认；
- 15m 只负责风险和时机提示，不产生交易方向；
- 状态迁移才产生通知，HOLD 不重复通知；
- 只使用已收盘 K 线，4h 临时状态只用于 WATCH。

本模块不访问数据库、网络或全局状态，便于回测和单元测试。
"""
from __future__ import annotations

import copy
from typing import Any, Optional, Sequence

from . import strategies as st

SEC = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "8h": 28800,
    "1d": 86400,
}

STATE_VERSION = 1
STATES = ("IDLE", "WATCH", "ACTIONABLE", "HOLD", "INVALIDATED", "COOLDOWN")
EVENT_TYPES = (
    "WATCH", "ACTIONABLE", "INVALIDATED", "RISK", "DATA_STALE", "DATA_RECOVERED",
)


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _f(value: Any, digits: int = 2) -> str:
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return "--"


def _side_text(side: Any) -> str:
    return {"LONG": "做多", "SHORT": "做空", "FLAT": "观望"}.get(str(side or "FLAT").upper(), "观望")


def _bar_close(candle: dict[str, Any], interval: str) -> int:
    return int(candle.get("t") or 0) + SEC.get(interval, 0)


def _mtf_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    return cfg.get("engine", {}).get("mtf", {}) or {}


def settings_signature(cfg: dict[str, Any]) -> dict[str, Any]:
    """状态恢复时用于判断配置是否已经变化。"""
    m = _mtf_cfg(cfg)
    keep = (
        "bias_interval", "confirm_interval", "risk_interval", "confirmation_bars", "zone_atr",
        "exit_atr", "bias_adx_min", "min_provisional_bars", "cooldown_bars",
        "failed_action_cooldown_bars", "max_action_failures",
    )
    return {k: m.get(k) for k in keep}


def new_state(symbol: str = "", cfg: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "symbol": str(symbol or ""),
        "signature": settings_signature(cfg or {}),
        "state": "IDLE",
        "bias_side": "FLAT",
        "official_bias": None,
        "official_bias_side": "FLAT",
        "official_bias_bar_time": 0,
        "provisional_bias": None,
        "zone_id": 0,
        "zone_side": "FLAT",
        "zone_started_at": 0,
        "action_started_at": 0,
        "last_transition_at": 0,
        "last_transition_bar": 0,
        "last_event_type": "",
        "last_event_at": 0,
        "cooldown_until": 0,
        "failed_actions": 0,
        "last_risk_key": "",
        "last_risk_at": 0,
        "data_stale": False,
        "health_state": "OK",
        "stale_pending_since": 0,
        "stable_since": 0,
        "last_stale_at": 0,
        "last_recovery_at": 0,
    }


def restore_state(raw: Any, symbol: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """恢复状态；币种、版本或关键配置变化时安全回退到 IDLE。"""
    base = new_state(symbol, cfg)
    if not isinstance(raw, dict):
        return base
    if int(raw.get("version") or 0) != STATE_VERSION:
        return base
    if str(raw.get("symbol") or "") != str(symbol):
        return base
    if raw.get("signature") != settings_signature(cfg):
        return base
    state = copy.deepcopy(raw)
    for key, value in base.items():
        state.setdefault(key, value)
    if state.get("state") not in STATES:
        state["state"] = "IDLE"
    return state


def bias_snapshot(
    candles: Sequence[dict[str, Any]],
    cfg: dict[str, Any],
    *,
    provisional: bool = False,
    complete_1h_bars: int = 0,
    interval: str = "4h",
) -> Optional[dict[str, Any]]:
    """计算 4h 结构 Bias（或由 1h 聚合的临时 4h Bias）。"""
    if not candles:
        return None
    ctx = st.build_context(candles, cfg)
    i = ctx["n"] - 1
    display = st.evaluate(ctx, cfg, i)
    close = _num(ctx["closes"][i])
    ema20 = ctx["ema20"][i]
    ema50 = ctx["ema50"][i]
    ema200 = ctx["ema200"][i]
    adx = ctx["adx"][i]
    plus = ctx["pdi"][i]
    minus = ctx["mdi"][i]
    atr = ctx["atr"][i]
    atr_pct = ctx["atr_pct"][i]
    threshold = _num(_mtf_cfg(cfg).get("bias_adx_min"), 23.0)

    ready = all(v is not None for v in (ema20, ema50, ema200, adx, plus, minus))
    side = "FLAT"
    if ready:
        if close > float(ema200) and float(ema20) > float(ema50) and float(adx) >= threshold and float(plus) > float(minus):
            side = "LONG"
        elif close < float(ema200) and float(ema20) < float(ema50) and float(adx) >= threshold and float(minus) > float(plus):
            side = "SHORT"

    c = candles[-1]
    return {
        "ready": bool(ready),
        "side": side,
        "display_side": display.get("side"),
        "score": display.get("score"),
        "threshold": display.get("threshold"),
        "price": close,
        "ema20": ema20,
        "ema50": ema50,
        "ema200": ema200,
        "adx": adx,
        "pdi": plus,
        "mdi": minus,
        "atr": atr,
        "atr_pct": atr_pct,
        "bar_time": int(c.get("t") or 0),
        "bar_close_time": _bar_close(c, interval),
        "interval": interval,
        "provisional": bool(provisional),
        "complete_1h_bars": int(complete_1h_bars or 0),
    }


def build_provisional_4h(
    four_hour_candles: Sequence[dict[str, Any]],
    one_hour_candles: Sequence[dict[str, Any]],
    cfg: dict[str, Any],
    now_ts: float,
) -> Optional[dict[str, Any]]:
    """用当前 4h 桶内已收盘的 1h K 线重放临时 4h。"""
    if not four_hour_candles or not one_hour_candles:
        return None
    m = _mtf_cfg(cfg)
    min_bars = max(1, int(_num(m.get("min_provisional_bars"), 2)))
    period = SEC["4h"]
    bucket = int(float(now_ts) // period * period)
    current = [
        c for c in one_hour_candles
        if int(c.get("t") or 0) >= bucket
        and int(c.get("t") or 0) + SEC["1h"] <= int(float(now_ts))
    ]
    current.sort(key=lambda x: int(x.get("t") or 0))
    if len(current) < min_bars:
        return None

    partial = {
        "t": bucket,
        "o": float(current[0]["o"]),
        "h": max(float(c["h"]) for c in current),
        "l": min(float(c["l"]) for c in current),
        "c": float(current[-1]["c"]),
        "v": sum(float(c.get("v") or 0.0) for c in current),
        "sum": sum(float(c.get("sum") or 0.0) for c in current),
    }
    completed = [c for c in four_hour_candles if int(c.get("t") or 0) < bucket]
    series = completed + [partial]
    snap = bias_snapshot(series, cfg, provisional=True, complete_1h_bars=len(current))
    if snap:
        snap["bucket_start"] = bucket
        snap["bucket_close"] = bucket + period
    return snap


def confirm_snapshot(
    candles: Sequence[dict[str, Any]],
    cfg: dict[str, Any],
    side: str,
    *,
    confirmation_bars: int = 1,
    interval: str = "1h",
) -> dict[str, Any]:
    """检查 1h 是否在当前 4h Bias 方向上完成确认。"""
    side = str(side or "FLAT").upper()
    if not candles:
        return {"ready": False, "confirmed": False, "confirmed_side": "FLAT",
                "score": 0.0, "side": "FLAT", "opposite": False, "bar_time": 0,
                "bar_close_time": 0}
    ctx = st.build_context(candles, cfg)
    scores = st.composite_series(ctx, cfg)
    i = ctx["n"] - 1
    n = max(1, min(int(confirmation_bars or 1), max(1, ctx["n"])))
    threshold = _num(cfg.get("engine", {}).get("threshold"), 38.0)
    passed = 0
    for j in range(i - n + 1, i + 1):
        score = _num(scores[j], 0.0)
        close = _num(ctx["closes"][j], 0.0)
        fast = ctx["ema20"][j]
        slow = ctx["ema50"][j]
        hist = ctx["macd_hist"][j]
        if not all(v is not None for v in (fast, slow, hist)):
            continue
        if side == "LONG":
            ok = score >= threshold and close > float(fast) > float(slow) and float(hist) > 0
        elif side == "SHORT":
            ok = score <= -threshold and close < float(fast) < float(slow) and float(hist) < 0
        else:
            ok = False
        if ok:
            passed += 1

    score = _num(scores[i], 0.0)
    raw_side = "LONG" if score >= threshold else ("SHORT" if score <= -threshold else "FLAT")
    opposite = (side == "LONG" and score <= -threshold) or (side == "SHORT" and score >= threshold)
    c = candles[-1]
    return {
        "ready": bool(ctx["n"] >= 60 and ctx["ema200"][i] is not None),
        "confirmed": bool(side in ("LONG", "SHORT") and passed == n),
        "confirmed_side": side if passed == n else "FLAT",
        "side": raw_side,
        "score": round(score, 1),
        "threshold": threshold,
        "opposite": bool(opposite),
        "bars_confirmed": passed,
        "confirmation_bars": n,
        "bar_time": int(c.get("t") or 0),
        "bar_close_time": _bar_close(c, interval),
        "interval": interval,
        "price": _num(ctx["closes"][i]),
    }


def risk_snapshot(
    candles: Sequence[dict[str, Any]],
    cfg: dict[str, Any],
    side: str,
    *,
    price: float = 0.0,
    stop: Optional[float] = None,
    interval: str = "15m",
) -> dict[str, Any]:
    """检查 15m 风险；只预警，不产生交易方向。"""
    side = str(side or "FLAT").upper()
    if not candles:
        return {"ready": False, "active": False, "key": "", "reason": "",
                "level": "info", "bar_time": 0, "bar_close_time": 0}
    ctx = st.build_context(candles, cfg)
    scores = st.composite_series(ctx, cfg)
    i = ctx["n"] - 1
    score = _num(scores[i], 0.0)
    threshold = _num(cfg.get("engine", {}).get("threshold"), 38.0)
    m = _mtf_cfg(cfg)
    lookback = max(5, int(_num(m.get("risk_atr_lookback"), 20)))
    spike_mult = max(1.0, _num(m.get("risk_atr_spike"), 1.8))
    atr = ctx["atr"][i]
    atr_pct = ctx["atr_pct"][i]
    close = _num(ctx["closes"][i], _num(price))
    prev_close = _num(ctx["closes"][i - 1], close) if i >= 1 else close
    atr_vals = [float(v) for v in ctx["atr_pct"][max(0, i - lookback + 1):i + 1] if v is not None]
    avg_atr = sum(atr_vals[:-1]) / len(atr_vals[:-1]) if len(atr_vals) > 1 else 0.0
    vol_spike = bool(atr_pct is not None and avg_atr > 0 and float(atr_pct) >= avg_atr * spike_mult)
    move_pct = abs(close - prev_close) / prev_close * 100.0 if prev_close else 0.0
    opposite_move = (
        (side == "LONG" and close < prev_close)
        or (side == "SHORT" and close > prev_close)
    )
    sharp_reverse = bool(opposite_move and atr_pct is not None and move_pct >= float(atr_pct))
    opposite_score = (side == "LONG" and score <= -threshold) or (side == "SHORT" and score >= threshold)
    near_stop = False
    if stop and atr is not None and price > 0:
        dist = abs(float(price) - float(stop))
        near_stop = dist <= float(atr) * 0.5

    reason = ""
    key = ""
    level = "warn"
    if opposite_score:
        key, reason, level = "opposite_score", "15m 出现反向动能", "risk"
    elif near_stop:
        key, reason = "near_stop", "价格接近止损位"
    elif sharp_reverse:
        key, reason = "sharp_reverse", "15m 出现反向急动"
    elif vol_spike:
        key, reason = "atr_spike", "15m 波动率异常放大"

    c = candles[-1]
    block_action = bool(
        (opposite_score or vol_spike)
        and bool(m.get("risk_veto", False))
    )
    return {
        "ready": bool(atr is not None and atr_pct is not None),
        "active": bool(key),
        "block_action": block_action,
        "key": key,
        "reason": reason,
        "level": level,
        "score": round(score, 1),
        "atr_pct": atr_pct,
        "avg_atr_pct": round(avg_atr, 4) if avg_atr else None,
        "bar_time": int(c.get("t") or 0),
        "bar_close_time": _bar_close(c, interval),
        "interval": interval,
        "price": close,
    }


def _bias_for_zone(state: dict[str, Any], bias: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if bias and bias.get("side") in ("LONG", "SHORT"):
        return bias
    official = state.get("official_bias")
    if isinstance(official, dict) and official.get("side") in ("LONG", "SHORT"):
        return official
    provisional = state.get("provisional_bias")
    if isinstance(provisional, dict) and provisional.get("side") in ("LONG", "SHORT"):
        return provisional
    return None


def _in_zone(state: str, bias: Optional[dict[str, Any]], cfg: dict[str, Any], price: float) -> bool:
    if not bias or not price:
        return False
    atr = _num(bias.get("atr"), 0.0)
    ema20 = _num(bias.get("ema20"), 0.0)
    if atr <= 0 or ema20 <= 0:
        return False
    m = _mtf_cfg(cfg)
    mult = _num(m.get("exit_atr"), 1.25) if state in ("ACTIONABLE", "HOLD") else _num(m.get("zone_atr"), 0.75)
    return abs(float(price) - ema20) <= atr * mult


def _event(
    event_type: str,
    reason: str,
    state: dict[str, Any],
    *,
    bias: Optional[dict[str, Any]],
    confirm: Optional[dict[str, Any]],
    risk: Optional[dict[str, Any]],
    now_ts: float,
    price: float,
    level: str,
    kind: str,
    dedupe_key: str,
) -> dict[str, Any]:
    bias = bias or {}
    confirm = confirm or {}
    risk = risk or {}
    side = str(state.get("zone_side") or bias.get("side") or "FLAT")
    bias_side = str(bias.get("side") or "FLAT")
    confirm_side = str(confirm.get("side") or "FLAT")
    bias_tag = "临时4h" if bias.get("provisional") else "4h"

    if event_type == "ACTIONABLE":
        conclusion = "可进入操作观察"
        advice = "按 4h 方向执行，仓位和止损先按风控；继续关注 15m 是否出现反向风险。"
    elif event_type == "INVALIDATED":
        conclusion = "本次操作计划失效"
        advice = "取消新的开仓计划；已有仓位先检查止损，等待冷却结束后再观察。"
    elif event_type == "RISK":
        conclusion = "暂不追单"
        if risk.get("key") == "near_stop":
            advice = "已有仓位接近止损，先检查止损单；空仓不要补单。"
        elif bias_side == "SHORT" and confirm_side == "LONG":
            advice = "4h 仍是空头结构，1h 的反弹只算逆势波动；暂不做多，已有空单注意反弹风险。"
        elif bias_side == "LONG" and confirm_side == "SHORT":
            advice = "4h 仍是多头结构，1h 的回调只算逆势波动；暂不做空，已有多单注意回落风险。"
        else:
            advice = "波动或反向动能偏强，先减少追单；已有仓位收紧止损。"
    else:
        conclusion = "观察中，暂不操作"
        advice = "4h 方向已经出现，但 1h 还没有同向确认；等待下一根 1h 收盘再判断。"

    lines = [
        f"【结论】{conclusion}",
        f"【建议】{advice}",
        "",
        f"【触发原因】{reason}",
        f"{bias_tag} Bias：{_side_text(bias_side)}（ADX {_f(bias.get('adx'), 1)}）",
    ]
    if bias.get("provisional"):
        lines.append(f"临时 4h：{int(bias.get('complete_1h_bars') or 0)}/4 根 1h 已收盘，仅用于预警")
    lines.append(f"1h 确认：{_side_text(confirm_side)}，评分 {_f(confirm.get('score'), 1)}，"
                 f"{'已确认' if confirm.get('confirmed') else '未确认'}")
    if risk.get("active"):
        lines.append(f"15m 风险：{risk.get('reason') or '风险事件'}")
    else:
        lines.append("15m 风险：正常")
    lines.append(f"当前状态：{event_type} / Zone #{int(state.get('zone_id') or 0)}")
    lines.append(f"价格：{_f(price or bias.get('price'))}")
    message = "\n".join(lines)
    return {
        "ts": int(now_ts),
        "event_type": event_type,
        "level": level,
        "kind": kind,
        "message": message,
        "dedupe_key": dedupe_key,
        "state": event_type,
        "zone_id": int(state.get("zone_id") or 0),
        "side": side,
        "price": _num(price or bias.get("price")),
        "bar_time": max(
            int((bias or {}).get("bar_time") or 0),
            int((confirm or {}).get("bar_time") or 0),
            int((risk or {}).get("bar_time") or 0),
        ),
        "bar_close_time": max(
            int((bias or {}).get("bar_close_time") or 0),
            int((confirm or {}).get("bar_close_time") or 0),
            int((risk or {}).get("bar_close_time") or 0),
        ),
        "bias": bias,
        "confirm": confirm,
        "risk": risk,
    }


def transition(
    prev: dict[str, Any],
    *,
    bias: Optional[dict[str, Any]],
    confirm: Optional[dict[str, Any]],
    risk: Optional[dict[str, Any]],
    cfg: dict[str, Any],
    now_ts: float,
    price: float,
    data_stale: bool = False,
) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    """执行一次机会状态迁移，返回 (新状态, 事件或 None)。"""
    state = copy.deepcopy(prev or new_state("", cfg))
    for key, value in new_state(str(state.get("symbol") or ""), cfg).items():
        state.setdefault(key, value)

    if bias:
        if bias.get("provisional"):
            state["provisional_bias"] = copy.deepcopy(bias)
        else:
            state["official_bias"] = copy.deepcopy(bias)
            state["official_bias_side"] = str(bias.get("side") or "FLAT")
            state["official_bias_bar_time"] = int(bias.get("bar_time") or 0)
            # 正式 4h 收盘后，旧的临时 4h 不再代表当前状态。
            state["provisional_bias"] = None

    official_side = str(state.get("official_bias_side") or "FLAT")
    provisional = state.get("provisional_bias") or {}
    provisional_side = str(provisional.get("side") or "FLAT") if isinstance(provisional, dict) else "FLAT"
    effective_side = official_side if official_side != "FLAT" else provisional_side
    state["bias_side"] = effective_side
    state["data_stale"] = bool(data_stale)

    old_state = str(state.get("state") or "IDLE")
    now = float(now_ts)
    if old_state == "COOLDOWN" and now >= _num(state.get("cooldown_until")):
        old_state = "IDLE"
        state["state"] = "IDLE"

    zone_bias = _bias_for_zone(state, bias)
    in_zone = _in_zone(old_state, zone_bias, cfg, price)
    new_state_name = old_state
    event: Optional[dict[str, Any]] = None
    m = _mtf_cfg(cfg)

    def make_event(kind: str, event_type: str, level: str, reason: str) -> dict[str, Any]:
        zone_id = int(state.get("zone_id") or 0)
        key = f"{state.get('symbol')}|mtf|v{STATE_VERSION}|{zone_id}|{kind}|{event_type}"
        return _event(
            event_type, reason, state,
            bias=zone_bias, confirm=confirm, risk=risk,
            now_ts=now, price=price, level=level, kind=kind, dedupe_key=key,
        )

    if old_state in ("ACTIONABLE", "HOLD"):
        if official_side == "FLAT" or official_side != str(state.get("zone_side") or ""):
            reason = "4h Bias 反转或转为中性"
            event_kind, event_type, event_level = "mtf_invalidation", "INVALIDATED", "warn"
        elif not in_zone:
            reason = "价格离开操作区域"
            event_kind, event_type, event_level = "mtf_invalidation", "INVALIDATED", "warn"
        elif confirm and confirm.get("opposite"):
            reason = "1h 出现反向确认"
            event_kind, event_type, event_level = "mtf_invalidation", "INVALIDATED", "warn"
        else:
            reason, event_kind, event_type, event_level = "", "", "", "info"
            new_state_name = "HOLD"

        if event_kind:
            action_started = _num(state.get("action_started_at"))
            failed_window = max(3600.0, _num(m.get("failed_action_window_hours"), 8.0) * 3600.0)
            if action_started and now - action_started <= failed_window:
                state["failed_actions"] = int(state.get("failed_actions") or 0) + 1
            else:
                state["failed_actions"] = 0
            cooldown_bars = max(1, int(_num(m.get("cooldown_bars"), 4)))
            if int(state.get("failed_actions") or 0) >= max(1, int(_num(m.get("max_action_failures"), 2))):
                cooldown_bars = max(cooldown_bars, int(_num(m.get("failed_action_cooldown_bars"), 8)))
                reason += f"，连续失效 {int(state.get('failed_actions'))} 次"
            state["cooldown_until"] = now + cooldown_bars * SEC["1h"]
            state["action_started_at"] = 0
            new_state_name = "COOLDOWN"
            event = make_event(event_kind, event_type, event_level, reason)

    elif old_state == "WATCH":
        watch_timeout = max(1, int(_num(m.get("watch_timeout_bars"), 4))) * SEC["1h"]
        if effective_side == "FLAT" or not in_zone or effective_side != str(state.get("zone_side") or ""):
            new_state_name = "IDLE"
        elif (
            official_side == str(state.get("zone_side") or "")
            and confirm
            and confirm.get("confirmed")
            and not data_stale
            and not bool((risk or {}).get("block_action"))
        ):
            new_state_name = "ACTIONABLE"
            state["action_started_at"] = now
            event = make_event("mtf_action", "ACTIONABLE", "signal", "4h Bias 与 1h 确认同向，进入可操作状态")
        elif state.get("zone_started_at") and now - _num(state.get("zone_started_at")) >= watch_timeout:
            new_state_name = "IDLE"

    else:  # IDLE / COOLDOWN / INVALIDATED
        if old_state == "COOLDOWN" and now < _num(state.get("cooldown_until")):
            new_state_name = "COOLDOWN"
        elif effective_side in ("LONG", "SHORT") and in_zone:
            state["zone_id"] = int(state.get("zone_id") or 0) + 1
            state["zone_side"] = effective_side
            state["zone_started_at"] = now
            new_state_name = "WATCH"
            event = make_event("mtf_watch", "WATCH", "info", f"价格进入 {effective_side} 观察区")
        else:
            new_state_name = "IDLE"

    # 风险提示不改变机会状态。
    # 同一种风险在一个持续区间内只提醒一次；风险消失后再次出现，才允许重新提醒。
    if risk and not risk.get("active"):
        state["last_risk_key"] = ""
    if event is None and risk and risk.get("active") and new_state_name in ("WATCH", "ACTIONABLE", "HOLD"):
        risk_key = str(risk.get("key") or "risk")
        cooldown = max(60.0, _num(m.get("risk_cooldown_sec"), 1800.0))
        last_at = _num(state.get("last_risk_at"))
        if risk_key != state.get("last_risk_key") and (last_at <= 0 or now - last_at >= cooldown):
            zone_id = int(state.get("zone_id") or 0)
            bucket = int(now // cooldown)
            state["last_risk_key"] = risk_key
            state["last_risk_at"] = now
            event = _event(
                "RISK", str(risk.get("reason") or "15m 风险事件"), state,
                bias=zone_bias, confirm=confirm, risk=risk, now_ts=now, price=price,
                level=str(risk.get("level") or "warn"), kind="mtf_risk",
                dedupe_key=f"{state.get('symbol')}|mtf|v{STATE_VERSION}|{zone_id}|risk|{risk_key}|{bucket}",
            )

    if new_state_name != old_state:
        state["last_transition_at"] = now
    state["state"] = new_state_name
    state["bias_side"] = effective_side
    if event:
        state["last_event_type"] = event["event_type"]
        state["last_event_at"] = now
        state["last_transition_bar"] = int(event.get("bar_time") or 0)
        event["state"] = new_state_name
        event["zone_id"] = int(state.get("zone_id") or 0)
    return state, event

def health_transition(
    prev: dict[str, Any],
    *,
    stale: bool,
    now_ts: float,
    symbol: str,
    cfg: dict[str, Any],
    status: Optional[dict[str, Any]] = None,
) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    """行情延迟/恢复状态机。

    - 短暂抖动不通知；
    - 延迟超过 stale_after_sec 才进入 STALE；
    - 恢复稳定 recovery_confirm_sec 后才发一次恢复；
    - 同一个异常区间内最多按 stale_repeat_sec 重复一次。
    """
    state = copy.deepcopy(prev or new_state(symbol, cfg))
    state["symbol"] = str(symbol or state.get("symbol") or "")
    m = _mtf_cfg(cfg)
    stale_after = max(10.0, _num(m.get("stale_after_sec"), 30.0))
    recovery_confirm = max(10.0, _num(m.get("recovery_confirm_sec"), 30.0))
    repeat = max(300.0, _num(m.get("stale_repeat_sec"), 3600.0))
    now = float(now_ts)
    health = str(state.get("health_state") or ("STALE" if state.get("data_stale") else "OK"))
    last_stale = _num(state.get("last_stale_at"))
    event: Optional[dict[str, Any]] = None

    details = ""
    if status:
        details = f"WS {status.get('ws')}，最后行情 {status.get('age_sec')} 秒前"

    if stale:
        state["stable_since"] = 0
        if health == "STALE":
            # 长时间未恢复时最多每小时重复一次。
            if repeat > 0 and now - last_stale >= repeat:
                state["last_stale_at"] = now
                event = {
                    "ts": int(now),
                    "event_type": "DATA_STALE",
                    "level": "risk",
                    "kind": "mtf_data",
                    "message": (
                        "暂不操作：行情数据仍然延迟\n\n"
                        f"行情状态：{details or '行情连接异常'}\n"
                        "建议：先检查网络或交易所连接；恢复稳定 30 秒后会再通知一次。"
                    ),
                    "dedupe_key": f"{state['symbol']}|mtf|v{STATE_VERSION}|data|stale|{int(now)}",
                    "state": state.get("state") or "IDLE",
                    "zone_id": int(state.get("zone_id") or 0),
                    "bar_time": int(now),
                }
        else:
            pending = _num(state.get("stale_pending_since"))
            if pending <= 0:
                pending = now
                state["stale_pending_since"] = pending
                state["health_state"] = "PENDING_STALE"
            if now - pending >= stale_after:
                state["health_state"] = "STALE"
                state["data_stale"] = True
                state["last_stale_at"] = now
                event = {
                    "ts": int(now),
                    "event_type": "DATA_STALE",
                    "level": "risk",
                    "kind": "mtf_data",
                    "message": (
                        f"暂不操作：行情数据延迟超过 {int(stale_after)} 秒\n\n"
                        f"行情状态：{details or '行情连接异常'}\n"
                        "建议：先检查网络或交易所连接；恢复稳定 30 秒后会再通知一次。"
                    ),
                    "dedupe_key": f"{state['symbol']}|mtf|v{STATE_VERSION}|data|stale|{int(now)}",
                    "state": state.get("state") or "IDLE",
                    "zone_id": int(state.get("zone_id") or 0),
                    "bar_time": int(now),
                }
            else:
                state["health_state"] = "PENDING_STALE"
    elif health == "STALE":
        stable = _num(state.get("stable_since"))
        if stable <= 0:
            stable = now
            state["stable_since"] = stable
        if now - stable >= recovery_confirm:
            state["health_state"] = "OK"
            state["data_stale"] = False
            state["last_recovery_at"] = now
            state["stale_pending_since"] = 0
            state["stable_since"] = 0
            event = {
                "ts": int(now),
                "event_type": "DATA_RECOVERED",
                "level": "info",
                "kind": "mtf_data",
                "message": (
                    "行情已恢复，状态机继续运行\n\n"
                    "建议：等待下一根 1h 收盘重新确认；行情恢复本身不会立即产生操作信号。\n"
                    f"行情状态：{details or '连接正常'}"
                ),
                "dedupe_key": f"{state['symbol']}|mtf|v{STATE_VERSION}|data|recovered|{int(now)}",
                "state": state.get("state") or "IDLE",
                "zone_id": int(state.get("zone_id") or 0),
                "bar_time": int(now),
            }
        else:
            state["health_state"] = "STALE"
    else:
        # PENDING_STALE 在确认前恢复：直接取消，不发恢复通知。
        state["health_state"] = "OK"
        state["data_stale"] = False
        state["stale_pending_since"] = 0
        state["stable_since"] = 0

    return state, event
