"""引擎：K 线收盘触发信号 → 记录/告警 → 模拟盘自动执行。

原则：
- 只用「已收盘」的 K 线做决策，避免信号闪烁与未来函数
- 实盘永不自动下单，自动交易仅作用于模拟盘
- 每日亏损超限自动暂停自动交易并告警
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Optional

from . import mtf as mtf_mod
from . import rules as R
from . import strategies as st
from .config import Config
from .live import LiveBroker
from .market import INTERVAL_SEC, MarketFeed
from .paper import PaperBroker, PaperError

log = logging.getLogger("engine")
SIGNAL_STATE_KEY = "engine_signal_v2"
SIGNAL_STATE_VERSION = 1
MTF_STATE_KEY = "engine_mtf_v1"


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class Engine:
    def __init__(self, config: Config, market: MarketFeed, paper: PaperBroker, live: LiveBroker,
                 notifier: Any = None):
        self.config = config
        self.market = market
        self.paper = paper
        self.live = live
        self.notifier = notifier
        self.last_bar_t = 0
        self.last_signal: Optional[dict[str, Any]] = None
        self.last_eval_ts = 0.0
        self._last_mtf_bars = {"4h": 0, "1h": 0, "15m": 0}
        self.mtf_state = mtf_mod.new_state(self.market.symbol, config.data())
        self.mtf_snapshot: dict[str, Any] = {
            "state": self.mtf_state,
            "bias": None,
            "provisional": None,
            "confirm": None,
            "risk": None,
            "last_event": None,
            "updated_at": 0,
        }
        self._mtf_primed = False
        self._mtf_health_started_at = time.time()
        self.last_entry_ts = 0.0
        self.last_entry_bar_ts = 0
        self._last_recommendation_notify_bar = 0
        self.auto_paused_reason = ""
        self.auto_note = "自动交易关闭"
        self._task: Optional[asyncio.Task] = None
        self._armed = {"price_hi": True, "price_lo": True, "rsi_hi": True, "rsi_lo": True}
        self._live_task: Optional[asyncio.Task] = None
        self._last_protection_ts = 0.0
        self._stopping = False

    def reset_signal_state(self) -> None:
        """清空信号比较基线，避免跨周期或跨币种误判为方向变动。"""
        self.last_bar_t = 0
        self.last_signal = None
        self.last_eval_ts = 0.0
        self._last_recommendation_notify_bar = 0
        cfg = self.config.data()
        self._last_mtf_bars = {"4h": 0, "1h": 0, "15m": 0}
        self.mtf_state = mtf_mod.new_state(self.market.symbol, cfg)
        self.mtf_snapshot = {
            "state": self.mtf_state, "bias": None, "provisional": None,
            "confirm": None, "risk": None, "last_event": None, "updated_at": 0,
        }
        self._mtf_primed = False
        self._mtf_health_started_at = time.time()
        try:
            self.paper.state_delete(SIGNAL_STATE_KEY)
            self.paper.state_delete(MTF_STATE_KEY)
        except Exception:  # noqa: BLE001
            log.debug("清理持久化信号状态失败", exc_info=True)

    @staticmethod
    def _signal_state_payload(sig: dict[str, Any], cfg: dict[str, Any], interval: str,
                              symbol: str) -> dict[str, Any]:
        keep = (
            "time", "bar_time", "bar_close_time", "evaluated_at", "side", "raw_side",
            "score", "threshold", "exit_threshold", "price", "interval", "ready",
        )
        return {
            "version": SIGNAL_STATE_VERSION,
            "symbol": symbol,
            "interval": interval,
            "threshold": float(cfg["engine"]["threshold"]),
            "exit_threshold": float(cfg["engine"].get("exit_threshold", 0.0)),
            "min_score_flip": float(cfg["engine"].get("min_score_flip", 0.0)),
            "signal": {k: sig.get(k) for k in keep},
        }

    def _persist_signal_state(self, sig: dict[str, Any], cfg: dict[str, Any], interval: str) -> None:
        if not sig.get("ready"):
            return
        payload = self._signal_state_payload(sig, cfg, interval, self.market.symbol)
        try:
            self.paper.state_set(SIGNAL_STATE_KEY, json.dumps(payload, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            log.warning("持久化信号状态失败", exc_info=True)

    def _persist_mtf_state(self) -> None:
        try:
            self.paper.state_set(
                MTF_STATE_KEY,
                json.dumps(self.mtf_state, ensure_ascii=False),
            )
        except Exception:  # noqa: BLE001
            log.warning("持久化多周期状态失败", exc_info=True)

    def _restore_mtf_state(self) -> None:
        cfg = self.config.data()
        self.mtf_state = mtf_mod.new_state(self.market.symbol, cfg)
        try:
            raw = self.paper.state_get(MTF_STATE_KEY, "")
        except Exception:  # noqa: BLE001
            log.debug("读取多周期状态失败", exc_info=True)
            raw = ""
        restored_ok = False
        if raw:
            try:
                payload = json.loads(raw)
                self.mtf_state = mtf_mod.restore_state(payload, self.market.symbol, cfg)
                restored_ok = (
                    int(self.mtf_state.get("version") or 0) == mtf_mod.STATE_VERSION
                    and str(self.mtf_state.get("symbol") or "") == str(self.market.symbol)
                    and self.mtf_state.get("signature") == mtf_mod.settings_signature(cfg)
                )
            except (TypeError, ValueError):
                log.warning("多周期状态损坏，已重置")
        self._mtf_primed = bool(restored_ok)
        self.mtf_snapshot = {
            "state": self.mtf_state, "bias": self.mtf_state.get("official_bias"),
            "provisional": self.mtf_state.get("provisional_bias"),
            "confirm": None, "risk": None, "last_event": None, "updated_at": 0,
        }
        self._last_mtf_bars = {str(iv): 0 for iv in (
            (cfg.get("engine", {}).get("mtf") or {}).get("bias_interval", "4h"),
            (cfg.get("engine", {}).get("mtf") or {}).get("confirm_interval", "1h"),
            (cfg.get("engine", {}).get("mtf") or {}).get("risk_interval", "15m"),
        )}
        self._mtf_health_started_at = time.time()

    def _restore_signal_state(self) -> None:
        try:
            raw = self.paper.state_get(SIGNAL_STATE_KEY, "")
        except Exception:  # noqa: BLE001
            log.debug("读取持久化信号状态失败", exc_info=True)
            raw = ""
        if not raw:
            self._restore_recent_signal()
            return
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            log.warning("持久化信号状态损坏，尝试从历史信号恢复")
            self._restore_recent_signal()
            return
        cfg = self.config.data()
        interval = cfg["engine"]["interval"]
        try:
            same_settings = (
                int(payload.get("version") or 0) == SIGNAL_STATE_VERSION
                and str(payload.get("symbol") or "") == str(self.market.symbol)
                and str(payload.get("interval") or "") == str(interval)
                and abs(float(payload.get("threshold") or 0) - float(cfg["engine"]["threshold"])) < 1e-9
                and abs(float(payload.get("exit_threshold") or 0)
                        - float(cfg["engine"].get("exit_threshold", 0.0))) < 1e-9
                and abs(float(payload.get("min_score_flip") or 0)
                        - float(cfg["engine"].get("min_score_flip", 0.0))) < 1e-9
            )
        except (TypeError, ValueError):
            log.warning("持久化信号状态字段无效，尝试从历史信号恢复")
            self._restore_recent_signal()
            return
        sig = payload.get("signal") or {}
        if not same_settings or not isinstance(sig, dict) or not sig.get("side"):
            self._restore_recent_signal()
            return
        self.last_signal = sig
        self.last_bar_t = int(sig.get("bar_time") or 0)
        self.last_eval_ts = float(sig.get("evaluated_at") or 0.0)
        log.info("已恢复信号基线: %s %s %s", self.market.symbol, interval, sig.get("side"))

    def _restore_recent_signal(self) -> None:
        """兼容升级前没有 engine_signal_v2 的情况，从已记录信号恢复方向。"""
        cfg = self.config.data()
        interval = str(cfg["engine"]["interval"])
        interval_sec = int(INTERVAL_SEC.get(interval, 300))
        try:
            rows = self.paper.recent_signals(200)
        except Exception:  # noqa: BLE001
            log.debug("读取历史信号失败", exc_info=True)
            return
        for row in rows:
            if str(row.get("symbol") or "") != str(self.market.symbol):
                continue
            detail = row.get("detail") or {}
            recorded_interval = str(detail.get("interval") or "")
            if recorded_interval and recorded_interval != interval:
                continue
            ts = int(row.get("ts") or 0)
            if not recorded_interval and (ts <= 0 or ts % interval_sec != 0):
                continue
            side = str(row.get("side") or "FLAT")
            if side not in ("LONG", "SHORT", "FLAT"):
                continue
            self.last_signal = {
                "time": ts,
                "bar_time": ts,
                "bar_close_time": ts + interval_sec,
                "evaluated_at": float(ts + interval_sec),
                "side": side,
                "raw_side": side,
                "score": row.get("score"),
                "threshold": row.get("threshold"),
                "exit_threshold": float(cfg["engine"].get("exit_threshold", 0.0)),
                "price": row.get("price"),
                "interval": interval,
                "ready": True,
            }
            self.last_bar_t = ts
            self.last_eval_ts = float(ts + interval_sec)
            log.info("已从历史信号恢复基线: %s %s %s", self.market.symbol, interval, side)
            return

    def reset_symbol_state(self) -> None:
        """切换币种后清空评估状态，避免拿旧币种的最后一根 K 线比较。"""
        self.reset_signal_state()
        self.last_entry_ts = 0.0
        self.last_entry_bar_ts = 0
        self.auto_paused_reason = ""
        self.auto_note = "自动交易关闭" if not self.config.data()["engine"]["auto_trade"] else "等待新币种信号"
        self._armed = {"price_hi": True, "price_lo": True, "rsi_hi": True, "rsi_lo": True}

    async def start(self) -> None:
        self._restore_signal_state()
        self._restore_mtf_state()
        self._task = asyncio.create_task(self._run(), name="engine-loop")
        self._live_task = asyncio.create_task(self._live_loop(), name="live-loop")

    async def stop(self) -> None:
        self._stopping = True
        for t in (self._task, self._live_task):
            if t:
                t.cancel()

    # ---------------- 主循环 ----------------
    async def _run(self) -> None:
        await asyncio.sleep(0.5)
        while not self._stopping:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("engine tick 失败")
            await asyncio.sleep(1.0)

    async def _live_loop(self) -> None:
        while not self._stopping:
            try:
                cfg = self.config.data()
                if cfg["live"]["enabled"] and cfg["live"].get("api_key"):
                    await self.live.account()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.debug("live poll 失败", exc_info=True)
            await asyncio.sleep(15.0)

    async def _tick(self) -> None:
        cfg = self.config.data()
        interval = cfg["engine"]["interval"]
        if self.market.active_interval != interval:
            self.market.active_interval = interval
        price = self.market.last_price

        if price > 0:
            now = time.time()
            low, high = self.market.price_range_since(self._last_protection_ts)
            self._last_protection_ts = now
            closed = self.paper.check_protection(price, high=high, low=low)
            if closed:
                pnl = sum(c["pnl"] for c in closed)
                self.paper.add_alert(
                    "warn" if pnl < 0 else "info", "trade",
                    f"{'止损' if pnl < 0 else '止盈'}平仓 #{closed[0]['id']} @ {price:,.2f}，盈亏 {pnl:+,.2f} USDT",
                )
            self.paper.record_equity(price)
            self._check_price_alerts(price, cfg)

        rows = self.market.closed_candles(interval, 800)
        if rows and cfg["engine"]["enabled"]:
            last_t = rows[-1]["t"]
            if last_t != self.last_bar_t:
                self.last_bar_t = last_t
                await self._evaluate(rows, cfg, interval)

        mtf_cfg = cfg["engine"].get("mtf") or {}
        if cfg["engine"]["enabled"] and mtf_cfg.get("enabled", True):
            await self._check_mtf_health(cfg)
            await self._evaluate_mtf(cfg, price)

    # ---------------- 评估 ----------------
    @staticmethod
    def _signal_weakened(prev: Optional[dict[str, Any]], sig: dict[str, Any]) -> bool:
        """同向持仓中，评分从入场阈值外跌回阈值内时触发一次操作提醒。"""
        if not prev:
            return False
        prev_side = str(prev.get("side") or "FLAT")
        if prev_side not in ("LONG", "SHORT") or str(sig.get("side") or "FLAT") != prev_side:
            return False
        try:
            prev_score = abs(float(prev.get("score")))
            score = abs(float(sig.get("score")))
            threshold = float(sig.get("threshold") or 0)
        except (TypeError, ValueError):
            return False
        return threshold > 0 and prev_score >= threshold > score

    async def _evaluate(self, rows: list[dict[str, Any]], cfg: dict[str, Any], interval: str,
                       *, notify_change: bool = True) -> None:
        def work():
            ctx = st.build_context(rows, cfg)
            return st.evaluate(ctx, cfg), ctx

        sig, ctx = await asyncio.to_thread(work)
        evaluated_at = time.time()
        bar_time = int(rows[-1]["t"])
        bar_close_time = bar_time + INTERVAL_SEC.get(interval, 300)
        sig["bar_time"] = bar_time
        sig["bar_close_time"] = bar_close_time
        sig["evaluated_at"] = evaluated_at
        sig["evaluation_delay"] = round(max(0.0, evaluated_at - bar_close_time), 3)
        sig["interval"] = interval
        sig["closed"] = True
        prev = self.last_signal
        prev_side = str((prev or {}).get("side") or "FLAT")
        sig["raw_side"] = sig.get("side")
        if sig.get("ready", False):
            sig["side"] = st.resolve_side(float(sig["score"]), prev_side, cfg)
        else:
            sig["side"] = "FLAT"
        if sig["side"] in ("LONG", "SHORT") and sig.get("atr"):
            sig["stop_loss"], sig["take_profit"] = R.build_protection(
                sig["side"], float(sig["price"]), float(sig["atr"]),
                float(cfg["risk"]["stop_atr_mult"]), float(cfg["risk"]["tp_rr"]),
            )
        else:
            sig["stop_loss"] = None
            sig["take_profit"] = None
        self.last_signal = sig
        self.last_eval_ts = evaluated_at

        if not sig.get("ready", False):
            self.auto_note = "指标预热中"
            return

        self._persist_signal_state(sig, cfg, interval)
        changed = prev is None or prev.get("side") != sig["side"]
        acted = False
        if changed:
            self.paper.record_signal(sig, acted=False, symbol=self.market.symbol)
            if notify_change and cfg["alerts"].get("signal_alert") and prev is not None:
                arrow = {"LONG": "转多", "SHORT": "转空", "FLAT": "转中性"}[sig["side"]]
                level = "info" if sig["side"] == "FLAT" else "signal"
                self.paper.add_alert(
                    level, "signal",
                    f"综合信号{arrow} · 评分 {sig['score']:+.1f}（阈值 ±{sig['threshold']:.0f}）· "
                    f"价格 {sig['price']:,.2f} · {sig['regime']['trend']}",
                )
                self._last_recommendation_notify_bar = int(sig.get("bar_close_time") or 0)
            if notify_change and prev is not None and self.notifier is not None:
                try:
                    await self.notifier.notify_recommendation_change(sig, prev)
                except Exception:  # noqa: BLE001
                    log.exception("推荐变动邮件通知失败")
        elif (
            notify_change
            and self.notifier is not None
            and bool(cfg["notify"]["email"].get("legacy_weakening", False))
            and self._signal_weakened(prev, sig)
        ):
            try:
                await self.notifier.notify_signal_weakened(sig, prev)
            except Exception:  # noqa: BLE001
                log.exception("动能减弱邮件提醒失败")
        self._check_rsi_alerts(cfg)
        if cfg["engine"]["auto_trade"]:
            await self._auto_trade(sig, cfg)
        else:
            self.auto_note = "自动交易关闭"

    def _emit_mtf_event(self, event: Optional[dict[str, Any]], cfg: dict[str, Any]) -> None:
        if not event:
            return
        mapping = {
            "WATCH": "watch",
            "ACTIONABLE": "actionable",
            "INVALIDATED": "invalidated",
            "RISK": "risk",
            "DATA_STALE": "data_stale",
            "DATA_RECOVERED": "data_stale",
        }
        events_cfg = (cfg.get("notify") or {}).get("events") or {}
        key = mapping.get(str(event.get("event_type") or ""))
        if not key or not bool(events_cfg.get(key, key in ("actionable", "invalidated", "risk", "data_stale"))):
            return
        self.paper.add_alert(
            str(event.get("level") or "info"),
            str(event.get("kind") or "mtf"),
            str(event.get("message") or ""),
            dedupe_key=str(event.get("dedupe_key") or "") or None,
        )

    async def _check_mtf_health(self, cfg: dict[str, Any]) -> None:
        now = time.time()
        if now - self._mtf_health_started_at < 30.0:
            return
        status = self.market.status()
        stale = bool(status.get("stale"))
        before = self.mtf_state
        new_state, event = mtf_mod.health_transition(
            before, stale=stale, now_ts=now, symbol=self.market.symbol,
            cfg=cfg, status=status,
        )
        self.mtf_state = new_state
        changed_keys = (
            "data_stale", "health_state", "stale_pending_since",
            "stable_since", "last_stale_at", "last_recovery_at",
        )
        changed = any(new_state.get(k) != before.get(k) for k in changed_keys)
        if changed or event:
            self._persist_mtf_state()
        if event and self._mtf_primed:
            self._emit_mtf_event(event, cfg)

    async def _evaluate_mtf(self, cfg: dict[str, Any], price: float, *,
                            force: bool = False, emit_events: bool = True) -> None:
        """按 4h/1h/15m 已收盘 K 线更新机会状态机；不改变现有交易方向。"""
        m = cfg.get("engine", {}).get("mtf") or {}
        if not m.get("enabled", True):
            return

        bias_iv = str(m.get("bias_interval") or "4h")
        confirm_iv = str(m.get("confirm_interval") or "1h")
        risk_iv = str(m.get("risk_interval") or "15m")
        wanted_bars = {bias_iv, confirm_iv, risk_iv}
        if set(self._last_mtf_bars) != wanted_bars:
            self._last_mtf_bars = {iv: 0 for iv in wanted_bars}
        if self.mtf_state.get("signature") != mtf_mod.settings_signature(cfg):
            self.mtf_state = mtf_mod.new_state(self.market.symbol, cfg)
            self._last_mtf_bars = {iv: 0 for iv in wanted_bars}
            self._mtf_primed = False

        rows_bias = self.market.closed_candles(bias_iv, 1000)
        rows_confirm = self.market.closed_candles(confirm_iv, 1000)
        rows_risk = self.market.closed_candles(risk_iv, 800)
        if len(rows_bias) < 60 or len(rows_confirm) < 60 or len(rows_risk) < 30:
            return

        last_bias = int(rows_bias[-1]["t"])
        last_confirm = int(rows_confirm[-1]["t"])
        last_risk = int(rows_risk[-1]["t"])
        new_bias = last_bias != int(self._last_mtf_bars.get(bias_iv, 0))
        new_confirm = last_confirm != int(self._last_mtf_bars.get(confirm_iv, 0))
        new_risk = last_risk != int(self._last_mtf_bars.get(risk_iv, 0))
        if not force and not (new_bias or new_confirm or new_risk):
            return

        now = time.time()
        status = self.market.status()
        data_stale = bool(status.get("stale"))
        positions = self.paper.positions(True)
        stop = float(positions[0].get("stop") or 0.0) if positions else None
        prev_state = self.mtf_state

        def work():
            official = mtf_mod.bias_snapshot(rows_bias, cfg, interval=bias_iv) if (force or new_bias) else None
            provisional = None
            if force or (new_confirm and not new_bias):
                provisional = mtf_mod.build_provisional_4h(rows_bias, rows_confirm, cfg, now)
            base = official
            if not base or base.get("side") == "FLAT":
                base = prev_state.get("official_bias") or {}
            if not base or base.get("side") == "FLAT":
                base = provisional or prev_state.get("provisional_bias") or {}
            side = str((base or {}).get("side") or "FLAT")
            confirm = mtf_mod.confirm_snapshot(
                rows_confirm, cfg, side,
                confirmation_bars=int(m.get("confirmation_bars") or 1),
                interval=confirm_iv,
            )
            risk = mtf_mod.risk_snapshot(
                rows_risk, cfg, side, price=price, stop=stop, interval=risk_iv,
            )
            bias_for_transition = official if (force or new_bias) else (provisional if new_confirm else None)
            return official, provisional, confirm, risk, bias_for_transition

        official, provisional, confirm, risk, bias_for_transition = await asyncio.to_thread(work)
        fallback_bias = official or prev_state.get("official_bias") or prev_state.get("provisional_bias") or {}
        price_for_transition = price or (fallback_bias or {}).get("price") or 0.0
        new_state, event = mtf_mod.transition(
            self.mtf_state,
            bias=bias_for_transition,
            confirm=confirm,
            risk=risk,
            cfg=cfg,
            now_ts=now,
            price=price_for_transition,
            data_stale=data_stale,
        )
        self.mtf_state = new_state
        self._last_mtf_bars[bias_iv] = last_bias
        self._last_mtf_bars[confirm_iv] = last_confirm
        self._last_mtf_bars[risk_iv] = last_risk
        self.mtf_snapshot = {
            "state": new_state,
            "bias": official or new_state.get("official_bias"),
            "provisional": provisional or new_state.get("provisional_bias"),
            "confirm": confirm,
            "risk": risk,
            "last_event": event,
            "updated_at": int(now),
            "intervals": {"bias": bias_iv, "confirm": confirm_iv, "risk": risk_iv},
        }
        self._persist_mtf_state()

        if not self._mtf_primed:
            self._mtf_primed = True
            log.info("多周期状态已初始化: %s %s zone=%s", self.market.symbol,
                     new_state.get("state"), new_state.get("zone_id"))
            return
        if event:
            log.info("多周期事件 %s: %s", event.get("event_type"), event.get("dedupe_key"))
            same_bar_as_recommendation = (
                int(event.get("bar_close_time") or 0) > 0
                and int(event.get("bar_close_time") or 0) == int(self._last_recommendation_notify_bar or 0)
            )
            if emit_events and not same_bar_as_recommendation:
                self._emit_mtf_event(event, cfg)
            elif same_bar_as_recommendation:
                log.info("同一 4h 收盘已发送推荐变动，跳过重复 MTF 邮件")

    async def force_evaluate(self, *, notify_change: bool = True) -> Optional[dict[str, Any]]:
        cfg = self.config.data()
        rows = self.market.closed_candles(cfg["engine"]["interval"], 800)
        if not rows:
            return None
        self.last_bar_t = rows[-1]["t"]
        await self._evaluate(rows, cfg, cfg["engine"]["interval"], notify_change=notify_change)
        await self._evaluate_mtf(
            cfg, self.market.last_price or float((self.last_signal or {}).get("price") or 0),
            force=True, emit_events=notify_change,
        )
        return self.last_signal

    # ---------------- 自动交易（仅模拟盘） ----------------
    async def _auto_trade(self, sig: dict[str, Any], cfg: dict[str, Any]) -> None:
        """执行共享交易规则；决策逻辑在 rules.decide，与回测完全一致。"""
        price = self.market.last_price or float(sig.get("price") or 0)
        if price <= 0:
            self.auto_note = "暂无有效价格，跳过"
            return
        acct = self.paper.snapshot(price)
        positions = self.paper.positions(True)
        pos_side = positions[0]["side"] if positions else None

        # 冷却统一按 K 线根数计算（与回测同单位）
        interval_sec = INTERVAL_SEC.get(sig.get("interval") or cfg["engine"]["interval"], 300)
        cur_bar_ts = int(sig.get("bar_time") or time.time())
        bars_since = 999999
        if self.last_entry_bar_ts:
            bars_since = max(0, int((cur_bar_ts - self.last_entry_bar_ts) / interval_sec))

        paused = bool(self.paper.daily_loss_breached(acct["equity"]))
        if paused and self.auto_paused_reason != "daily_loss":
            self.auto_paused_reason = "daily_loss"
            self.paper.add_alert(
                "risk", "risk",
                f"当日亏损达到 {cfg['risk']['max_daily_loss_pct']:.1f}% 上限，自动交易已暂停"
                f"（权益 {acct['equity']:,.2f}）",
            )
        elif not paused and self.auto_paused_reason == "daily_loss":
            self.auto_paused_reason = ""
            self.paper.add_alert("info", "risk", "当日风险恢复，自动交易重新启用")

        decision = R.decide(R.DecisionCtx(
            side=str(sig.get("side") or "FLAT"),
            score=float(sig.get("score") or 0),
            pos_side=pos_side,
            threshold=float(cfg["engine"]["threshold"]),
            min_score_flip=float(cfg["engine"].get("min_score_flip", 0)),
            close_on_flat=bool(cfg["engine"].get("close_on_flat", True)),
            cooldown_bars=int(cfg["engine"].get("cooldown_bars", 0)),
            bars_since_entry=bars_since,
            daily_paused=paused,
            equity_ok=float(acct["equity"]) > 0,
            has_stop=bool(sig.get("stop_loss")),
        ))
        self.auto_note = decision.note
        base = self.market.symbol.split("_")[0]
        slip = float(cfg["risk"].get("slippage_bps", 0))

        if decision.action in ("CLOSE", "FLIP"):
            try:
                closed = self.paper.close_position(
                    price=R.apply_slip(price, -1 if pos_side == "LONG" else 1, slip),
                    reason="反向信号" if decision.action == "FLIP" else decision.note,
                )
                self.paper.add_alert(
                    "warn" if decision.action == "FLIP" else "info", "trade",
                    f"{decision.note} · 平仓 #{closed[0]['id']} 盈亏 {sum(c['pnl'] for c in closed):+,.2f}",
                )
            except PaperError as exc:
                self.auto_note = f"平仓失败：{exc}"
                return

        if decision.action in ("OPEN", "FLIP"):
            want = str(sig["side"])
            direction = 1 if want == "LONG" else -1
            atr_v = float(sig.get("atr") or 0)
            if atr_v <= 0:
                self.auto_note = "缺少 ATR，跳过自动开仓"
                return
            fill_price = R.apply_slip(price, direction, slip)
            stop, take_profit = R.build_protection(
                want, fill_price, atr_v,
                float(cfg["risk"]["stop_atr_mult"]), float(cfg["risk"]["tp_rr"]),
            )
            try:
                p = self.paper.open_position(
                    side=want,
                    price=fill_price,
                    stop=stop,
                    take_profit=take_profit,
                    risk_pct=float(cfg["risk"]["risk_per_trade_pct"]),
                    leverage=float(cfg["paper"]["leverage"]),
                    strategy="composite",
                    symbol=self.market.symbol,
                    note=f"信号 {float(sig['score']):+.1f}",
                )
                self.last_entry_bar_ts = cur_bar_ts
                self.last_entry_ts = time.time()
                self.paper.add_alert(
                    "signal", "trade",
                    f"模拟盘开{('多' if want == 'LONG' else '空')} {p['qty']:.4f} {base} @ {fill_price:,.2f}"
                    f" · 止损 {stop:,.2f} · 评分 {float(sig['score']):+.1f}",
                )
                self.auto_note = f"已自动开仓 {want}"
            except PaperError as exc:
                self.auto_note = f"开仓失败：{exc}"

    # ---------------- 告警 ----------------
    def _check_price_alerts(self, price: float, cfg: dict[str, Any]) -> None:
        a = cfg["alerts"]
        upper, lower = float(a.get("price_upper") or 0), float(a.get("price_lower") or 0)
        if upper > 0:
            if price >= upper and self._armed["price_hi"]:
                self._armed["price_hi"] = False
                self.paper.add_alert("warn", "price", f"价格上破 {upper:,.2f}，现价 {price:,.2f}")
            elif price < upper * 0.997:
                self._armed["price_hi"] = True
        if lower > 0:
            if price <= lower and self._armed["price_lo"]:
                self._armed["price_lo"] = False
                self.paper.add_alert("warn", "price", f"价格下破 {lower:,.2f}，现价 {price:,.2f}")
            elif price > lower * 1.003:
                self._armed["price_lo"] = True

    def _check_rsi_alerts(self, cfg: dict[str, Any]) -> None:
        sig = self.last_signal
        if not sig:
            return
        r = (sig.get("indicators") or {}).get("rsi")
        if r is None:
            return
        hi, lo = float(cfg["alerts"]["rsi_upper"]), float(cfg["alerts"]["rsi_lower"])
        if r >= hi and self._armed["rsi_hi"]:
            self._armed["rsi_hi"] = False
            self.paper.add_alert("warn", "rsi", f"RSI 进入超买区 {r:.1f}（阈值 {hi:.0f}），注意回调风险")
        elif r < hi - 3:
            self._armed["rsi_hi"] = True
        if r <= lo and self._armed["rsi_lo"]:
            self._armed["rsi_lo"] = False
            self.paper.add_alert("warn", "rsi", f"RSI 进入超卖区 {r:.1f}（阈值 {lo:.0f}），关注反弹机会")
        elif r > lo + 3:
            self._armed["rsi_lo"] = True

    # ---------------- 快照 ----------------
    def snapshot(self) -> dict[str, Any]:
        cfg = self.config.data()
        price = self.market.last_price
        interval = cfg["engine"]["interval"]
        sec = INTERVAL_SEC.get(interval, 300)
        now = time.time()
        bar_close_in = int(sec - (now % sec))
        acct = self.paper.snapshot(price)
        status = self.market.status()
        return {
            "ts": int(now),
            "symbol": self.market.symbol,
            "base": self.market.symbol.split("_")[0],
            "price": price,
            "prev_price": self.market.prev_price,
            "ticker": {
                "change_pct": self.market.ticker.get("change_percentage"),
                "volume_24h_quote": self.market.ticker_rest.get("volume_24h_quote"),
                "high_24h": self.market.ticker_rest.get("high_24h"),
                "low_24h": self.market.ticker_rest.get("low_24h"),
            },
            "status": status,
            "signal": self.last_signal,
            "mtf": self.mtf_snapshot,
            "account": acct,
            "engine": {
                "enabled": cfg["engine"]["enabled"],
                "auto_trade": cfg["engine"]["auto_trade"],
                "interval": interval,
                "threshold": cfg["engine"]["threshold"],
                "last_eval": int(self.last_eval_ts) if self.last_eval_ts else 0,
                "bar_close_in": bar_close_in,
                "auto_note": self.auto_note,
                "paused_reason": self.auto_paused_reason,
            },
            "meta": self.market.market_meta(),
            "alerts": self.paper.alerts(12),
            "live": self.live.status(),
            "fills": self.paper.fills(8, symbol=self.market.symbol),
            "equity_history": self.paper.equity_history(120),
        }