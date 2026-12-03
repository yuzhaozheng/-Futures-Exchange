"""实盘交易适配器（Gate USDT 永续）。

安全设计：
- 默认关闭，必须同时满足「live.enabled = true」+ 已配置 Key/Secret + 用户点击下单
- 自动策略引擎永远不调用实盘接口，只做模拟盘；实盘必须人工确认
- 单笔张数受 live.max_contracts 限制，杠杆受 risk.max_leverage 限制
- 默认强制带止损（allow_no_stop 可关闭，但不建议）
- 下单前可先调用 preview() 做预检，不发送任何请求
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from .gate import GateClient, GateError

log = logging.getLogger("live")


class LiveError(Exception):
    pass


class LiveBroker:
    def __init__(self, cfg: dict[str, Any], client: GateClient):
        self.cfg = cfg
        self.client = client
        self.multiplier = 0.01
        self.info: dict[str, Any] = {}
        self.last_state: dict[str, Any] = {}
        self.last_error = ""
        self.contract_loaded = False

    def update_cfg(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg

    async def refresh_contract(self) -> None:
        try:
            c = await self.client.contract(self.cfg["symbol"])
            self.multiplier = float(c.get("quanto_multiplier") or 0.01) or 0.01
            self.contract_loaded = True
            self.info = {
                "multiplier": self.multiplier,
                "order_size_min": c.get("order_size_min"),
                "order_price_round": c.get("order_price_round"),
                "leverage_max": c.get("leverage_max"),
                "funding_interval": c.get("funding_interval"),
                "mark_price": c.get("mark_price"),
            }
        except Exception as exc:  # noqa: BLE001
            log.warning("contract 信息获取失败: %s", exc)
            self.last_error = str(exc)

    def status(self) -> dict[str, Any]:
        live = self.cfg["live"]
        return {
            "enabled": bool(live["enabled"]),
            "has_key": bool(live.get("api_key")),
            "leverage": live.get("leverage"),
            "max_contracts": live.get("max_contracts"),
            "allow_no_stop": bool(live.get("allow_no_stop")),
            "multiplier": self.multiplier,
            "contract": self.info,
            "last_error": self.last_error,
            "state": self.last_state,
            "note": "实盘接口需自行开通合约交易权限；首次使用请先用 1 张测试。",
        }

    def _guard(self, require_stop: bool, stop: Optional[float]) -> None:
        live = self.cfg["live"]
        if not live["enabled"]:
            raise LiveError("实盘未启用：请在设置中开启「实盘交易」")
        if not live.get("api_key") or not live.get("api_secret"):
            raise LiveError("未配置 Gate API Key / Secret")
        if require_stop and not stop and not live.get("allow_no_stop"):
            raise LiveError("必须提供止损价（或开启 allow_no_stop）")

    def _contracts(self, eth_qty: float) -> int:
        contracts = int(round(abs(eth_qty) / self.multiplier))
        return max(0, contracts)

    async def preview(self, side: str, eth_qty: float, stop: float = 0.0, tp: float = 0.0) -> dict[str, Any]:
        live = self.cfg["live"]
        contracts = self._contracts(eth_qty)
        warnings = []
        if contracts < 1:
            warnings.append(f"数量 {eth_qty} ETH 不足 1 张（1 张 = {self.multiplier} ETH）")
        if contracts > int(live["max_contracts"]):
            warnings.append(f"超过单笔上限 {live['max_contracts']} 张，将被拒绝")
        if not self.cfg["live"].get("enabled"):
            warnings.append("实盘未启用，预检通过后仍需开启")
        return {
            "side": side.upper(),
            "eth_qty": eth_qty,
            "contracts": contracts,
            "multiplier": self.multiplier,
            "notional": round(contracts * self.multiplier * (self.cfg.get("__price") or 0), 2)
            if self.cfg.get("__price") else None,
            "stop": stop,
            "take_profit": tp,
            "leverage": int(live["leverage"]),
            "warnings": warnings,
            "ok": not any("拒绝" in w or "不足" in w for w in warnings),
        }

    async def open(self, side: str, eth_qty: float, stop: float = 0.0, tp: float = 0.0) -> dict[str, Any]:
        side = side.upper()
        self._guard(True, stop)
        if side not in ("LONG", "SHORT"):
            raise LiveError("方向必须是 LONG 或 SHORT")
        contracts = self._contracts(eth_qty)
        if contracts < 1:
            raise LiveError(f"数量不足 1 张（1 张 = {self.multiplier} ETH）")
        if contracts > int(self.cfg["live"]["max_contracts"]):
            raise LiveError(f"超过单笔最大张数 {self.cfg['live']['max_contracts']}")
        lev = int(self.cfg["live"]["leverage"])
        if lev > float(self.cfg["risk"]["max_leverage"]):
            raise LiveError(f"杠杆 {lev}x 超过风控上限 {self.cfg['risk']['max_leverage']}x")
        symbol = self.cfg["symbol"]
        signed = contracts if side == "LONG" else -contracts
        await self.client.set_leverage(symbol, lev)
        order = await self.client.market_order(symbol, signed, reduce_only=False, text="t-ethmon-open")
        result: dict[str, Any] = {"order": order, "contracts": signed, "leverage": lev, "triggers": []}
        try:
            close_size = -signed
            if stop:
                rule = 2 if side == "LONG" else 1
                result["triggers"].append(await self.client.price_trigger(symbol, close_size, float(stop), rule))
            if tp:
                rule = 1 if side == "LONG" else 2
                result["triggers"].append(await self.client.price_trigger(symbol, close_size, float(tp), rule))
        except Exception as exc:  # noqa: BLE001
            result["trigger_error"] = str(exc)
            log.warning("止盈止损挂单失败: %s", exc)
        self.last_error = ""
        log.warning("LIVE OPEN %s %s 张 @%s", side, signed, order.get("fill_price"))
        return result

    async def close(self) -> dict[str, Any]:
        self._guard(False, None)
        symbol = self.cfg["symbol"]
        positions = await self.client.positions(symbol)
        out = []
        for p in positions:
            size = float(p.get("size") or 0)
            if abs(size) < 1e-9:
                continue
            out.append(await self.client.market_order(symbol, int(-size), reduce_only=True, text="t-ethmon-close"))
        log.warning("LIVE CLOSE %s", out)
        return {"closed": out}

    async def account(self) -> dict[str, Any]:
        if not self.cfg["live"].get("enabled") or not self.cfg["live"].get("api_key"):
            return {"ok": False, "reason": "未启用"}
        try:
            acct = await self.client.account()
            pos = await self.client.positions(self.cfg["symbol"])
            triggers = await self.client.price_triggers(self.cfg["symbol"])
            state = {
                "ok": True,
                "total": acct.get("total"),
                "available": acct.get("available"),
                "unrealised_pnl": acct.get("unrealised_pnl"),
                "positions": [
                    {
                        "size": p.get("size"), "entry_price": p.get("entry_price"),
                        "mark_price": p.get("mark_price"), "leverage": p.get("leverage"),
                        "unrealised_pnl": p.get("unrealised_pnl"), "mode": p.get("mode"),
                    }
                    for p in pos if abs(float(p.get("size") or 0)) > 0
                ],
                "triggers": [{"id": t.get("id"), "price": t.get("trigger", {}).get("price") if isinstance(t.get("trigger"), dict) else t.get("price")} for t in triggers],
            }
            self.last_state = state
            self.last_error = ""
            return state
        except GateError as exc:
            self.last_error = str(exc)
            self.last_state = {"ok": False, "reason": str(exc)}
            return self.last_state
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)
            self.last_state = {"ok": False, "reason": str(exc)}
            return self.last_state