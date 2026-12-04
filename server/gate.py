"""Gate.io API v4 客户端。

- 公共行情：无需鉴权（REST + WebSocket）
- 私有交易：需要 API Key/Secret，签名算法见官方文档（HMAC-SHA512）
- 默认只读；下单必须显式开启 live.enabled 并由接口二次校验
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
import urllib.parse
from typing import Any, Optional

import httpx

log = logging.getLogger("gate")

FUT = "https://api.gateio.ws/api/v4/futures"
SPOT = "https://api.gateio.ws/api/v4/spot"
WS_URL = "wss://fx-ws.gateio.ws/v4/ws/usdt"

INTERVALS = ["1m", "5m", "15m", "30m", "1h", "4h", "8h", "1d"]


class GateError(Exception):
    def __init__(self, message: str, status: int = 0, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body


class GateClient:
    def __init__(self, settle: str = "usdt", key: str = "", secret: str = ""):
        self.settle = settle.lower()
        self.key = key or ""
        self.secret = secret or ""
        self._client: Optional[httpx.AsyncClient] = None
        self._lock = asyncio.Lock()

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(12.0, connect=8.0),
                headers={"User-Agent": "eth-monitor/1.0", "Accept": "application/json"},
                limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ---------------- 签名与请求 ----------------
    def _sign(self, method: str, path: str, query: str, body_str: str, ts: str) -> str:
        hashed = hashlib.sha512(body_str.encode("utf-8")).hexdigest()
        payload = "\n".join([method.upper(), path, query, hashed, ts])
        return hmac.new(self.secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha512).hexdigest()

    async def _request(
        self,
        method: str,
        base: str,
        path: str,
        params: Optional[dict[str, Any]] = None,
        body: Optional[dict[str, Any]] = None,
        signed: bool = False,
    ) -> Any:
        params = {k: v for k, v in (params or {}).items() if v is not None}
        query = urllib.parse.urlencode(sorted(params.items())) if params else ""
        body_str = json.dumps(body, separators=(",", ":")) if body else ""
        url = base + path + ("?" + query if query else "")
        headers: dict[str, str] = {}
        if signed:
            if not self.key or not self.secret:
                raise GateError("未配置 Gate API Key/Secret")
            ts = str(int(time.time()))
            headers.update({
                "KEY": self.key,
                "Timestamp": ts,
                "SIGN": self._sign(method, path, query, body_str, ts),
                "Content-Type": "application/json",
            })
        client = await self._http()
        last_err: Optional[Exception] = None
        for attempt in range(3):
            try:
                resp = await client.request(method, url, headers=headers, content=body_str or None)
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                    await asyncio.sleep(0.4 * (attempt + 1))
                    continue
                if resp.status_code >= 400:
                    raise GateError(
                        f"Gate API {resp.status_code} {path}: {resp.text[:200]}",
                        resp.status_code, resp.text,
                    )
                if not resp.content:
                    return None
                return resp.json()
            except (httpx.HTTPError, asyncio.TimeoutError) as exc:
                last_err = exc
                if attempt < 2:
                    await asyncio.sleep(0.5 * (attempt + 1))
                    # 网络切换/连接池损坏时，旧连接会一直失败：丢弃后重建
                    if isinstance(exc, (httpx.ConnectError, httpx.ReadError, httpx.ReadTimeout,
                                        httpx.RemoteProtocolError, httpx.ConnectTimeout)):
                        try:
                            await self.close()
                        except Exception:  # noqa: BLE001
                            self._client = None
                        client = await self._http()
                    continue
        detail = f"{type(last_err).__name__}: {last_err}".strip()
        raise GateError(f"请求 Gate 失败（{detail or '网络不可达'}）")

    # ---------------- 公共行情 ----------------
    async def contract(self, symbol: str) -> dict[str, Any]:
        return await self._request("GET", FUT, f"/{self.settle}/contracts/{symbol}")

    async def contracts(self) -> list[dict[str, Any]]:
        data = await self._request("GET", FUT, f"/{self.settle}/contracts")
        return data if isinstance(data, list) else []

    async def candles(self, symbol: str, interval: str = "5m", limit: int = 500,
                  *, until: Optional[int] = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"contract": symbol, "interval": interval,
                                  "limit": min(2000, max(10, int(limit)))}
        # to=T 返回 T 之前的 K 线，用于向后翻页拉长历史
        if until is not None:
            params["to"] = int(until)
        raw = await self._request("GET", FUT, f"/{self.settle}/candlesticks", params) or []
        out = []
        for k in raw:
            try:
                out.append({
                    "t": int(k["t"]),
                    "o": float(k["o"]),
                    "h": float(k["h"]),
                    "l": float(k["l"]),
                    "c": float(k["c"]),
                    "v": float(k.get("v") or 0.0),
                    "sum": float(k.get("sum") or 0.0),
                })
            except (KeyError, TypeError, ValueError):
                continue
        out.sort(key=lambda x: x["t"])
        return out

    async def ticker(self, symbol: str) -> dict[str, Any]:
        data = await self._request("GET", FUT, f"/{self.settle}/tickers", {"contract": symbol})
        if isinstance(data, list) and data:
            return data[0]
        return {}

    async def all_tickers(self) -> list[dict[str, Any]]:
        data = await self._request("GET", FUT, f"/{self.settle}/tickers")
        return data if isinstance(data, list) else []

    async def order_book(self, symbol: str, limit: int = 20) -> dict[str, Any]:
        return await self._request(
            "GET", FUT, f"/{self.settle}/order_book",
            {"contract": symbol, "limit": limit, "with_id": "true"},
        )

    async def funding_rate(self, symbol: str, limit: int = 24) -> list[dict[str, Any]]:
        return await self._request(
            "GET", FUT, f"/{self.settle}/funding_rate", {"contract": symbol, "limit": limit},
        ) or []

    async def contract_stats(self, symbol: str, interval: str = "5m", limit: int = 48) -> list[dict[str, Any]]:
        return await self._request(
            "GET", FUT, f"/{self.settle}/contract_stats",
            {"contract": symbol, "interval": interval, "limit": limit},
        ) or []

    async def spot_ticker(self, pair: str) -> dict[str, Any]:
        data = await self._request("GET", SPOT, "/tickers", {"currency_pair": pair})
        if isinstance(data, list) and data:
            return data[0]
        return {}

    # ---------------- 私有账户 ----------------
    async def account(self) -> dict[str, Any]:
        return await self._request("GET", FUT, f"/{self.settle}/accounts", signed=True) or {}

    async def positions(self, symbol: str) -> list[dict[str, Any]]:
        data = await self._request("GET", FUT, f"/{self.settle}/positions/{symbol}", signed=True)
        return data if isinstance(data, list) else ([data] if data else [])

    async def set_leverage(self, symbol: str, leverage: int) -> Any:
        return await self._request(
            "POST", FUT, f"/{self.settle}/positions/{symbol}/leverage", {"leverage": str(leverage)},
            signed=True,
        )

    async def market_order(
        self, symbol: str, contracts: int, reduce_only: bool = False, text: str = "t-ethmon",
    ) -> dict[str, Any]:
        body = {
            "contract": symbol,
            "size": int(contracts),
            "price": "0",
            "tif": "ioc",
            "reduce_only": bool(reduce_only),
            "text": text,
        }
        return await self._request("POST", FUT, f"/{self.settle}/orders", body=body, signed=True) or {}

    async def cancel_order(self, order_id: str) -> Any:
        return await self._request("DELETE", FUT, f"/{self.settle}/orders/{order_id}", signed=True)

    async def order(self, order_id: str) -> dict[str, Any]:
        return await self._request("GET", FUT, f"/{self.settle}/orders/{order_id}", signed=True) or {}

    async def price_trigger(
        self,
        symbol: str,
        contracts: int,
        trigger_price: float,
        rule: int,
        reduce_only: bool = True,
    ) -> dict[str, Any]:
        """条件单（用于止盈/止损）。rule: 1=价格>=触发, 2=价格<=触发。"""
        body = {
            "initial": {
                "contract": symbol, "size": 0, "price": "0", "tif": "gtc",
                "text": "t-ethmon-trigger",
            },
            "trigger": {
                "strategy": 0, "price_type": 0,
                "price": f"{trigger_price:.6f}", "rule": int(rule), "expiration": 604800,
            },
            "order": {
                "contract": symbol, "size": int(contracts), "price": "0", "tif": "ioc",
                "reduce_only": bool(reduce_only), "text": "t-ethmon-close",
            },
        }
        return await self._request("POST", FUT, f"/{self.settle}/price_orders", body=body, signed=True) or {}

    async def price_triggers(self, symbol: str) -> list[dict[str, Any]]:
        data = await self._request(
            "GET", FUT, f"/{self.settle}/price_orders", {"contract": symbol, "status": "open"}, signed=True,
        )
        return data if isinstance(data, list) else []

    async def cancel_price_trigger(self, trigger_id: int) -> Any:
        return await self._request(
            "DELETE", FUT, f"/{self.settle}/price_orders/{trigger_id}", signed=True,
        )