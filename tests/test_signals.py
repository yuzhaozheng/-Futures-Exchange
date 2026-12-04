"""门控信号测试：高周期映射不得使用未来数据。"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import signals as sg
from server import strategies as st
from server.config import Config


def make_candles(n=600, interval="1h", base=100.0):
    step = sg.SEC[interval]
    t0 = 1700000000 - 1700000000 % step
    rows = []
    price = base
    for i in range(n):
        price += ((i * 37) % 11 - 5) * 0.3
        rows.append({"t": t0 + i * step, "o": price, "h": price + 1.0,
                     "l": price - 1.0, "c": price, "v": 100 + i % 7})
    return rows


def test_htf_mapping_only_closed_bars():
    rows = make_candles(600)
    htf = sg._aggregate(rows, sg.HTF_FACTOR, sg.SEC["1h"])
    mapping = sg._map_htf(rows, htf)
    step = sg.SEC["1h"]
    checked = 0
    for i, g in enumerate(mapping):
        if g is None:
            continue
        closed_at = (htf["keys"][g] + 1) * htf["step"]
        assert closed_at <= rows[i]["t"] + step, (i, g, closed_at, rows[i]["t"] + step)
        checked += 1
    assert checked > 400


def test_future_bar_does_not_change_past_signals():
    rows = make_candles(800)
    cfg = Config().data()
    ctx = st.build_context(rows, cfg)
    a = sg.gate_series(rows, ctx, "1h")

    # 篡改最后一根（模拟"未来"数据），历史信号必须完全不变
    tampered = [dict(r) for r in rows]
    tampered[-1]["c"] = rows[-1]["c"] * 1.5
    tampered[-1]["h"] = rows[-1]["h"] * 1.5
    ctx2 = st.build_context(tampered, cfg)
    b = sg.gate_series(tampered, ctx2, "1h")

    assert a["sides"][:-1] == b["sides"][:-1]
    assert a["htf_up"][:-1] == b["htf_up"][:-1]


def test_neutral_adx_blocks_entries():
    rows = make_candles(500)
    # 人为构造 ADX 20-25 的中性区间：直接检查实现逻辑
    cfg = Config().data()
    ctx = st.build_context(rows, cfg)
    g = sg.gate_series(rows, ctx, "1h")
    for i, side in enumerate(g["sides"]):
        if side == 0:
            continue
        adx = ctx["adx"][i]
        assert adx is not None
        assert adx >= sg.TREND_ADX or adx <= sg.RANGE_ADX, (i, adx, side)


def test_gated_backtest_runs():
    from server.backtest import run_backtest

    rows = make_candles(1200)
    cfg = Config().data()
    r = run_backtest(rows, cfg, "gated", 10000, "1h", warmup_bars=250)
    assert r["ok"]
    assert "gate" in r


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print(f"\n{len(fns)} tests passed")