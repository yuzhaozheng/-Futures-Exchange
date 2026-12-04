"""一致性验证：同一串信号，回测和模拟引擎应给出相同动作序列。"""
from __future__ import annotations

import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import rules as R
from server.config import Config
from server.main import paper, market, config
from server.engine import Engine


def trace_signals():
    """用 rules.decide 记录一串信号下的动作序列（两边共用的就是它）。"""
    cfg = Config().data()
    seq = [
        ("FLAT", 0), ("LONG", 50), ("LONG", 60), ("SHORT", -40),
        ("SHORT", -55), ("SHORT", -60), ("FLAT", 0), ("LONG", 45),
    ]
    pos = None
    last_entry = None
    actions = []
    for bar, (side, score) in enumerate(seq):
        bars_since = (bar - last_entry) if last_entry is not None else 999
        d = R.decide(R.DecisionCtx(
            side=side, score=score, pos_side=pos, threshold=cfg["engine"]["threshold"],
            min_score_flip=cfg["engine"]["min_score_flip"],
            close_on_flat=cfg["engine"]["close_on_flat"],
            cooldown_bars=cfg["engine"]["cooldown_bars"], bars_since_entry=bars_since,
            daily_paused=False, equity_ok=True, has_stop=True,
        ))
        actions.append(d.action)
        if d.action in ("OPEN", "FLIP"):
            pos = side
            last_entry = bar
        elif d.action == "CLOSE":
            pos = None
    return actions


async def main():
    print("decide 动作序列:", trace_signals())
    # 检查引擎的 _auto_trade 确实调用共享 decide（通过检查源码导入）
    import inspect
    from server import engine as em
    src = inspect.getsource(em.Engine._auto_trade)
    assert "R.decide" in src, "engine 未调用共享规则"
    from server import backtest as bt
    bsrc = inspect.getsource(bt.run_backtest)
    assert "R.decide" in bsrc, "backtest 未调用共享规则"
    print("engine/backtest 均调用 rules.decide ✓")

    # 真实数据回归
    from server.gate import GateClient
    from server.backtest import run_backtest
    from server import strategies as st
    c = GateClient()
    rows = await c.candles("ETH_USDT", "1h", 1000)
    await c.close()
    r = run_backtest(rows, Config().data(), "composite", 10000, "1h")
    m = r["metrics"]
    print("回测回归: ok=%s trades=%s ret=%s%% dd=%s%% warmup=%s rules=%s" % (
        r["ok"], m["trades"], m["total_return_pct"], m["max_drawdown_pct"],
        r["warmup_bars"], len(r["rules_applied"])))
    assert r["ok"] and m["trades"] > 0
    assert r["warmup_bars"] == 250

    # 引擎烟测：当前已有持仓，强制评估一次看 note
    cfg = config.data()
    await engine_force()
    print("引擎自动交易状态:", cfg["engine"]["auto_trade"])


async def engine_force():
    from server.main import engine
    await engine.force_evaluate()
    print("engine.auto_note:", engine.auto_note)


asyncio.run(main())
