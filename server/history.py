"""历史 K 线本地缓存：SQLite 分页同步 + 增量更新。

Gate 限制「最多 10000 点近期数据」，2 年以内的 1h/4h 可以拉全，
更短的周期拉不满，只能如实告诉用户上限（见 docs/phase2-design.md）。
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional

from .gate import GateClient
from .config import DATA_DIR

log = logging.getLogger("history")

DB_PATH = DATA_DIR / "history.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS candles (
    symbol   TEXT NOT NULL,
    interval TEXT NOT NULL,
    t        INTEGER NOT NULL,
    o REAL, h REAL, l REAL, c REAL, v REAL,
    PRIMARY KEY (symbol, interval, t)
);
CREATE INDEX IF NOT EXISTS idx_hist ON candles(symbol, interval, t);
"""

INTERVAL_SEC = {
    "1m": 60, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "4h": 14400, "8h": 28800, "1d": 86400,
}
# Gate 每个周期约 10000 根上限
MAX_BARS = {iv: 10000 for iv in INTERVAL_SEC}


class HistoryStore:
    def __init__(self, client: GateClient, path: Path = DB_PATH) -> None:
        self.client = client
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    # ---------------- 查询 ----------------
    def stats(self, symbol: Optional[str] = None) -> dict[str, Any]:
        with self._lock:
            q = "SELECT symbol, interval, COUNT(*) n, MIN(t) lo, MAX(t) hi FROM candles"
            params: tuple = ()
            if symbol:
                q += " WHERE symbol=?"
                params = (symbol,)
            q += " GROUP BY symbol, interval ORDER BY symbol, interval"
            rows = self.conn.execute(q, params).fetchall()
        return {
            "items": [
                {
                    "symbol": r["symbol"], "interval": r["interval"],
                    "bars": int(r["n"]),
                    "from_ts": int(r["lo"]), "to_ts": int(r["hi"]),
                    "max_bars": MAX_BARS.get(r["interval"], 10000),
                }
                for r in rows
            ],
            "path": str(self.path),
        }

    def load(self, symbol: str, interval: str,
             start_ts: Optional[int] = None, end_ts: Optional[int] = None) -> list[dict[str, Any]]:
        with self._lock:
            q = "SELECT t,o,h,l,c,v FROM candles WHERE symbol=? AND interval=?"
            params: list[Any] = [symbol, interval]
            if start_ts is not None:
                q += " AND t>=?"
                params.append(int(start_ts))
            if end_ts is not None:
                q += " AND t<=?"
                params.append(int(end_ts))
            q += " ORDER BY t"
            rows = self.conn.execute(q, params).fetchall()
        return [
            {"t": int(r["t"]), "o": float(r["o"]), "h": float(r["h"]),
             "l": float(r["l"]), "c": float(r["c"]), "v": float(r["v"])}
            for r in rows
        ]

    def latest_ts(self, symbol: str, interval: str) -> Optional[int]:
        with self._lock:
            row = self.conn.execute(
                "SELECT MAX(t) t FROM candles WHERE symbol=? AND interval=?", (symbol, interval)
            ).fetchone()
        return int(row["t"]) if row and row["t"] is not None else None

    def earliest_ts(self, symbol: str, interval: str) -> Optional[int]:
        with self._lock:
            row = self.conn.execute(
                "SELECT MIN(t) t FROM candles WHERE symbol=? AND interval=?", (symbol, interval)
            ).fetchone()
        return int(row["t"]) if row and row["t"] is not None else None

    # ---------------- 同步 ----------------
    async def sync(self, symbol: str, interval: str, target_bars: int,
                   progress: Optional[Any] = None) -> dict[str, Any]:
        """同步到目标根数。返回统计；progress 是可调用 (pct, msg) 的回调。"""
        symbol = symbol.upper()
        cap = MAX_BARS.get(interval, 10000)
        target = min(int(target_bars), cap)
        latest = self.latest_ts(symbol, interval)
        pages = 0
        added_new = 0

        def report(pct: float, msg: str) -> None:
            if progress:
                try:
                    progress(min(100.0, max(0.0, pct)), msg)
                except Exception:  # noqa: BLE001
                    pass

        # 1) 增量：从已有最新一根之后补到当前
        if latest is not None:
            rows = await self.client.candles(symbol, interval, 2000)
            fresh = self._insert(symbol, interval, rows)
            added_new = fresh
            report(10, f"增量更新 {fresh} 根")

        current = self.conn.execute(
            "SELECT COUNT(*) n FROM candles WHERE symbol=? AND interval=?", (symbol, interval)
        ).fetchone()["n"]

        # 2) 向后翻页补历史
        while current < target:
            oldest = self.earliest_ts(symbol, interval)
            until = (oldest - 1) if oldest is not None else int(time.time())
            before = current
            # Gate limit=2000 实际返回 2001，翻页以最早 t - 1 为下一页 to
            rows = await self.client.candles(symbol, interval, 2000, until=until)
            if not rows:
                break
            added = self._insert(symbol, interval, rows)
            current = self.conn.execute(
                "SELECT COUNT(*) n FROM candles WHERE symbol=? AND interval=?", (symbol, interval)
            ).fetchone()["n"]
            pages += 1
            report(10 + 85 * current / target, f"第 {pages} 页 +{added} 根，共 {current} 根")
            if current == before or added == 0:
                break  # 已到 Gate 历史边界
            await asyncio.sleep(0.3)  # 温和限流

        report(100, "完成")
        lo = self.earliest_ts(symbol, interval)
        hi = self.latest_ts(symbol, interval)
        return {
            "ok": True, "symbol": symbol, "interval": interval,
            "target": target, "bars": int(current),
            "from_ts": lo, "to_ts": hi, "pages": pages,
            "incremental": added_new,
            "truncated": int(current) < target,
            "note": "已达 Gate 近期数据上限（约 10000 根），无法继续往前" if int(current) < target else "",
        }

    def _insert(self, symbol: str, interval: str, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        data = [
            (symbol, interval, int(r["t"]), float(r["o"]), float(r["h"]),
             float(r["l"]), float(r["c"]), float(r.get("v") or 0.0))
            for r in rows
        ]
        with self._lock, self.conn:
            before = self.conn.total_changes
            self.conn.executemany(
                "INSERT OR IGNORE INTO candles(symbol,interval,t,o,h,l,c,v) VALUES (?,?,?,?,?,?,?,?)",
                data,
            )
        return max(0, self.conn.total_changes - before)
