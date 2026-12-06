"""规则一致性单测：回测与实时引擎共用同一套 rules.decide。

运行：python -m pytest tests/test_rules.py -q
或：  python tests/test_rules.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import rules as R


def ctx(**kw):
    base = dict(
        side="FLAT", score=0.0, pos_side=None, threshold=38.0, min_score_flip=12.0,
        close_on_flat=False, cooldown_bars=2, bars_since_entry=999,
        daily_paused=False, equity_ok=True, has_stop=True,
    )
    base.update(kw)
    return R.DecisionCtx(**base)


def test_equity_dead():
    d = R.decide(ctx(equity_ok=False, side="LONG"))
    assert d.action == "STOP"


def test_daily_paused():
    d = R.decide(ctx(daily_paused=True, side="LONG"))
    assert d.action == "PAUSE"


def test_flat_with_pos_closes_only_if_configured():
    assert R.decide(ctx(side="FLAT", pos_side="LONG", close_on_flat=True)).action == "CLOSE"
    assert R.decide(ctx(side="FLAT", pos_side="LONG", close_on_flat=False)).action == "HOLD"


def test_same_side_holds():
    d = R.decide(ctx(side="LONG", pos_side="LONG", score=90))
    assert d.action == "HOLD"


def test_flip_requires_extra_score():
    # 刚好越过阈值但没到 threshold + min_score_flip → 只平不反手
    d = R.decide(ctx(side="SHORT", pos_side="LONG", score=-40.0))
    assert d.action == "CLOSE"
    assert "强度不足" in d.note
    # 强度足够 → FLIP
    d2 = R.decide(ctx(side="SHORT", pos_side="LONG", score=-55.0))
    assert d2.action == "FLIP"


def test_cooldown():
    d = R.decide(ctx(side="LONG", score=50, bars_since_entry=1, cooldown_bars=2))
    assert d.action == "HOLD"
    d2 = R.decide(ctx(side="LONG", score=50, bars_since_entry=2, cooldown_bars=2))
    assert d2.action == "OPEN"


def test_no_stop_skips():
    assert R.decide(ctx(side="LONG", has_stop=False)).action == "HOLD"
    d = R.decide(ctx(side="SHORT", pos_side="LONG", score=-80, has_stop=False))
    assert d.action == "CLOSE"


def test_slip_direction():
    assert R.apply_slip(100, 1, 10) > 100      # 买入向上偏
    assert R.apply_slip(100, -1, 10) < 100     # 卖出向下偏
    assert R.close_slip(100, 1, 10) < 100      # 平多向下
    assert R.close_slip(100, -1, 10) > 100     # 平空向上


def test_stop_priority_long():
    # 同时触及止损和止盈 → 止损优先
    hit = R.check_stop_tp("LONG", 100, 120, 89, stop=90, tp=110, slip_bps=0)
    assert hit and hit[0] == "止损" and abs(hit[1] - 90) < 1e-9


def test_stop_priority_short():
    hit = R.check_stop_tp("SHORT", 100, 111, 80, stop=110, tp=90, slip_bps=0)
    assert hit and hit[0] == "止损" and abs(hit[1] - 110) < 1e-9


def test_trailing_long_never_widens():
    stop, moved = R.update_trailing("LONG", 100, 110, 95, atr=5, mult=2, cur_stop=95)
    assert moved and stop == 100          # 110 - 10 = 100，上移
    stop2, moved2 = R.update_trailing("LONG", 110, 105, 100, atr=5, mult=2, cur_stop=100)
    assert not moved2 and stop2 == 100    # 回撤时不下移


def test_trailing_short_never_widens():
    stop, moved = R.update_trailing("SHORT", 100, 105, 90, atr=5, mult=2, cur_stop=105)
    assert moved and stop == 100          # 90 + 10 = 100，下移
    stop2, moved2 = R.update_trailing("SHORT", 90, 95, 100, atr=5, mult=2, cur_stop=100)
    assert not moved2 and stop2 == 100


def test_daily_breached():
    assert R.daily_breached(9400, 10000, 6.0) is True    # 正好 6%，含边界
    assert R.daily_breached(9401, 10000, 6.0) is False   # 5.99%，未触发


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print(f"\n{len(fns)} tests passed")
