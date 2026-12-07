"""通知模块：Server酱微信推送 + SMTP 邮件推荐变动通知。

- Server酱轮询告警表，把 signal 及以上级别转发到微信；
- 邮件在“推荐方向发生变动”时发送，同一方向不重复发送；
- 开启操作提醒后，邮件还会发送动能减弱、止损止盈和风控告警；
- 通知游标持久化，服务重启后会补发尚未处理的告警；
- 邮件授权码只保存在本机 data/config.json，前端和日志均不返回明文。
"""
from __future__ import annotations

import asyncio
import copy
import logging
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formatdate
from typing import Any, Optional

import httpx

log = logging.getLogger("notify")

LEVELS = {"info": 1, "signal": 2, "warn": 3, "risk": 4}
TITLES = {"risk": "风险提醒", "warn": "到价提醒", "signal": "策略信号", "info": "策略提示"}
SIDES = {"LONG": "做多", "SHORT": "做空", "FLAT": "观望"}
INTERVAL_SECONDS = {
    "1M": 60, "5M": 300, "15M": 900, "30M": 1800,
    "1H": 3600, "4H": 14400, "8H": 28800, "1D": 86400,
}
API = "https://sctapi.ftqq.com/{key}.send"
CURSOR_KEY = "notify_cursor_v1"


class Notifier:
    def __init__(self, config: Any, paper: Any, market: Any) -> None:
        self.config = config
        self.paper = paper
        self.market = market
        self._task: Optional[asyncio.Task] = None
        self._worker: Optional[asyncio.Task] = None
        self._email_worker: Optional[asyncio.Task] = None
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._email_queue: asyncio.Queue = asyncio.Queue(maxsize=50)
        self._client: Optional[httpx.AsyncClient] = None
        self._cursor = 0
        self.sent = 0
        self.last_ok = 0.0
        self.last_error = ""
        self.last_latency_ms = 0
        self.email_sent = 0
        self.email_last_ok = 0.0
        self.email_last_error = ""
        self.email_last_latency_ms = 0

    async def start(self) -> None:
        max_id = self._max_id()
        try:
            raw = self.paper.state_get(CURSOR_KEY, "")
            stored = int(raw) if raw else max_id
        except (TypeError, ValueError, AttributeError):
            stored = max_id
        # 首次运行或账本重置后从最新开始；正常重启则从上次处理位置继续。
        self._cursor = max(0, min(stored, max_id))
        self._task = asyncio.create_task(self._poll_loop(), name="notify-poll")
        self._worker = asyncio.create_task(self._send_loop(), name="notify-send")
        self._email_worker = asyncio.create_task(self._email_loop(), name="notify-email")

    async def stop(self) -> None:
        for t in (self._task, self._worker, self._email_worker):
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
                    try:
                        self.paper.state_set(CURSOR_KEY, str(self._cursor))
                    except Exception:  # noqa: BLE001
                        log.debug("持久化通知游标失败", exc_info=True)
                    email = cfg.get("email") or {}
                    email_ready = bool(
                        email.get("enabled")
                        and email.get("action_reminders", True)
                        and self._email_ready(email)
                    )
                    floor = LEVELS.get(cfg["min_level"], 2)
                    for a in fresh:
                        if cfg["enabled"] and cfg["sendkey"] and LEVELS.get(a["level"], 1) >= floor:
                            try:
                                self._queue.put_nowait(a)
                            except asyncio.QueueFull:
                                log.warning("推送队列已满，丢弃告警 %s", a["id"])
                        if email_ready and self._is_actionable_alert(a):
                            try:
                                self._email_queue.put_nowait({"kind": "alert", "alert": a})
                            except asyncio.QueueFull:
                                log.warning("邮件队列已满，丢弃告警邮件 %s", a["id"])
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

    async def _email_loop(self) -> None:
        while True:
            try:
                event = await self._email_queue.get()
                await self._send_email_event(event)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("邮件通知发送失败")

    @staticmethod
    def _kind_title(kind: str, message: str = "") -> str:
        if kind == "mtf_action":
            return "可操作提醒"
        if kind == "mtf_invalidation":
            return "操作失效"
        if kind == "mtf_risk":
            return "风险提示：暂不追单"
        if kind == "mtf_data":
            return "行情恢复" if "恢复" in message else "行情异常：暂不操作"
        if kind == "mtf_watch":
            return "观察区提醒"
        return ""

    def _text(self, alert: dict[str, Any]) -> tuple[str, str]:
        level = alert.get("level", "info")
        kind = str(alert.get("kind") or "")
        symbol = str(self.market.symbol or "ETH_USDT")
        kind_title = self._kind_title(kind, str(alert.get("message") or ""))
        title = f"{symbol} {kind_title or TITLES.get(level, '策略提示')}"
        price = float(self.market.last_price or 0)
        ts = time.strftime("%m-%d %H:%M:%S", time.localtime(int(alert.get("ts") or time.time())))
        body = f"{alert.get('message', '')}\n\n{symbol} {price:,.2f} · {ts}"
        return title[:60], body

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

    # ---------------- 邮件：方向变动与操作提醒 ----------------
    @staticmethod
    def _email_ready(cfg: dict[str, Any]) -> bool:
        return bool(
            str(cfg.get("smtp_host") or "").strip()
            and str(cfg.get("username") or "").strip()
            and str(cfg.get("password") or "").strip()
            and str(cfg.get("to") or "").strip()
        )

    @staticmethod
    def _is_actionable_alert(alert: dict[str, Any]) -> bool:
        """成交、风控，以及所有 warn/risk 级告警都值得邮件提醒。"""
        kind = str(alert.get("kind") or "").lower()
        level = str(alert.get("level") or "info").lower()
        return kind in (
            "trade", "risk", "mtf_action", "mtf_invalidation", "mtf_risk", "mtf_data",
        ) or level in ("warn", "risk")

    @staticmethod
    def _fmt_timestamp(value: Any) -> str:
        try:
            ts = float(value or 0)
        except (TypeError, ValueError):
            return "未知"
        if ts <= 0:
            return "未知"
        return time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(ts))

    def _recommendation_text(self, event: dict[str, Any]) -> tuple[str, str]:
        sig = event.get("signal") or {}
        prev_side = str(event.get("prev_side") or "FLAT")
        side = str(sig.get("side") or "FLAT")
        symbol = str(sig.get("symbol") or self.market.symbol or "ETH_USDT")
        interval = str(sig.get("interval") or "5m").upper()
        old_text = SIDES.get(prev_side, prev_side)
        new_text = SIDES.get(side, side)
        score = float(sig.get("score") or 0)
        threshold = float(sig.get("threshold") or 0)
        price = float(sig.get("price") or self.market.last_price or 0)
        regime = sig.get("regime") or {}
        trend = regime.get("trend") or "未知"
        volatility = regime.get("volatility") or "未知"

        bar_open = int(sig.get("bar_time") or sig.get("time") or 0)
        bar_close = int(sig.get("bar_close_time") or 0)
        if bar_open and not bar_close:
            bar_close = bar_open + INTERVAL_SECONDS.get(interval, 0)
        evaluated_at = float(sig.get("evaluated_at") or 0)
        now = self._fmt_timestamp(time.time())

        score_line = f"综合评分：{score:+.1f}（阈值 ±{threshold:.0f}）"
        try:
            prev_score = float(event["prev_score"]) if event.get("prev_score") is not None else None
        except (TypeError, ValueError):
            prev_score = None
        if prev_score is not None:
            score_line = f"综合评分：{prev_score:+.1f} → {score:+.1f}（阈值 ±{threshold:.0f}）"

        lines = [
            "策略推荐方向发生变动",
            "",
            f"交易对：{symbol}",
            f"周期：{interval}",
            f"方向：{old_text} → {new_text}",
            score_line,
            f"K 线区间：{self._fmt_timestamp(bar_open)} → {self._fmt_timestamp(bar_close)}",
            f"K 线收盘价（信号价）：{price:,.2f}",
            f"市场状态：{trend} / {volatility}",
            f"信号生成：{self._fmt_timestamp(evaluated_at)}",
            f"邮件生成：{now}",
        ]
        if evaluated_at and bar_close:
            lines.append(f"收盘后计算：{max(0.0, evaluated_at - bar_close):.1f} 秒")

        strategies = sig.get("strategies") or []
        if strategies:
            lines.extend(["", "子策略评分："])
            for s in strategies:
                if not s.get("enabled", True):
                    continue
                lines.append(f"- {s.get('label') or s.get('key', '策略')}：{float(s.get('score') or 0):+.1f}")
        lines.extend([
            "",
            "说明：信号只使用已收盘 K 线；从收盘、行情最终数据刷新到 SMTP 送达通常会有数秒延迟。",
            "这是策略台自动发送的推荐变动提醒，不构成投资建议。",
        ])
        subject = f"[{symbol}] 推荐变动：{old_text} → {new_text}"
        return subject[:120], "\n".join(lines)

    async def notify_recommendation_change(self, sig: dict[str, Any], prev: Optional[dict[str, Any]]) -> None:
        """由引擎在推荐方向变化时调用；启动后的第一次评估不发送。"""
        if not prev:
            return
        cfg = self.config.data()["notify"]["email"]
        if not cfg.get("enabled") or not self._email_ready(cfg):
            return
        event = {
            "kind": "recommendation",
            "signal": copy.deepcopy(sig),
            "prev_side": prev.get("side") or "FLAT",
            "prev_score": prev.get("score"),
        }
        try:
            self._email_queue.put_nowait(event)
        except asyncio.QueueFull:
            log.warning("邮件队列已满，丢弃推荐变动通知")

    async def notify_signal_weakened(self, sig: dict[str, Any], prev: Optional[dict[str, Any]]) -> None:
        """同一方向下评分跌破入场阈值时发送一次操作提醒，不改变策略方向。"""
        if not prev:
            return
        cfg = self.config.data()["notify"]["email"]
        if (
            not cfg.get("enabled")
            or not cfg.get("action_reminders", True)
            or not self._email_ready(cfg)
        ):
            return
        event = {
            "kind": "weakening",
            "signal": copy.deepcopy(sig),
            "prev_side": prev.get("side") or "FLAT",
            "prev_score": prev.get("score"),
        }
        try:
            self._email_queue.put_nowait(event)
        except asyncio.QueueFull:
            log.warning("邮件队列已满，丢弃动能减弱提醒")

    def _weakening_text(self, event: dict[str, Any]) -> tuple[str, str]:
        sig = event.get("signal") or {}
        side = str(sig.get("side") or "FLAT")
        side_text = SIDES.get(side, side)
        symbol = str(sig.get("symbol") or self.market.symbol or "ETH_USDT")
        interval = str(sig.get("interval") or "5m").upper()
        score = float(sig.get("score") or 0)
        threshold = float(sig.get("threshold") or 0)
        try:
            prev_score = float(event.get("prev_score")) if event.get("prev_score") is not None else None
        except (TypeError, ValueError):
            prev_score = None
        price = float(sig.get("price") or self.market.last_price or 0)
        regime = sig.get("regime") or {}
        trend = regime.get("trend") or "未知"
        volatility = regime.get("volatility") or "未知"
        bar_open = int(sig.get("bar_time") or sig.get("time") or 0)
        bar_close = int(sig.get("bar_close_time") or 0)
        if bar_open and not bar_close:
            bar_close = bar_open + INTERVAL_SECONDS.get(interval, 0)

        if side == "LONG":
            action = "已有仓位：收紧止损、考虑分批止盈；空仓：暂不追多。"
        elif side == "SHORT":
            action = "已有仓位：收紧止损、考虑分批止盈；空仓：暂不追空。"
        else:
            action = "暂不新开仓，等待下一根 K 线确认。"
        prev_text = f"{prev_score:+.1f} → " if prev_score is not None else ""
        lines = [
            "持仓方向未变，但综合评分已跌破入场阈值。",
            "",
            f"交易对：{symbol}",
            f"周期：{interval}",
            f"当前方向：{side_text}（迟滞状态）",
            f"综合评分：{prev_text}{score:+.1f}（入场阈值 ±{threshold:.0f}）",
            f"K 线区间：{self._fmt_timestamp(bar_open)} → {self._fmt_timestamp(bar_close)}",
            f"K 线收盘价（信号价）：{price:,.2f}",
            f"市场状态：{trend} / {volatility}",
            "",
            f"建议操作：{action}",
            "说明：这是强度提醒，不会自动改变策略方向；只有评分继续跨过退出条件或反向阈值时，才会正式转中性/反向。",
            "这是策略台自动发送的操作提醒，不构成投资建议。",
        ]
        move_text = {"LONG": "多头", "SHORT": "空头"}.get(side, side_text)
        subject = f"[{symbol}] 操作提醒：{move_text}动能减弱"
        return subject[:120], "\n".join(lines)

    def _alert_email_text(self, alert: dict[str, Any]) -> tuple[str, str]:
        level = str(alert.get("level") or "info")
        kind = str(alert.get("kind") or "alert")
        kind_text = self._kind_title(kind, str(alert.get("message") or "")) or {
            "trade": "成交", "risk": "风控", "price": "价格", "rsi": "RSI",
        }.get(kind, "提醒")
        symbol = str(self.market.symbol or "ETH_USDT")
        price = float(self.market.last_price or 0)
        ts = self._fmt_timestamp(alert.get("ts") or time.time())
        subject = f"[{symbol}] {kind_text}"
        body = "\n".join([
            str(alert.get("message") or ""),
            "",
            f"交易对：{symbol}",
            f"当前价格：{price:,.2f}",
            f"触发时间：{ts}",
            "",
            "请到策略台核对持仓、止损与账户风险。",
            "这是策略台自动发送的操作提醒，不构成投资建议。",
        ])
        return subject[:120], body

    async def _send_email_event(self, event: dict[str, Any]) -> None:
        kind = str(event.get("kind") or "recommendation")
        if kind == "alert":
            subject, body = self._alert_email_text(event.get("alert") or {})
        elif kind == "weakening":
            subject, body = self._weakening_text(event)
        else:
            subject, body = self._recommendation_text(event)
        await self._deliver_email(event, subject, body)

    async def _deliver_email(self, event: dict[str, Any], subject: str, body: str) -> bool:
        cfg = self.config.data()["notify"]["email"]
        if not cfg.get("enabled") or not self._email_ready(cfg):
            return False
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                ms = await asyncio.to_thread(self._smtp_send, dict(cfg), subject, body)
                self.email_sent += 1
                self.email_last_ok = time.time()
                self.email_last_latency_ms = ms
                self.email_last_error = ""
                delay = float((event.get("signal") or {}).get("evaluation_delay") or 0)
                log.info("操作提醒邮件已发送: %s（收盘后 %.1f 秒）", subject, delay)
                return True
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt < 2:
                    await asyncio.sleep(1.5 * (attempt + 1))
        self.email_last_error = str(last_exc)[:300]
        log.warning("操作提醒邮件发送失败（已重试 3 次）: %s", last_exc)
        return False

    def _smtp_send(self, cfg: dict[str, Any], subject: str, body: str) -> int:
        host = str(cfg.get("smtp_host") or "").strip()
        port = int(cfg.get("smtp_port") or 465)
        security = str(cfg.get("security") or "ssl").lower()
        username = str(cfg.get("username") or "").strip()
        password = str(cfg.get("password") or "")
        sender = str(cfg.get("from") or username).strip()
        recipients = [x.strip() for x in str(cfg.get("to") or "").split(",") if x.strip()]
        if not host or not username or not password or not sender or not recipients:
            raise RuntimeError("邮件配置不完整，请填写 SMTP、账号、授权码和收件人")

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = sender
        msg["To"] = ", ".join(recipients)
        msg["Date"] = formatdate(localtime=True)
        msg["X-Mailer"] = "Futures-Exchange-Notifier"
        msg.set_content(body)

        t0 = time.perf_counter()
        context = ssl.create_default_context()
        if security == "ssl":
            with smtplib.SMTP_SSL(host, port, timeout=20, context=context) as smtp:
                smtp.login(username, password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=20) as smtp:
                smtp.ehlo()
                if security == "starttls":
                    smtp.starttls(context=context)
                    smtp.ehlo()
                smtp.login(username, password)
                smtp.send_message(msg)
        return int((time.perf_counter() - t0) * 1000)

    async def send_test(self) -> dict[str, Any]:
        cfg = self.config.data()["notify"]
        if not cfg["sendkey"]:
            return {"ok": False, "error": "还没有填写 SendKey"}
        try:
            ms = await self._post("Server酱测试", f"策略台已接通 Server酱。\n\n{self.market.symbol} {float(self.market.last_price or 0):,.2f}")
            self.last_ok = time.time()
            self.last_error = ""
            return {"ok": True, "latency_ms": ms}
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)[:200]
            return {"ok": False, "error": str(exc)[:200]}

    async def send_email_test(self) -> dict[str, Any]:
        cfg = self.config.data()["notify"]["email"]
        if not self._email_ready(cfg):
            return {"ok": False, "error": "邮件配置不完整，请填写 SMTP、账号、授权码和收件人"}
        symbol = str(self.market.symbol or "ETH_USDT")
        price = float(self.market.last_price or 0)
        subject = f"[{symbol}] 邮件通知测试"
        body = (
            "策略台邮件通知已接通。\n\n"
            f"交易对：{symbol}\n当前价格：{price:,.2f}\n"
            f"时间：{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime())}\n\n"
            "收到这封邮件，说明推荐变动通知可以正常发送。"
        )
        try:
            ms = await asyncio.to_thread(self._smtp_send, dict(cfg), subject, body)
            self.email_last_ok = time.time()
            self.email_last_latency_ms = ms
            self.email_last_error = ""
            return {"ok": True, "latency_ms": ms, "to": cfg.get("to", "")}
        except Exception as exc:  # noqa: BLE001
            self.email_last_error = str(exc)[:300]
            return {"ok": False, "error": str(exc)[:300]}

    def snapshot(self) -> dict[str, Any]:
        cfg = self.config.data()["notify"]
        email = cfg.get("email") or {}
        return {
            "enabled": bool(cfg["enabled"]),
            "configured": bool(cfg["sendkey"]),
            "min_level": cfg["min_level"],
            "sent": self.sent,
            "last_ok": int(self.last_ok) if self.last_ok else 0,
            "last_latency_ms": self.last_latency_ms,
            "last_error": self.last_error,
            "cursor": self._cursor,
            "email": {
                "enabled": bool(email.get("enabled")),
                "configured": self._email_ready(email),
                "to": email.get("to", ""),
                "sent": self.email_sent,
                "last_ok": int(self.email_last_ok) if self.email_last_ok else 0,
                "last_latency_ms": self.email_last_latency_ms,
                "last_error": self.email_last_error,
            },
        }
