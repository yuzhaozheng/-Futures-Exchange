"""Server酱推送：轮询告警表，把 signal 及以上级别转发到微信。

- 启动时游标推到最新，不补发历史；
- 免费额度每天 5 条，只推重要级别；
- 失败记录 errno，可在设置页看到原因。
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

import httpx

log = logging.getLogger("notify")

LEVELS = {"info": 1, "signal": 2, "warn": 3, "risk": 4}
TITLES = {"risk": "ETH 风险", "warn": "ETH 到价", "signal": "ETH 信号", "info": "ETH 提示"}
API = "https://sctapi.ftqq.com/{key}.send"


class Notifier:
    def __init__(self, config: Any, paper: Any, market: Any) -> None:
        self.config = config
        self.paper = paper
        self.market = market
        self._task: Optional[asyncio.Task] = None
        self._worker: Optional[asyncio.Task] = None
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._client: Optional[httpx.AsyncClient] = None
        self._cursor = 0
        self.sent = 0
        self.last_ok = 0.0
        self.last_error = ""
        self.last_latency_ms = 0

    async def start(self) -> None:
        self._cursor = self._max_id()
        self._task = asyncio.create_task(self._poll_loop(), name="notify-poll")
        self._worker = asyncio.create_task(self._send_loop(), name="notify-send")

    async def stop(self) -> None:
        for t in (self._task, self._worker):
            if t:
                t.cancel()
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _max_id(self) -> int:
        rows = self.paper.alerts(1)
        return int(rows[0]["id"]) if rows else 0

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=5.0))
        return self._client

    async def _poll_loop(self) -> None:
        while True:
            try:
                cfg = self.config.data()["notify"]
                rows = self.paper.alerts(20, since_id=self._cursor)
                if rows:
                    fresh = sorted(rows, key=lambda x: int(x["id"]))
                    self._cursor = max(self._cursor, int(fresh[-1]["id"]))
                    if cfg["enabled"] and cfg["sendkey"]:
                        floor = LEVELS.get(cfg["min_level"], 2)
                        for a in fresh:
                            if LEVELS.get(a["level"], 1) >= floor:
                                try:
                                    self._queue.put_nowait(a)
                                except asyncio.QueueFull:
                                    log.warning("推送队列已满，丢弃告警 %s", a["id"])
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("推送轮询失败")
            await asyncio.sleep(1.5)

    async def _send_loop(self) -> None:
        while True:
            try:
                alert = await self._queue.get()
                await self._send_alert(alert)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("推送发送失败")

    def _text(self, alert: dict[str, Any]) -> tuple[str, str]:
        level = alert.get("level", "info")
        title = TITLES.get(level, "ETH 提示")
        price = float(self.market.last_price or 0)
        ts = time.strftime("%m-%d %H:%M:%S", time.localtime(int(alert.get("ts") or time.time())))
        body = f"{alert.get('message', '')}\n\nETH {price:,.2f} · {ts}"
        return title[:30], body

    async def _send_alert(self, alert: dict[str, Any]) -> None:
        cfg = self.config.data()["notify"]
        if not cfg["enabled"] or not cfg["sendkey"]:
            return
        title, body = self._text(alert)
        try:
            ms = await self._post(title, body)
            self.sent += 1
            self.last_ok = time.time()
            self.last_latency_ms = ms
            self.last_error = ""
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)[:200]
            log.warning("Server酱推送失败: %s", exc)

    async def _post(self, title: str, body: str) -> int:
        cfg = self.config.data()["notify"]
        client = await self._http()
        t0 = time.perf_counter()
        resp = await client.post(API.format(key=cfg["sendkey"]), data={"title": title, "desp": body})
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict) or data.get("code") != 0:
            raise RuntimeError(str(data)[:180])
        errno = (data.get("data") or {}).get("errno")
        if errno not in (0, None):
            raise RuntimeError(str(data.get("data"))[:180])
        return int((time.perf_counter() - t0) * 1000)

    async def send_test(self) -> dict[str, Any]:
        cfg = self.config.data()["notify"]
        if not cfg["sendkey"]:
            return {"ok": False, "error": "还没有填写 SendKey"}
        try:
            ms = await self._post("Server酱测试", f"ETH 策略台已接通 Server酱。\n\nETH {float(self.market.last_price or 0):,.2f}")
            self.last_ok = time.time()
            self.last_error = ""
            return {"ok": True, "latency_ms": ms}
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)[:200]
            return {"ok": False, "error": str(exc)[:200]}

    def snapshot(self) -> dict[str, Any]:
        cfg = self.config.data()["notify"]
        return {
            "enabled": bool(cfg["enabled"]),
            "configured": bool(cfg["sendkey"]),
            "min_level": cfg["min_level"],
            "sent": self.sent,
            "last_ok": int(self.last_ok) if self.last_ok else 0,
            "last_latency_ms": self.last_latency_ms,
            "last_error": self.last_error,
            "cursor": self._cursor,
        }