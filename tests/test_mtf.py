"""多周期状态机、去重与通知策略测试。"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import mtf
from server.config import sanitize
from server.paper import PaperBroker


def cfg():
    c = sanitize({})
    c["engine"]["threshold"] = 38.0
    return c


def bias(side="SHORT", *, price=100.0, now=1_000_000):
    return {
        "ready": True,
        "side": side,
        "display_side": side,
        "score": -50.0 if side == "SHORT" else 0.0,
        "threshold": 38.0,
        "price": price,
        "ema20": 100.0,
        "ema50": 102.0,
        "ema200": 110.0,
        "adx": 30.0,
        "pdi": 10.0,
        "mdi": 25.0,
        "atr": 10.0,
        "atr_pct": 1.0,
        "bar_time": now,
        "bar_close_time": now + 14400,
        "provisional": False,
        "complete_1h_bars": 0,
    }


def confirm(side="SHORT", *, now=1_000_000):
    return {
        "ready": True,
        "confirmed": side in ("LONG", "SHORT"),
        "confirmed_side": side,
        "side": side,
        "score": -50.0 if side == "SHORT" else 50.0,
        "threshold": 38.0,
        "opposite": False,
        "bars_confirmed": 1,
        "confirmation_bars": 1,
        "bar_time": now,
        "bar_close_time": now + 3600,
        "price": 100.0,
    }


def risk(active=False, key="", *, now=1_000_000):
    return {
        "ready": True,
        "active": active,
        "block_action": False,
        "key": key,
        "reason": "15m 风险" if active else "",
        "level": "warn" if active else "info",
        "score": 0.0,
        "atr_pct": 1.0,
        "bar_time": now,
        "bar_close_time": now + 900,
        "price": 100.0,
    }


def test_config_defaults():
    c = cfg()
    assert c["engine"]["mtf"]["enabled"] is True
    assert c["engine"]["mtf"]["bias_interval"] == "4h"
    assert c["engine"]["mtf"]["confirm_interval"] == "1h"
    assert c["engine"]["mtf"]["risk_interval"] == "15m"
    assert c["notify"]["events"]["actionable"] is True
    assert c["notify"]["events"]["watch"] is False
    print("config defaults OK")


def test_state_machine_and_cooldown():
    c = cfg()
    state = mtf.new_state("ETH_USDT", c)
    b = bias("SHORT", now=1_000_000)
    q = confirm("SHORT", now=1_000_000)
    r = risk(False, now=1_000_000)

    state, event = mtf.transition(state, bias=b, confirm=q, risk=r, cfg=c,
                                  now_ts=1_000_000, price=100.0)
    assert state["state"] == "WATCH"
    assert event["event_type"] == "WATCH"

    state, event = mtf.transition(state, bias=None, confirm=q, risk=r, cfg=c,
                                  now_ts=1_000_100, price=100.0)
    assert state["state"] == "ACTIONABLE"
    assert event["event_type"] == "ACTIONABLE"

    state, event = mtf.transition(state, bias=None, confirm=q, risk=r, cfg=c,
                                  now_ts=1_000_200, price=100.0)
    assert state["state"] == "HOLD"
    assert event is None

    flat = bias("FLAT", now=1_000_300)
    state, event = mtf.transition(state, bias=flat, confirm=q, risk=r, cfg=c,
                                  now_ts=1_000_300, price=100.0)
    assert state["state"] == "COOLDOWN"
    assert event["event_type"] == "INVALIDATED"
    assert state["cooldown_until"] > 1_000_300

    # 冷却结束后重新进入观察区，Zone 必须递增。
    old_zone = state["zone_id"]
    state, event = mtf.transition(state, bias=bias("SHORT", now=1_014_801),
                                  confirm=q, risk=r, cfg=c,
                                  now_ts=1_014_801, price=100.0)
    assert state["state"] == "WATCH"
    assert state["zone_id"] > old_zone
    assert event["event_type"] == "WATCH"
    print("state machine/cooldown OK")


def test_risk_cooldown():
    c = cfg()
    state = mtf.new_state("ETH_USDT", c)
    b = bias("SHORT")
    q = confirm("SHORT")
    state, event = mtf.transition(state, bias=b, confirm=q, risk=risk(False), cfg=c,
                                  now_ts=1_000_000, price=100.0)
    assert state["state"] == "WATCH"

    q_flat = confirm("FLAT")
    state, event = mtf.transition(state, bias=None, confirm=q_flat, risk=risk(True, "atr_spike"),
                                  cfg=c, now_ts=1_000_100, price=100.0)
    assert event and event["event_type"] == "RISK"
    last = event["ts"]

    state, event = mtf.transition(state, bias=None, confirm=q_flat, risk=risk(True, "atr_spike"),
                                  cfg=c, now_ts=last + 1801, price=100.0)
    assert event is None

    # 风险消失后再次出现，才允许重新提醒。
    state, event = mtf.transition(state, bias=None, confirm=q_flat, risk=risk(False),
                                  cfg=c, now_ts=last + 2000, price=100.0)
    assert event is None
    state, event = mtf.transition(state, bias=None, confirm=q_flat, risk=risk(True, "atr_spike"),
                                  cfg=c, now_ts=last + 4001, price=100.0)
    assert event and event["event_type"] == "RISK"
    assert "【结论】暂不追单" in event["message"]
    print("risk episode cooldown OK")


def test_health_transition():
    c = cfg()
    state = mtf.new_state("ETH_USDT", c)
    state, event = mtf.health_transition(
        state, stale=True, now_ts=1_000_000, symbol="ETH_USDT", cfg=c,
        status={"ws": False, "age_sec": 20},
    )
    assert event is None
    assert state["health_state"] == "PENDING_STALE"

    state, event = mtf.health_transition(
        state, stale=True, now_ts=1_000_031, symbol="ETH_USDT", cfg=c,
        status={"ws": False, "age_sec": 50},
    )
    assert event and event["event_type"] == "DATA_STALE"
    assert "暂不操作" in event["message"]

    # 恢复必须稳定一段时间才通知，短暂恢复不重复发消息。
    state, event = mtf.health_transition(
        state, stale=False, now_ts=1_000_040, symbol="ETH_USDT", cfg=c,
        status={"ws": True, "age_sec": 1},
    )
    assert event is None
    state, event = mtf.health_transition(
        state, stale=False, now_ts=1_000_071, symbol="ETH_USDT", cfg=c,
        status={"ws": True, "age_sec": 1},
    )
    assert event and event["event_type"] == "DATA_RECOVERED"
    state, event = mtf.health_transition(
        state, stale=False, now_ts=1_000_100, symbol="ETH_USDT", cfg=c,
        status={"ws": True, "age_sec": 1},
    )
    assert event is None
    print("health transition OK")


def test_provisional_4h_no_future_data():
    c = cfg()
    period = mtf.SEC["4h"]
    bucket = 1_700_000_000 // period * period
    now = bucket + 2 * mtf.SEC["1h"] + 10
    four = []
    price = 100.0
    for i in range(260):
        t = bucket - (260 - i) * period
        four.append({"t": t, "o": price, "h": price + 1, "l": price - 1,
                     "c": price + 0.2, "v": 10})
        price += 0.2
    one = [
        {"t": bucket, "o": 110, "h": 111, "l": 109, "c": 110.5, "v": 5},
        {"t": bucket + 3600, "o": 110.5, "h": 112, "l": 110, "c": 111.5, "v": 6},
        # 这根 1h 还没收盘，不能被临时 4h 使用。
        {"t": bucket + 7200, "o": 111.5, "h": 120, "l": 111, "c": 119.5, "v": 20},
    ]
    snap = mtf.build_provisional_4h(four, one, c, now)
    assert snap is not None
    assert snap["provisional"] is True
    assert snap["complete_1h_bars"] == 2
    assert snap["price"] < 119.0
    print("provisional no-future OK")


def test_alert_dedupe():
    c = cfg()
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "paper.db"
        paper = PaperBroker(p, c)
        a = paper.add_alert("signal", "mtf_action", "x", dedupe_key="same-key")
        b = paper.add_alert("signal", "mtf_action", "x", dedupe_key="same-key")
        rows = paper.alerts(10)
        assert a["id"] == b["id"]
        assert len(rows) == 1
        assert rows[0]["dedupe_key"] == "same-key"
        paper.conn.close()
    print("alert dedupe OK")


def test_engine_mtf_shadow_integration():
    import asyncio
    from server.engine import Engine

    class Cfg:
        def __init__(self, data):
            self._data = data

        def data(self):
            return {**self._data}

    class Market:
        symbol = "ETH_USDT"
        active_interval = "4h"
        last_price = 100.0

        def __init__(self):
            self.series = {}
            start = 1_600_000_000
            for iv, n, step in (("4h", 300, 14400), ("1h", 700, 3600), ("15m", 1000, 900)):
                rows = []
                price = 100.0
                t0 = start - start % step - n * step
                for i in range(n):
                    price += 0.05
                    rows.append({
                        "t": t0 + i * step, "o": price - 0.02, "h": price + 0.3,
                        "l": price - 0.3, "c": price, "v": 100 + i % 11,
                    })
                self.series[iv] = rows

        def closed_candles(self, interval, limit=800):
            return self.series.get(interval, [])[-limit:]

        def status(self):
            return {"ws": True, "stale": False, "age_sec": 1, "last_error": ""}

    class Paper:
        def __init__(self):
            self.state = {}
            self.alerts = []

        def positions(self, only_open=True):
            return []

        def state_get(self, key, default=""):
            return self.state.get(key, default)

        def state_set(self, key, value):
            self.state[key] = value

        def state_delete(self, key):
            self.state.pop(key, None)

        def add_alert(self, *args, **kwargs):
            self.alerts.append((args, kwargs))
            return {"id": len(self.alerts)}

    c = cfg()
    paper = Paper()
    engine = Engine(Cfg(c), Market(), paper, object(), None)

    async def go():
        await engine._evaluate_mtf(c, 100.0, force=True)

    asyncio.run(go())
    assert engine.mtf_snapshot["updated_at"] > 0
    assert engine.mtf_state["version"] == mtf.STATE_VERSION
    assert engine.mtf_snapshot["intervals"]["bias"] == "4h"
    assert "engine_mtf_v1" in paper.state
    print("engine mtf shadow integration OK")


def main():
    test_config_defaults()
    test_state_machine_and_cooldown()
    test_risk_cooldown()
    test_health_transition()
    test_provisional_4h_no_future_data()
    test_alert_dedupe()
    test_engine_mtf_shadow_integration()
    print("mtf tests passed")


if __name__ == "__main__":
    main()
