"""行情源：Gate USDT 永续 REST 种子 + WebSocket 实时（ticker / trade / order book）。

设计：
- 每个周期维护一份 K 线缓存（默认 600 根），REST 定时刷新，覆盖正在形成的那一根
- WebSocket 推送最新价、逐笔成交、盘口
- 断线自动重连，REST 兜底，状态暴露给前端
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Optional

import websockets

from .gate import GateClient, WS_URL
from .indicators import sma

log = logging.getLogger("market")

INTERVALS = ["1m", "5m", "15m", "30m", "1h", "4h", "1d"]
INTERVAL_SEC = {
    "1m": 60, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "4h": 14400, "8h": 28800, "1d": 86400,
}


class MarketFeed:
    def __init__(self, cfg: dict[str, Any], client: GateClient):
        self.cfg = cfg
        self.client = client
        self.symbol = cfg["symbol"]
        self.candles: dict[str, list[dict[str, Any]]] = {}
        self.ticker: dict[str, Any] = {}
        self.ticker_rest: dict[str, Any] = {}
        self.last_price: float = 0.0
        self.prev_price: float = 0.0
        self.book: dict[str, Any] = {"bids": [], "asks": [], "ts": 0}
        self.trades: list[dict[str, Any]] = []
        self.funding: dict[str, Any] = {}
        self.stats: dict[str, Any] = {}
        self.contract: dict[str, Any] = {}
        self.active_interval = cfg["engine"]["interval"]
        self.ws_connected = False
        self.last_msg_ts = 0.0
        self.last_error = ""
        self._running = False
        self._tasks: list[asyncio.Task] = []
        self._last_rest: dict[str, float] = {}
        self._lock = asyncio.Lock()
        self._switch_lock = asyncio.Lock()

    # ---------------- 生命周期 ----------------
    async def start(self) -> None:
        self._running = True
        await self.seed()
        self._tasks = [
            asyncio.create_task(self._ws_loop(), name="ws-loop"),
            asyncio.create_task(self._rest_loop(), name="rest-loop"),
        ]

    async def stop(self) -> None:
        self._running = False
        for t in self._tasks:
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def switch_symbol(self, symbol: str) -> None:
        """切换合约：停掉 WS/REST、清空缓存、按新币种重新拉数据。"""
        symbol = symbol.upper()
        async with self._switch_lock:
            if symbol == self.symbol:
                return
            await self.stop()
            self.symbol = symbol
            self.candles.clear()
            self.ticker.clear()
            self.ticker_rest.clear()
            self.trades.clear()
            self.book = {"bids": [], "asks": [], "ts": 0}
            self.funding = {}
            self.stats = {}
            self.contract = {}
            self.last_price = 0.0
            self.prev_price = 0.0
            self.last_msg_ts = 0.0
            self.ws_connected = False
            self.last_error = ""
            self._last_rest.clear()
            await self.start()

    async def seed(self) -> None:
        try:
            self.contract = await self.client.contract(self.symbol)
        except Exception as exc:  # noqa: BLE001
            log.warning("contract 获取失败: %s", exc)
        await asyncio.gather(*(self._fetch_interval(iv, 600) for iv in INTERVALS), return_exceptions=True)
        try:
            self.ticker_rest = await self.client.ticker(self.symbol)
            self._apply_ticker(self.ticker_rest)
        except Exception as exc:  # noqa: BLE001
            log.warning("ticker 获取失败: %s", exc)
        await self._fetch_meta()

    async def _fetch_interval(self, interval: str, limit: int = 600) -> None:
        try:
            rows = await self.client.candles(self.symbol, interval, limit)
            if rows:
                self._merge(interval, rows)
                self._last_rest[interval] = time.time()
        except Exception as exc:  # noqa: BLE001
            log.warning("K线获取失败 %s: %s", interval, exc)
            self.last_error = str(exc)

    def _merge(self, interval: str, rows: list[dict[str, Any]]) -> None:
        cur = self.candles.get(interval) or []
        by_t = {int(c["t"]): c for c in cur}
        for c in rows:
            by_t[int(c["t"])] = c
        merged = [by_t[k] for k in sorted(by_t)]
        self.candles[interval] = merged[-1200:]

    async def _fetch_meta(self) -> None:
        try:
            self.funding = await self.client.funding_rate(self.symbol, 24)
        except Exception as exc:  # noqa: BLE001
            log.debug("funding 失败: %s", exc)
        try:
            stats = await self.client.contract_stats(self.symbol, "5m", 24)
            if stats:
                stats.sort(key=lambda x: x.get("time", 0))
                self.stats = stats[-1]
                self.stats["history"] = stats[-24:]
        except Exception as exc:  # noqa: BLE001
            log.debug("stats 失败: %s", exc)

    # ---------------- REST 轮询 ----------------
    async def _rest_loop(self) -> None:
        while self._running:
            try:
                now = time.time()
                active = self.active_interval
                mtf = (self.cfg.get("engine", {}) or {}).get("mtf", {}) or {}
                mtf_fast = {str(mtf.get("confirm_interval") or "1h"),
                            str(mtf.get("risk_interval") or "15m")}
                order = ([active] if active in INTERVALS else []) + [iv for iv in INTERVALS if iv != active]
                for iv in order:
                    # 当前周期 2 秒；MTF 确认/风险周期 10 秒；其余周期 30 秒。
                    every = 2.0 if iv == active else (10.0 if iv in mtf_fast else 30.0)
                    if now - self._last_rest.get(iv, 0) >= every:
                        await self._fetch_interval(iv, 600)
                if now - self._last_rest.get("__meta", 0) >= 20:
                    self._last_rest["__meta"] = now
                    await self._fetch_meta()
                if now - self._last_rest.get("__ticker", 0) >= 15:
                    self._last_rest["__ticker"] = now
                    self.ticker_rest = await self.client.ticker(self.symbol)
                    if self.last_price <= 0:
                        self._apply_ticker(self.ticker_rest)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("rest loop: %s", exc)
                self.last_error = str(exc)
            await asyncio.sleep(1.0)

    # ---------------- WebSocket ----------------
    async def _ws_loop(self) -> None:
        backoff = 2.0
        while self._running:
            try:
                async with websockets.connect(
                    WS_URL, ping_interval=20, ping_timeout=20, max_queue=512, close_timeout=5,
                ) as ws:
                    log.info("Gate WS 已连接")
                    self.ws_connected = True
                    self.last_error = ""
                    backoff = 2.0
                    subs = [
                        ("futures.tickers", [self.symbol]),
                        ("futures.trades", [self.symbol]),
                        ("futures.order_book", [self.symbol, "10", "0"]),
                    ]
                    for channel, payload in subs:
                        await ws.send(json.dumps({
                            "time": int(time.time()), "channel": channel,
                            "event": "subscribe", "payload": payload,
                        }))
                    last_ping = time.time()
                    while self._running:
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except asyncio.TimeoutError:
                            if time.time() - last_ping > 15:
                                await ws.send(json.dumps({"time": int(time.time()), "channel": "futures.ping"}))
                                last_ping = time.time()
                            continue
                        self.last_msg_ts = time.time()
                        self._handle(raw)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.ws_connected = False
                self.last_error = str(exc)
                log.warning("WS 断开: %s，%.0fs 后重连", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(30.0, backoff * 1.7)
        self.ws_connected = False

    def _handle(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return
        channel = msg.get("channel")
        event = msg.get("event")
        result = msg.get("result")
        if event == "subscribe":
            if isinstance(result, dict) and result.get("status") != "success":
                log.warning("订阅失败 %s: %s", channel, result)
            return
        if channel == "futures.tickers" and isinstance(result, list):
            for t in result:
                self._apply_ticker(t)
        elif channel == "futures.trades" and isinstance(result, list):
            for tr in result:
                try:
                    ts = int(tr.get("create_time") or time.time())
                    if ts > 10_000_000_000:
                        ts //= 1000
                    self.trades.append({
                        "price": float(tr["price"]),
                        "size": float(tr["size"]),
                        "ts": ts,
                    })
                except (KeyError, TypeError, ValueError):
                    continue
            if len(self.trades) > 300:
                del self.trades[:-300]
            if self.trades:
                self._set_price(self.trades[-1]["price"])
        elif channel == "futures.order_book" and isinstance(result, dict):
            try:
                self.book = {
                    "bids": [[float(x["p"]), float(x["s"])] for x in result.get("bids", [])],
                    "asks": [[float(x["p"]), float(x["s"])] for x in result.get("asks", [])],
                    "ts": int(time.time()),
                }
            except (KeyError, TypeError, ValueError):
                pass

    def _apply_ticker(self, t: dict[str, Any]) -> None:
        if not t:
            return
        self.ticker.update(t)
        try:
            if t.get("last"):
                self._set_price(float(t["last"]))
        except (TypeError, ValueError):
            pass

    def _set_price(self, price: float) -> None:
        if price <= 0:
            return
        if self.last_price:
            self.prev_price = self.last_price
        self.last_price = price

    # ---------------- 查询 ----------------
    def all_candles(self, interval: str) -> list[dict[str, Any]]:
        return self.candles.get(interval) or []

    def closed_candles(self, interval: str, limit: int = 800) -> list[dict[str, Any]]:
        rows = self.candles.get(interval) or []
        sec = INTERVAL_SEC.get(interval, 300)
        now = time.time()
        closed = [c for c in rows if int(c["t"]) + sec <= now]
        # REST 缓存可能还停留在收盘前几秒。最后一根在收盘后重新拉取前
        # 不视为最终数据，避免用尚未走完的 K 线提前生成信号。
        if closed:
            last_close = int(closed[-1]["t"]) + sec
            if self._last_rest.get(interval, 0.0) < last_close:
                closed.pop()
        return closed[-limit:]

    def price_range_since(self, since_ts: float) -> tuple[float, float]:
        """返回上次保护检查以来的成交价高低点，用于捕捉两次轮询间的插针。"""
        cutoff = float(since_ts or 0.0)
        prices = [float(t["price"]) for t in self.trades if float(t.get("ts") or 0) >= cutoff]
        if not prices:
            return self.last_price, self.last_price
        return min(prices), max(prices)

    def book_imbalance(self) -> float:
        bid = sum(s for _, s in self.book.get("bids", [])[:20])
        ask = sum(s for _, s in self.book.get("asks", [])[:20])
        total = bid + ask
        return (bid - ask) / total if total else 0.0

    def best_bid_ask(self) -> tuple[float, float]:
        bids = self.book.get("bids") or []
        asks = self.book.get("asks") or []
        bid = bids[0][0] if bids else 0.0
        ask = asks[0][0] if asks else 0.0
        return bid, ask

    def market_meta(self) -> dict[str, Any]:
        t = self.ticker
        bid, ask = self.best_bid_ask()
        stats = self.stats or {}
        funding = t.get("funding_rate") or (self.funding[0]["r"] if self.funding else None)
        out = {
            "mark_price": _f(t.get("mark_price")),
            "index_price": _f(t.get("index_price")),
            "funding_rate": _f(funding),
            "high_24h": _f(self.ticker_rest.get("high_24h") or t.get("high_24h")),
            "low_24h": _f(self.ticker_rest.get("low_24h") or t.get("low_24h")),
            "change_pct": _f(t.get("change_percentage")),
            "volume_24h_quote": _f(self.ticker_rest.get("volume_24h_quote") or t.get("volume_24h_quote")),
            "open_interest_usd": _f(stats.get("open_interest_usd")),
            "lsr_taker": _f(stats.get("lsr_taker")),
            "lsr_account": _f(stats.get("lsr_account")),
            "top_lsr_account": _f(stats.get("top_lsr_account")),
            "bid": bid,
            "ask": ask,
            "spread": round(ask - bid, 3) if bid and ask else 0.0,
            "imbalance": round(self.book_imbalance() * 100.0, 1),
            "funding_history": [
                {"t": int(x["t"]), "r": float(x["r"])} for x in (self.funding or [])[:24]
            ][::-1],
            "oi_history": [
                {"t": int(x.get("time", 0)), "oi": float(x.get("open_interest_usd") or 0)}
                for x in (stats.get("history") or [])
            ],
        }
        return out

    def status(self) -> dict[str, Any]:
        age = time.time() - self.last_msg_ts if self.last_msg_ts else None
        return {
            "ws": self.ws_connected,
            "age_sec": round(age, 1) if age is not None else None,
            "stale": (age is None or age > 8),
            "last_error": self.last_error,
            "price": self.last_price,
            "volume_ratio": self._volume_ratio(),
        }

    def _volume_ratio(self) -> float:
        rows = self.candles.get(self.active_interval) or []
        if len(rows) < 22:
            return 0.0
        vols = [c["v"] for c in rows]
        avg = sma(vols, 20)
        if avg[-1] and avg[-1] > 0:
            return round(vols[-1] / avg[-1], 2)
        return 0.0


def _f(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0