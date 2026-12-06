"""策略升级测试：状态权重、迟滞方向、确认条件与跳空成交。"""
from __future__ import annotations

import copy
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import rules as R
from server import strategies as st
from server.config import Config, sanitize
from server.paper import PaperBroker


def _cfg():
    cfg = Config().data()
    cfg["engine"]["threshold"] = 38.0
    cfg["engine"]["exit_threshold"] = 0.0
    cfg["engine"]["min_score_flip"] = 12.0
    return cfg


def test_direction_hysteresis():
    cfg = _cfg()
    assert st.resolve_side(38, "FLAT", cfg) == "LONG"
    assert st.resolve_side(20, "LONG", cfg) == "LONG"
    assert st.resolve_side(-40, "LONG", cfg) == "FLAT"
    assert st.resolve_side(-40, "FLAT", cfg) == "SHORT"
    assert st.resolve_side(-55, "LONG", cfg) == "SHORT"
    cfg["engine"]["exit_threshold"] = 20.0
    assert st.resolve_side(19.9, "LONG", cfg) == "FLAT"
    from server.rules import DecisionCtx
    d = R.decide(DecisionCtx(
        side="LONG", score=20, pos_side=None, threshold=38, min_score_flip=12,
        close_on_flat=False, cooldown_bars=0, bars_since_entry=999,
        daily_paused=False, equity_ok=True, has_stop=True,
    ))
    assert d.action == "HOLD" and "重新达到入场阈值" in d.note
    print("direction hysteresis OK")


def test_regime_weights():
    cfg = _cfg()
    base = {"params": cfg["strategies"]}
    trend = {**base, "adx": [30.0]}
    rng = {**base, "adx": [12.0]}
    transition = {**base, "adx": [20.0]}
    wt = st._effective_weights(trend, 0, cfg)
    wr = st._effective_weights(rng, 0, cfg)
    wm = st._effective_weights(transition, 0, cfg)
    assert wt["rsi"] == 0 and abs(sum(wt.values()) - 1.0) < 1e-9
    assert wr["rsi"] > wr["trend"] and abs(sum(wr.values()) - 1.0) < 1e-9
    assert all(v == 0 for v in wm.values())
    print("regime weights OK")


def test_rsi_requires_reentry():
    cfg = _cfg()
    ctx = {
        "params": cfg["strategies"],
        "rsi": [25.0, 31.0],
        "closes": [100.0, 101.0],
        "bb_up": [110.0, 110.0],
        "bb_dn": [95.0, 95.0],
        "adx": [15.0, 15.0],
    }
    assert st.rsi_score(ctx, 0) == 0.0
    assert st.rsi_score(ctx, 1) == 100.0
    ctx["rsi"] = [29.0, 31.0]
    ctx["closes"] = [100.0, 99.0]
    assert st.rsi_score(ctx, 1) == 80.0
    print("RSI confirmation OK")


def test_breakout_requires_volume_and_adx():
    cfg = _cfg()
    ctx = {
        "params": cfg["strategies"],
        "don_up": [100.0], "don_dn": [90.0], "closes": [101.0],
        "vols": [100.0], "vol_ma": [100.0], "adx": [30.0],
    }
    assert st.breakout_score(ctx, 0) == 0.0
    ctx["vols"] = [150.0]
    ctx["adx"] = [19.0]
    assert st.breakout_score(ctx, 0) == 0.0
    ctx["adx"] = [20.0]
    assert st.breakout_score(ctx, 0) == 100.0
    print("breakout confirmation OK")


def test_protection_and_gap_fill():
    stop, tp = R.build_protection("LONG", 100.0, 2.0, 2.0, 2.5)
    assert stop == 96.0 and tp == 110.0
    hit = R.check_stop_tp("LONG", 92.0, 101.0, 89.0, 95.0, 110.0, 0.0, open_price=90.0)
    assert hit and hit[0] == "止损" and hit[1] == 90.0
    hit = R.check_stop_tp("SHORT", 108.0, 111.0, 99.0, 105.0, 90.0, 0.0, open_price=110.0)
    assert hit and hit[0] == "止损" and hit[1] == 110.0
    print("protection/gap OK")


def test_daily_loss_risk_exit():
    from server.rules import DecisionCtx
    d = R.decide(DecisionCtx(
        side="LONG", score=50, pos_side="LONG", threshold=38, min_score_flip=12,
        close_on_flat=False, cooldown_bars=0, bars_since_entry=10,
        daily_paused=True, equity_ok=True, has_stop=True,
    ))
    assert d.action == "CLOSE" and "风险平仓" in d.note
    print("daily loss risk exit OK")


def test_paper_day_state_persists():
    cfg = sanitize({})
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "paper.db"
        a = PaperBroker(path, cfg)
        a._day_roll(10000.0)
        expected_key = a._day_key
        expected_start = a._day_start_equity
        a.conn.close()
        b = PaperBroker(path, cfg)
        assert b._day_key == expected_key
        assert b._day_start_equity == expected_start
        assert b.daily_loss_breached(expected_start * 0.94)
        b.conn.close()
    print("paper day state persistence OK")


def main():
    test_direction_hysteresis()
    test_regime_weights()
    test_rsi_requires_reentry()
    test_breakout_requires_volume_and_adx()
    test_protection_and_gap_fill()
    test_daily_loss_risk_exit()
    test_paper_day_state_persists()
    print("strategy v2 tests passed")


if __name__ == "__main__":
    main()
