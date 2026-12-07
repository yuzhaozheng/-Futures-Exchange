"""模拟盘（Paper Trading）：SQLite 持久化账本、持仓、风控与交易记录。

- 单笔风险决定仓位：qty = 权益 × 风险% ÷ 止损距离
- 名义价值不超过 权益 × 最大杠杆
- 手续费按成交额单边收取；默认 taker 0.05%
- 重启后账本与持仓保留
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional

from . import rules as R

log = logging.getLogger("paper")

SCHEMA = """
CREATE TABLE IF NOT EXISTS account (
    id INTEGER PRIMARY KEY,
    initial_balance REAL NOT NULL,
    balance REAL NOT NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    qty REAL NOT NULL,
    entry_price REAL NOT NULL,
    leverage REAL NOT NULL,
    stop REAL,
    take_profit REAL,
    opened_at INTEGER NOT NULL,
    strategy TEXT,
    entry_fee REAL NOT NULL DEFAULT 0,
    risk_amount REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'OPEN'
);
CREATE TABLE IF NOT EXISTS fills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    position_id INTEGER,
    symbol TEXT,
    side TEXT,
    action TEXT,
    qty REAL,
    price REAL,
    fee REAL,
    pnl REAL,
    reason TEXT,
    ts INTEGER
);
CREATE TABLE IF NOT EXISTS equity (
    ts INTEGER PRIMARY KEY,
    equity REAL,
    balance REAL,
    price REAL,
    unrealized REAL
);
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER,
    symbol TEXT,
    side TEXT,
    score REAL,
    price REAL,
    threshold REAL,
    acted INTEGER DEFAULT 0,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER,
    level TEXT,
    kind TEXT,
    message TEXT,
    dedupe_key TEXT,
    ack INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS runtime_state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fills_ts ON fills(ts DESC);
CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(ts DESC);
"""


class PaperError(Exception):
    pass


class PaperBroker:
    def __init__(self, path: Path, cfg: dict[str, Any]):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.cfg = cfg
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.executescript(SCHEMA)
            cols = {str(row["name"]) for row in self.conn.execute("PRAGMA table_info(alerts)")}
            if "dedupe_key" not in cols:
                self.conn.execute("ALTER TABLE alerts ADD COLUMN dedupe_key TEXT")
            self.conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_alerts_dedupe "
                "ON alerts(dedupe_key) WHERE dedupe_key IS NOT NULL"
            )
            self.conn.commit()
        self.ensure_account(float(cfg["paper"]["initial_balance"]))
        self._last_equity_write = 0.0
        self._day_key = self._state_get("day_key", "")
        raw_start = self._state_get("day_start_equity", "")
        try:
            self._day_start_equity: Optional[float] = float(raw_start) if raw_start else None
        except (TypeError, ValueError):
            self._day_start_equity = None

    # ---------------- 基础设施 ----------------
    def _state_get(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self.conn.execute(
                "SELECT value FROM runtime_state WHERE key=?", (key,)
            ).fetchone()
        return str(row["value"]) if row is not None else default

    def _state_set(self, key: str, value: str) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO runtime_state (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )

    def state_get(self, key: str, default: str = "") -> str:
        """读取跨重启持久化的轻量状态。"""
        return self._state_get(key, default)

    def state_set(self, key: str, value: str) -> None:
        self._state_set(key, value)

    def state_delete(self, key: str) -> None:
        with self._lock, self.conn:
            self.conn.execute("DELETE FROM runtime_state WHERE key=?", (key,))

    def update_cfg(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg

    def ensure_account(self, initial: float) -> None:
        with self._lock, self.conn:
            row = self.conn.execute("SELECT * FROM account WHERE id=1").fetchone()
            if row is None:
                now = int(time.time())
                self.conn.execute(
                    "INSERT INTO account (id, initial_balance, balance, created_at, updated_at) VALUES (1,?,?,?,?)",
                    (initial, initial, now, now),
                )

    def _account_row(self) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM account WHERE id=1").fetchone()
        if row is None:
            initial = float(self.cfg["paper"]["initial_balance"])
            self.ensure_account(initial)
            row = self.conn.execute("SELECT * FROM account WHERE id=1").fetchone()
        return row

    def positions(self, only_open: bool = True) -> list[dict[str, Any]]:
        with self._lock:
            sql = "SELECT * FROM positions"
            if only_open:
                sql += " WHERE status='OPEN'"
            sql += " ORDER BY id"
            return [dict(r) for r in self.conn.execute(sql).fetchall()]

    # ---------------- 交易 ----------------
    def open_position(
        self,
        side: str,
        price: float,
        qty: Optional[float] = None,
        risk_pct: Optional[float] = None,
        stop: Optional[float] = None,
        take_profit: Optional[float] = None,
        leverage: Optional[float] = None,
        strategy: str = "manual",
        symbol: str = "ETH_USDT",
        fee_rate: Optional[float] = None,
        note: str = "",
    ) -> dict[str, Any]:
        side = side.upper()
        if side not in ("LONG", "SHORT"):
            raise PaperError("方向必须是 LONG 或 SHORT")
        if price <= 0:
            raise PaperError("价格无效")
        if stop is not None:
            stop_v = float(stop)
            if side == "LONG" and stop_v >= float(price):
                raise PaperError("多单止损必须低于开仓价")
            if side == "SHORT" and stop_v <= float(price):
                raise PaperError("空单止损必须高于开仓价")
        if take_profit is not None:
            tp_v = float(take_profit)
            if side == "LONG" and tp_v <= float(price):
                raise PaperError("多单止盈必须高于开仓价")
            if side == "SHORT" and tp_v >= float(price):
                raise PaperError("空单止盈必须低于开仓价")
        with self._lock:
            if self.positions(True):
                raise PaperError("已有持仓，请先平仓（本平台单仓位风控）")
            acct = self._account_row()
            balance = float(acct["balance"])
            lev = float(leverage or self.cfg["paper"]["leverage"])
            lev = max(1.0, min(lev, float(self.cfg["risk"]["max_leverage"])))
            fee_rate = float(self.cfg["risk"]["fee_rate"] if fee_rate is None else fee_rate)

            if qty is None:
                rp = float(risk_pct if risk_pct is not None else self.cfg["risk"]["risk_per_trade_pct"])
                if not stop or stop <= 0:
                    raise PaperError("按风险建仓必须提供止损价")
                dist = abs(price - float(stop))
                if dist <= 0:
                    raise PaperError("止损距离为 0")
                risk_amount = balance * rp / 100.0
                qty = risk_amount / dist
            qty = float(qty)
            if qty <= 0:
                raise PaperError("数量必须大于 0")

            notional = qty * price
            cap = balance * float(self.cfg["risk"]["max_leverage"])
            if notional > cap:
                qty = cap / price
                notional = cap
            if notional < 5:
                raise PaperError("名义价值过小（< 5 USDT）")

            fee = notional * fee_rate
            if fee > balance:
                raise PaperError("余额不足以支付手续费")
            balance -= fee
            now = int(time.time())
            cur = self.conn.execute(
                """INSERT INTO positions
                   (symbol, side, qty, entry_price, leverage, stop, take_profit, opened_at,
                    strategy, entry_fee, risk_amount, status)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?, 'OPEN')""",
                (symbol, side, qty, price, lev, stop, take_profit, now, strategy, fee,
                 abs(price - float(stop)) * qty if stop else 0.0),
            )
            self.conn.execute(
                """INSERT INTO fills (position_id, symbol, side, action, qty, price, fee, pnl, reason, ts)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (cur.lastrowid, symbol, side, "OPEN", qty, price, fee, 0.0, note or "开仓", now),
            )
            self.conn.execute("UPDATE account SET balance=?, updated_at=? WHERE id=1", (balance, now))
            self.conn.commit()
            pos = dict(self.conn.execute("SELECT * FROM positions WHERE id=?", (cur.lastrowid,)).fetchone())
            log.info("paper open %s qty=%.4f @%.2f", side, qty, price)
            return pos

    def close_position(
        self,
        position_id: Optional[int] = None,
        price: Optional[float] = None,
        reason: str = "手动平仓",
        fee_rate: Optional[float] = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            pos_list = self.positions(True)
            if position_id is not None:
                pos_list = [p for p in pos_list if p["id"] == position_id]
            if not pos_list:
                raise PaperError("没有可平仓的持仓")
            if not price or price <= 0:
                raise PaperError("平仓价格无效")
            fee_rate = float(self.cfg["risk"]["fee_rate"] if fee_rate is None else fee_rate)
            closed = []
            acct = self._account_row()
            balance = float(acct["balance"])
            now = int(time.time())
            for p in pos_list:
                d = 1 if p["side"] == "LONG" else -1
                qty = float(p["qty"])
                entry = float(p["entry_price"])
                gross = (price - entry) * qty * d
                fee = abs(price * qty) * fee_rate
                pnl = gross - fee - float(p["entry_fee"])
                balance += gross - fee
                self.conn.execute(
                    """INSERT INTO fills (position_id, symbol, side, action, qty, price, fee, pnl, reason, ts)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (p["id"], p["symbol"], p["side"], "CLOSE", qty, price, fee, pnl, reason, now),
                )
                self.conn.execute("UPDATE positions SET status='CLOSED' WHERE id=?", (p["id"],))
                closed.append({"id": p["id"], "side": p["side"], "pnl": round(pnl, 2),
                               "price": price, "qty": qty, "reason": reason})
            self.conn.execute("UPDATE account SET balance=?, updated_at=? WHERE id=1", (balance, now))
            self.conn.commit()
            log.info("paper close %s", closed)
            return closed

    def update_protection(self, stop: Optional[float] = None, take_profit: Optional[float] = None) -> None:
        with self._lock, self.conn:
            pos = self.positions(True)
            if not pos:
                return
            if stop is not None:
                self.conn.execute("UPDATE positions SET stop=? WHERE id=?", (stop, pos[0]["id"]))
            if take_profit is not None:
                self.conn.execute("UPDATE positions SET take_profit=? WHERE id=?", (take_profit, pos[0]["id"]))

    def check_protection(self, price: float, high: Optional[float] = None, low: Optional[float] = None) -> list[dict[str, Any]]:
        """按最新价（或 K 线高低点）检查止损/止盈并自动平仓。

        成交价与止损判定复用 rules.check_stop_tp，与回测口径一致；
        滑点从配置读取（自动巡检路径），默认与回测相同。
        """
        out: list[dict[str, Any]] = []
        if price <= 0:
            return out
        try:
            slip = float(self.cfg["risk"].get("slippage_bps", 0))
        except (KeyError, TypeError, ValueError):
            slip = 0.0
        for p in self.positions(True):
            side = p["side"]
            hi = high if high is not None else price
            lo = low if low is not None else price
            hit = R.check_stop_tp(side, price, hi, lo, p.get("stop"), p.get("take_profit"), slip)
            if hit:
                reason, px = hit
                out.extend(self.close_position(p["id"], px, reason))
        return out

    # ---------------- 快照与统计 ----------------
    def stats(self) -> dict[str, Any]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT pnl FROM fills WHERE action='CLOSE' ORDER BY id"
            ).fetchall()
            pnls = [float(r["pnl"]) for r in rows if r["pnl"] is not None]
            wins = [p for p in pnls if p > 0]
            losses = [p for p in pnls if p <= 0]
            gross_win = sum(wins)
            gross_loss = abs(sum(losses))
            return {
                "closed_trades": len(pnls),
                "wins": len(wins),
                "losses": len(losses),
                "win_rate_pct": round(len(wins) / len(pnls) * 100.0, 1) if pnls else 0.0,
                "total_pnl": round(sum(pnls), 2),
                "avg_win": round(gross_win / len(wins), 2) if wins else 0.0,
                "avg_loss": round(-gross_loss / len(losses), 2) if losses else 0.0,
                "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else (round(gross_win, 2) if gross_win else 0.0),
                "best": round(max(pnls), 2) if pnls else 0.0,
                "worst": round(min(pnls), 2) if pnls else 0.0,
            }

    def snapshot(self, price: float) -> dict[str, Any]:
        with self._lock:
            acct = self._account_row()
            balance = float(acct["balance"])
            initial = float(acct["initial_balance"])
            positions = self.positions(True)
            unrealized = 0.0
            margin = 0.0
            enriched = []
            for p in positions:
                d = 1 if p["side"] == "LONG" else -1
                qty = float(p["qty"])
                entry = float(p["entry_price"])
                upnl = (price - entry) * qty * d if price else 0.0
                notional = entry * qty
                m = notional / float(p["leverage"] or 1)
                unrealized += upnl
                margin += m
                enriched.append({
                    **p,
                    "mark_price": price,
                    "unrealized": round(upnl, 2),
                    "roe_pct": round(upnl / m * 100.0, 2) if m > 0 else 0.0,
                    "notional": round(notional, 2),
                    "margin": round(m, 2),
                    "liq_price": round(entry * (1 - d / float(p["leverage"] or 1) * 0.95), 2),
                })
            equity = balance + unrealized
            self._day_roll(equity)
            return {
                "initial_balance": round(initial, 2),
                "balance": round(balance, 2),
                "equity": round(equity, 2),
                "unrealized": round(unrealized, 2),
                "margin": round(margin, 2),
                "free_margin": round(equity - margin, 2),
                "total_return_pct": round((equity / initial - 1.0) * 100.0, 2) if initial else 0.0,
                "daily_pnl": round(equity - self._day_start_equity, 2) if self._day_start_equity else 0.0,
                "daily_pnl_pct": round((equity / self._day_start_equity - 1.0) * 100.0, 2)
                if self._day_start_equity else 0.0,
                "positions": enriched,
                "stats": self.stats(),
                "price": price,
            }

    def _day_roll(self, equity: float) -> None:
        import datetime as _dt
        key = _dt.datetime.now().strftime("%Y-%m-%d")
        if key != self._day_key:
            self._day_key = key
            self._day_start_equity = equity
            self._state_set("day_key", key)
            self._state_set("day_start_equity", str(float(equity)))

    def daily_loss_breached(self, equity: float) -> bool:
        self._day_roll(equity)
        if not self._day_start_equity:
            return False
        dd = (1.0 - equity / self._day_start_equity) * 100.0
        return dd >= float(self.cfg["risk"]["max_daily_loss_pct"])

    def record_equity(self, price: float, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_equity_write < 20:
            return
        self._last_equity_write = now
        with self._lock:
            acct = self._account_row()
            balance = float(acct["balance"])
            positions = self.positions(True)
            unreal = 0.0
            for p in positions:
                d = 1 if p["side"] == "LONG" else -1
                unreal += (price - float(p["entry_price"])) * float(p["qty"]) * d
            ts = int(now)
            self.conn.execute(
                "INSERT OR REPLACE INTO equity (ts, equity, balance, price, unrealized) VALUES (?,?,?,?,?)",
                (ts, balance + unreal, balance, price, unreal),
            )
            self.conn.execute("DELETE FROM equity WHERE ts < ?", (ts - 86400 * 30,))
            self.conn.commit()

    def equity_history(self, limit: int = 600) -> list[list[float]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT ts, equity FROM equity ORDER BY ts DESC LIMIT ?", (limit,)
            ).fetchall()
            return [[int(r["ts"]), round(float(r["equity"]), 2)] for r in reversed(rows)]

    def fills(self, limit: int = 60, symbol: Optional[str] = None) -> list[dict[str, Any]]:
        with self._lock:
            if symbol:
                rows = self.conn.execute(
                    "SELECT * FROM fills WHERE symbol=? ORDER BY id DESC LIMIT ?", (symbol, limit)
                ).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT * FROM fills ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            return [dict(r) for r in rows]

    def reset(self, balance: Optional[float] = None) -> dict[str, Any]:
        with self._lock, self.conn:
            initial = float(balance if balance is not None else self.cfg["paper"]["initial_balance"])
            now = int(time.time())
            self.conn.execute("DELETE FROM positions")
            self.conn.execute("DELETE FROM fills")
            self.conn.execute("DELETE FROM equity")
            self.conn.execute("DELETE FROM signals")
            self.conn.execute("DELETE FROM alerts")
            self.conn.execute("DELETE FROM runtime_state")
            self.conn.execute("DELETE FROM account")
            self.conn.execute(
                "INSERT INTO account (id, initial_balance, balance, created_at, updated_at) VALUES (1,?,?,?,?)",
                (initial, initial, now, now),
            )
            self._last_equity_write = 0
            self._day_key = ""
            self._day_start_equity = initial
            self._state_set("day_key", "")
            self._state_set("day_start_equity", str(float(initial)))
            return {"ok": True, "balance": initial}

    # ---------------- 信号与告警 ----------------
    def record_signal(self, sig: dict[str, Any], acted: bool = False, symbol: str = "ETH_USDT") -> None:
        detail = {
            "interval": sig.get("interval"),
            "bar_time": sig.get("bar_time"),
            "strategies": [
                {"key": s["key"], "score": s["score"], "side": s["side"]}
                for s in sig.get("strategies", [])
            ],
            "reasons": {
                s["key"]: s.get("reasons", []) for s in sig.get("strategies", [])
            },
        }
        with self._lock, self.conn:
            self.conn.execute(
                """INSERT INTO signals (ts, symbol, side, score, price, threshold, acted, detail)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (int(sig.get("time") or time.time()), symbol, sig.get("side"), sig.get("score"),
                 sig.get("price"), sig.get("threshold"), 1 if acted else 0,
                 json.dumps(detail, ensure_ascii=False)),
            )

    def recent_signals(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM signals ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                try:
                    d["detail"] = json.loads(d.get("detail") or "{}")
                except json.JSONDecodeError:
                    d["detail"] = {}
                out.append(d)
            return out

    def add_alert(self, level: str, kind: str, message: str,
                  dedupe_key: Optional[str] = None) -> dict[str, Any]:
        """写入告警；提供 dedupe_key 时相同事件只保留一条。"""
        key = str(dedupe_key or "").strip() or None
        with self._lock, self.conn:
            if key:
                row = self.conn.execute(
                    "SELECT * FROM alerts WHERE dedupe_key=?", (key,)
                ).fetchone()
                if row is not None:
                    return dict(row)
            ts = int(time.time())
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO alerts (ts, level, kind, message, dedupe_key, ack) "
                "VALUES (?,?,?,?,?,0)",
                (ts, level, kind, message, key),
            )
            if key and not cur.lastrowid:
                row = self.conn.execute(
                    "SELECT * FROM alerts WHERE dedupe_key=?", (key,)
                ).fetchone()
                if row is not None:
                    return dict(row)
            self.conn.execute("DELETE FROM alerts WHERE id NOT IN (SELECT id FROM alerts ORDER BY id DESC LIMIT 500)")
            return {"id": cur.lastrowid, "ts": ts, "level": level, "kind": kind,
                    "message": message, "dedupe_key": key, "ack": 0}

    def alerts(self, limit: int = 20, since_id: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM alerts WHERE id > ? ORDER BY id DESC LIMIT ?", (since_id, limit)
            ).fetchall()
            return [dict(r) for r in rows]

    def ack_alerts(self) -> None:
        with self._lock, self.conn:
            self.conn.execute("UPDATE alerts SET ack=1 WHERE ack=0")