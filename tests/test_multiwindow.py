"""多窗口聚合与固定参数验证的判定逻辑测试。"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import validation as V


def _fake_summary(verdict="stable", rate=0.7, med=2.0, worst=-5.0, stab=0.6):
    return {
        "segments": 5, "profitable_segments": 4, "profitable_rate": rate,
        "median_return": med, "worst_return": worst, "param_stability": stab,
        "verdict": verdict, "verdict_text": "fake",
    }


def test_multi_all_stable_passes(monkeypatch):
    monkeypatch.setattr(V, "walk_forward", lambda *a, **k: {"ok": True, "summary": _fake_summary(), "segments": []})
    candles = [{"t": i * 14400, "o": 1, "h": 1, "l": 1, "c": 1, "v": 1} for i in range(6400)]
    r = V.walk_forward_multi(candles, {}, windows=[(3000, 600, 600), (4000, 800, 800)])
    assert r["aggregate"]["verdict"] == "stable"
    assert r["aggregate"]["windows"] == 2


def test_multi_one_unstable_fails(monkeypatch):
    calls = {"n": 0}

    def fake(*a, **k):
        calls["n"] += 1
        return {"ok": True, "summary": _fake_summary(verdict="stable" if calls["n"] == 1 else "unstable"), "segments": []}

    monkeypatch.setattr(V, "walk_forward", fake)
    candles = [{"t": i * 14400, "o": 1, "h": 1, "l": 1, "c": 1, "v": 1} for i in range(6400)]
    r = V.walk_forward_multi(candles, {}, windows=[(3000, 600, 600), (4000, 800, 800)])
    assert r["aggregate"]["verdict"] == "unstable"
    assert r["aggregate"]["all_stable"] is False


def test_multi_low_profit_rate_fails(monkeypatch):
    monkeypatch.setattr(
        V, "walk_forward",
        lambda *a, **k: {"ok": True, "summary": _fake_summary(rate=0.4), "segments": []},
    )
    candles = [{"t": i * 14400, "o": 1, "h": 1, "l": 1, "c": 1, "v": 1} for i in range(6400)]
    r = V.walk_forward_multi(candles, {}, windows=[(3000, 600, 600), (4000, 800, 800)])
    assert r["aggregate"]["verdict"] == "unstable"


def test_fixed_validation_shape():
    # 构造先涨后跌再涨的行情，确保能产生分段与交易
    candles = []
    price = 100.0
    for i in range(7000):
        price += 0.05 if (i // 300) % 2 == 0 else -0.05
        candles.append({"t": i * 14400, "o": price, "h": price + 1,
                        "l": price - 1, "c": price, "v": 100})
    cfg = {
        "engine": {"threshold": 38.0, "cooldown_bars": 2, "min_score_flip": 12.0, "close_on_flat": False},
        "risk": {"fee_rate": 0.0005, "slippage_bps": 2.0, "stop_atr_mult": 2.0, "tp_rr": 2.5,
                 "trailing_atr_mult": 0.0, "risk_per_trade_pct": 1.0, "max_leverage": 3.0,
                 "max_daily_loss_pct": 6.0},
        "strategies": {
            "trend": {"enabled": True, "weight": 0.3, "fast": 20, "slow": 50, "trend_filter": 200, "adx_min": 18},
            "macd": {"enabled": True, "weight": 0.2, "fast": 12, "slow": 26, "signal": 9},
            "rsi": {"enabled": True, "weight": 0.2, "period": 14, "oversold": 30, "overbought": 70,
                    "bb_period": 20, "bb_std": 2.0},
            "breakout": {"enabled": True, "weight": 0.2, "lookback": 20, "vol_mult": 1.4},
            "momentum": {"enabled": True, "weight": 0.1, "obv_period": 10, "roc_period": 10, "vol_period": 20},
        },
    }
    r = V.walk_forward_fixed(candles, cfg, windows=[(3000, 600, 600)])
    assert r["ok"]
    assert r["aggregate"]["segments"] > 0
    assert r["aggregate"]["verdict"] in ("stable", "unstable")


if __name__ == "__main__":
    import inspect

    class MP:
        def __init__(self):
            self.saved = {}

        def setattr(self, obj, name, val):
            self.saved[name] = getattr(obj, name)
            setattr(obj, name, val)

    fns = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for name, fn in fns:
        if "monkeypatch" in inspect.signature(fn).parameters:
            mp = MP()
            fn(mp)
            for k, v in mp.saved.items():
                setattr(V, k, v)
        else:
            fn()
        print("PASS", name)
    print(f"\n{len(fns)} tests passed")