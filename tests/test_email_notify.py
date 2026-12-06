"""邮件推荐变动通知：配置清洗、正文生成与队列行为测试。"""
from __future__ import annotations

import asyncio
import copy
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.config import sanitize
from server.notify import Notifier


class DummyConfig:
    def __init__(self, cfg):
        self._cfg = cfg

    def data(self):
        return copy.deepcopy(self._cfg)


class DummyPaper:
    def alerts(self, *args, **kwargs):
        return []


class DummyMarket:
    symbol = "ETH_USDT"
    last_price = 1600.0


def base_cfg():
    cfg = sanitize({})
    cfg["notify"]["email"].update({
        "enabled": True,
        "smtp_host": "smtp.qq.com",
        "smtp_port": 465,
        "security": "ssl",
        "username": "sender@qq.com",
        "password": "auth-code",
        "from": "sender@qq.com",
        "to": "one@qq.com; two@qq.com",
    })
    return cfg


def test_sanitize():
    cfg = sanitize({
        "notify": {
            "email": {
                "smtp_port": 99999,
                "security": "bad",
                "username": "sender@qq.com",
                "password": "auth-code",
                "to": "one@qq.com; bad-address; two@qq.com",
            }
        }
    })
    e = cfg["notify"]["email"]
    assert e["smtp_port"] == 65535
    assert e["security"] == "ssl"
    assert e["from"] == "sender@qq.com"
    assert e["to"] == "one@qq.com,two@qq.com"
    print("sanitize OK")


def test_recommendation_text():
    cfg = base_cfg()
    n = Notifier(DummyConfig(cfg), DummyPaper(), DummyMarket())
    sig = {
        "symbol": "ETH_USDT",
        "interval": "1h",
        "side": "LONG",
        "score": 55.2,
        "threshold": 38,
        "price": 1600.0,
        "time": 1796400000,
        "bar_time": 1796400000,
        "bar_close_time": 1796403600,
        "evaluated_at": 1796403602.5,
        "regime": {"trend": "强趋势", "volatility": "波动正常"},
        "strategies": [
            {"label": "EMA 趋势跟随", "enabled": True, "score": 80.0},
            {"label": "RSI 均值回归", "enabled": True, "score": -10.0},
        ],
    }
    subject, body = n._recommendation_text({
        "signal": sig, "prev_side": "FLAT", "prev_score": 12.3,
    })
    assert "观望 → 做多" in subject
    assert "综合评分：+12.3 → +55.2" in body
    assert "K 线区间：" in body
    assert "K 线收盘价（信号价）：1,600.00" in body
    assert "信号生成：" in body
    assert "邮件生成：" in body
    assert "收盘后计算：2.5 秒" in body
    assert "EMA 趋势跟随：+80.0" in body
    print("text OK")


async def test_queue():
    cfg = base_cfg()
    n = Notifier(DummyConfig(cfg), DummyPaper(), DummyMarket())
    prev = {"side": "FLAT", "score": 10.5}
    sig = {"symbol": "ETH_USDT", "side": "LONG", "score": 50, "threshold": 38, "price": 1600}
    await n.notify_recommendation_change(sig, prev)
    assert n._email_queue.qsize() == 1
    event = n._email_queue.get_nowait()
    assert event["prev_side"] == "FLAT"
    assert event["prev_score"] == 10.5
    await n.notify_recommendation_change(sig, None)
    assert n._email_queue.empty()
    print("queue OK")


def test_closed_candles_wait_for_final_refresh():
    from server.market import MarketFeed

    class Client:
        pass

    m = MarketFeed({"symbol": "ETH_USDT", "engine": {"interval": "5m"}}, Client())
    now = time.time()
    sec = 300
    current_open = int(now // sec) * sec
    previous_open = current_open - sec
    m.candles["5m"] = [{
        "t": previous_open, "o": 100, "h": 101, "l": 99, "c": 100.5, "v": 1,
    }]
    # 已到收盘时刻，但缓存仍来自收盘前：不能把最后一根当成最终 K 线。
    m._last_rest["5m"] = previous_open + sec - 1
    assert m.closed_candles("5m") == []
    # 收盘后完成一次刷新，才允许引擎评估。
    m._last_rest["5m"] = previous_open + sec + 1
    rows = m.closed_candles("5m")
    assert len(rows) == 1 and rows[-1]["t"] == previous_open
    print("closed candle freshness OK")


def test_engine_hook():
    import inspect
    from server.engine import Engine
    src = inspect.getsource(Engine._evaluate)
    assert "notify_recommendation_change" in src
    assert "bar_close_time" in src
    assert "evaluated_at" in src
    main_src = Path("server/main.py").read_text(encoding="utf-8")
    assert "Engine(config, market, paper, live, notifier)" in main_src
    assert "force_evaluate(notify_change=False)" in main_src
    print("engine hook OK")


def main():
    test_sanitize()
    test_recommendation_text()
    asyncio.run(test_queue())
    test_closed_candles_wait_for_final_refresh()
    test_engine_hook()
    print("email notify tests passed")


if __name__ == "__main__":
    main()
