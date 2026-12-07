"""FastAPI 服务：REST + WebSocket + 静态前端。"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import strategies as st
from .backtest import optimize, run_backtest
from .config import CONFIG_PATH, DATA_DIR, DB_PATH, ROOT, Config, sanitize
from .engine import Engine
from .gate import GateClient, GateError
from .history import HistoryStore
from .live import LiveBroker, LiveError
from .market import INTERVAL_SEC, INTERVALS, MarketFeed
from .news import NewsFeed
from .notify import Notifier
from .paper import PaperBroker, PaperError
from .validation import monte_carlo, sensitivity, walk_forward, walk_forward_fixed, walk_forward_multi

DATA_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(DATA_DIR / "app.log", encoding="utf-8"),
    ],
)
log = logging.getLogger("app")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("argostranslate").setLevel(logging.WARNING)

WEB_DIR = ROOT / "web"

config = Config()
paper = PaperBroker(DB_PATH, config.data())
_initial_cfg = config.data()
client = GateClient(settle=_initial_cfg["settle"], key=_initial_cfg["live"]["api_key"], secret=_initial_cfg["live"]["api_secret"])
market = MarketFeed(_initial_cfg, client)
live = LiveBroker(_initial_cfg, client)
notifier = Notifier(config, paper, market)
engine = Engine(config, market, paper, live, notifier)
history = HistoryStore(client)
news = NewsFeed(config)

_backtest_lock = asyncio.Lock()
_optimize_lock = asyncio.Lock()
_validation_lock = asyncio.Lock()
_jobs: dict[str, dict[str, Any]] = {}


def _new_job(kind: str) -> str:
    job_id = f"{kind}-{int(time.time() * 1000)}-{len(_jobs)}"
    _jobs[job_id] = {
        "kind": kind, "status": "queued", "progress": 0.0,
        "message": "排队中", "result": None, "error": "", "ts": time.time(),
    }
    return job_id


def _job_progress(job_id: str):
    def cb(pct: float, msg: str) -> None:
        if job_id in _jobs:
            _jobs[job_id].update(progress=float(pct), message=str(msg))
    return cb


async def _run_job(job_id: str, fn, *args, **kwargs) -> None:
    if job_id not in _jobs:
        return
    _jobs[job_id]["status"] = "running"
    try:
        result = await fn(*args, **kwargs)
        _jobs[job_id].update(status="done", progress=100.0, message="完成", result=result)
    except Exception as exc:  # noqa: BLE001
        log.exception("后台任务 %s 失败", job_id)
        _jobs[job_id].update(status="error", error=str(exc)[:400], message=str(exc)[:200])


def _apply_runtime(cfg: dict[str, Any]) -> None:
    previous_interval = (engine.last_signal or {}).get("interval")
    if previous_interval and previous_interval != cfg["engine"]["interval"]:
        engine.reset_signal_state()
    market.cfg = cfg
    market.symbol = cfg["symbol"]
    market.active_interval = cfg["engine"]["interval"]
    paper.update_cfg(cfg)
    live.update_cfg(cfg)
    client.settle = cfg["settle"]
    client.key = cfg["live"]["api_key"]
    client.secret = cfg["live"]["api_secret"]
    engine.last_bar_t = 0  # 参数变化后强制重新评估


def _public_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(cfg)
    key = out["live"].get("api_key") or ""
    secret = out["live"].get("api_secret") or ""
    out["live"]["api_key"] = (f"••••{key[-4:]}" if key else "")
    out["live"]["api_secret"] = ("••••••••" if secret else "")
    out["live"]["has_secret"] = bool(secret)

    sendkey = out["notify"].get("sendkey") or ""
    out["notify"]["sendkey"] = "••••••••" if sendkey else ""
    out["notify"]["configured"] = bool(sendkey)

    email = out["notify"].setdefault("email", {})
    email["password"] = "••••••••" if email.get("password") else ""
    email["configured"] = bool(email.get("username") and email.get("password") and email.get("to"))
    return out


@asynccontextmanager
async def lifespan(app: FastAPI):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    log.info("启动行情源 %s", market.symbol)
    await market.start()
    await live.refresh_contract()
    await notifier.start()
    await engine.start()
    await news.start()
    try:
        await engine.force_evaluate()
    except Exception:  # noqa: BLE001
        log.exception("首次评估失败")
    yield
    log.info("关闭中…")
    await notifier.stop()
    await news.stop()
    await engine.stop()
    await market.stop()
    await client.close()


app = FastAPI(title="ETH 监控与策略平台", version="1.0.0", lifespan=lifespan)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "ts": int(time.time()),
        "ws": market.ws_connected,
        "price": market.last_price,
        "symbol": market.symbol,
        "interval": config.data()["engine"]["interval"],
        "mtf_state": (engine.mtf_state or {}).get("state"),
        "mtf_zone": (engine.mtf_state or {}).get("zone_id"),
    }


@app.get("/api/config")
async def get_config() -> dict[str, Any]:
    return {
        "config": _public_cfg(config.data()),
        "intervals": INTERVALS,
        "paths": {"root": str(ROOT), "db": str(DB_PATH), "config": str(CONFIG_PATH)},
    }


@app.put("/api/config")
async def put_config(patch: dict[str, Any]) -> dict[str, Any]:
    patch = copy.deepcopy(patch or {})
    live_patch = patch.get("live")
    if isinstance(live_patch, dict):
        for field in ("api_key", "api_secret"):
            value = live_patch.get(field)
            if value is None or str(value).strip() == "" or "••" in str(value):
                live_patch.pop(field, None)
    notify_patch = patch.get("notify")
    if isinstance(notify_patch, dict):
        value = notify_patch.get("sendkey")
        if value is None or str(value).strip() == "" or "••" in str(value):
            notify_patch.pop("sendkey", None)
        email_patch = notify_patch.get("email")
        if isinstance(email_patch, dict):
            value = email_patch.get("password")
            if value is None or str(value).strip() == "" or "••" in str(value):
                email_patch.pop("password", None)
    stop = patch.pop("stop_engine", False)
    cfg = config.update(patch)
    _apply_runtime(cfg)
    if not stop:
        try:
            await engine.force_evaluate(notify_change=False)
        except Exception:  # noqa: BLE001
            log.exception("配置变更后评估失败")
    return {"ok": True, "config": _public_cfg(cfg)}


_symbol_cache: dict[str, Any] = {"ts": 0.0, "items": []}

CATEGORY_LABEL = {
    "": "crypto",
    "stocks": "stocks",
    "metals": "metals",
    "indices": "indices",
    "forex": "forex",
    "commodities": "commodities",
}


def _symbol_items(rows: list[dict[str, Any]], tickers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """合并 contract 与 ticker：带上成交额、涨跌幅、类目，并按成交额降序。

    与 Gate 官网一致：默认按 24h 成交额排，热门币在前；
    股票/指数/金属类合约单独标注，便于筛选。
    """
    tk: dict[str, dict[str, Any]] = {}
    for t in tickers or []:
        name = str(t.get("contract") or "").upper()
        if name:
            tk[name] = t

    items = []
    for c in rows:
        name = str(c.get("name") or "").upper()
        if not name.endswith("_USDT"):
            continue
        base = name[:-5]
        if not base or not base.isalnum():
            continue
        t = tk.get(name) or {}
        try:
            vol = float(t.get("volume_24h_quote") or 0.0)
        except (TypeError, ValueError):
            vol = 0.0
        try:
            chg = float(t.get("change_percentage") or 0.0)
        except (TypeError, ValueError):
            chg = 0.0
        items.append({
            "symbol": name,
            "base": base,
            "multiplier": float(c.get("quanto_multiplier") or 0),
            "category": CATEGORY_LABEL.get(str(c.get("contract_type") or "").lower(), "crypto"),
            "volume": round(vol, 0),
            "change_pct": round(chg, 2),
            "pre_market": bool(c.get("is_pre_market")),
            "launched": int(c.get("launch_time") or 0),
        })
    # 有成交额的按成交额降序；没成交额的排后面按字母
    items.sort(key=lambda x: (-x["volume"], x["symbol"]))
    return items


@app.get("/api/symbols")
async def api_symbols() -> dict[str, Any]:
    now = time.time()
    if not _symbol_cache["items"] or now - float(_symbol_cache["ts"]) > 300:
        try:
            rows = await client.contracts()
            tickers = await client.all_tickers()
        except GateError as exc:
            raise HTTPException(502, f"合约列表获取失败：{exc}") from exc
        _symbol_cache["items"] = _symbol_items(rows, tickers)
        _symbol_cache["ts"] = now
    return {
        "current": market.symbol,
        "updated": int(_symbol_cache["ts"]),
        "categories": CATEGORY_LABEL,
        "symbols": _symbol_cache["items"],
    }


@app.post("/api/symbol")
async def api_switch_symbol(payload: dict[str, Any]) -> dict[str, Any]:
    sym = str(payload.get("symbol") or "").strip().upper()
    base = sym[:-5] if sym.endswith("_USDT") else ""
    if not base or not base.isalnum():
        raise HTTPException(400, "合约格式应为 BASE_USDT")
    if paper.positions(True):
        raise HTTPException(400, "请先平掉当前持仓，再切换币种（单仓位风控）")
    if sym == market.symbol and sym == config.data()["symbol"]:
        return {"ok": True, "symbol": sym, "base": base}
    try:
        contract = await client.contract(sym)
    except GateError as exc:
        raise HTTPException(400, f"Gate 没有 {sym} 这个合约：{exc}") from exc
    await market.switch_symbol(sym)
    cfg = config.update({"symbol": sym})
    _apply_runtime(cfg)
    try:
        await live.refresh_contract()
    except Exception:  # noqa: BLE001
        log.warning("切换币种后刷新合约失败", exc_info=True)
    engine.reset_symbol_state()
    paper.add_alert("info", "system", f"已切换至 {sym}")
    try:
        await engine.force_evaluate(notify_change=False)
    except Exception:  # noqa: BLE001
        log.exception("切换币种后首次评估失败")
    return {
        "ok": True,
        "symbol": sym,
        "base": base,
        "multiplier": float(contract.get("quanto_multiplier") or 0),
        "candles": len(market.closed_candles(cfg["engine"]["interval"], 5)),
    }


@app.get("/api/analysis")
async def analysis(interval: str = "5m", limit: int = 400) -> dict[str, Any]:
    if interval not in INTERVALS:
        raise HTTPException(400, f"不支持的周期 {interval}")
    limit = max(60, min(900, int(limit)))
    market.active_interval = interval
    rows = market.all_candles(interval)[-limit:]
    if len(rows) < 40:
        rows = await client.candles(market.symbol, interval, max(limit, 200))
    if len(rows) < 20:
        raise HTTPException(503, "行情数据不足，请稍后重试")
    cfg = config.data()

    def work():
        ctx = st.build_context(rows, cfg)
        last_closed = len(rows) - 1
        sec = INTERVAL_SEC.get(interval, 300)
        if rows[-1]["t"] + sec > time.time() + 1:
            last_closed -= 1
        live_sig = st.evaluate(ctx, cfg, len(rows) - 1)
        closed_sig = st.evaluate(ctx, cfg, max(0, last_closed))
        return ctx, live_sig, closed_sig

    ctx, live_sig, closed_sig = await asyncio.to_thread(work)

    def r(seq: list[Optional[float]], digits: int = 2) -> list[Optional[float]]:
        return [None if v is None else round(float(v), digits) for v in seq]

    return {
        "symbol": market.symbol,
        "base": market.symbol.split("_")[0],
        "interval": interval,
        "price": market.last_price,
        "candles": [
            {"t": int(c["t"]), "o": round(c["o"], 2), "h": round(c["h"], 2),
             "l": round(c["l"], 2), "c": round(c["c"], 2), "v": round(c["v"], 2)}
            for c in rows
        ],
        "overlays": {
            "ema_fast": r(ctx["ema_fast"]),
            "ema_slow": r(ctx["ema_slow"]),
            "ema20": r(ctx["ema20"]),
            "ema50": r(ctx["ema50"]),
            "ema200": r(ctx["ema200"]),
            "bb_up": r(ctx["bb_up"]),
            "bb_mid": r(ctx["bb_mid"]),
            "bb_dn": r(ctx["bb_dn"]),
        },
        "oscillator": {
            "rsi": r(ctx["rsi"], 2),
            "macd": r(ctx["macd"], 3),
            "macd_sig": r(ctx["macd_sig"], 3),
            "macd_hist": r(ctx["macd_hist"], 3),
        },
        "atr": r(ctx["atr"], 2),
        "adx": r(ctx["adx"], 1),
        "signal": live_sig,
        "signal_closed": closed_sig,
        "forming": bool(rows[-1]["t"] + INTERVAL_SEC.get(interval, 300) > time.time() + 1),
        "fills": paper.fills(30, symbol=market.symbol),
        "params": {"ema_fast": cfg["strategies"]["trend"]["fast"],
                   "ema_slow": cfg["strategies"]["trend"]["slow"]},
    }


def _backtest_cfg(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    cfg = copy.deepcopy(base)
    for key, value in (overrides or {}).items():
        try:
            if key in ("threshold",):
                cfg["engine"]["threshold"] = float(value)
            elif key in cfg["risk"]:
                cfg["risk"][key] = float(value)
            elif key in cfg["engine"] and key in ("close_on_flat", "cooldown_bars"):
                cfg["engine"][key] = value
        except (TypeError, ValueError):
            continue
    return sanitize(cfg)


@app.post("/api/backtest")
async def api_backtest(payload: dict[str, Any]) -> dict[str, Any]:
    if _backtest_lock.locked():
        raise HTTPException(429, "已有回测在运行，请稍候")
    async with _backtest_lock:
        interval = payload.get("interval") or config.data()["engine"]["interval"]
        if interval not in INTERVALS:
            raise HTTPException(400, "周期无效")
        limit = max(120, min(1500, int(payload.get("limit") or 800)))
        strategy = payload.get("strategy") or "composite"
        if strategy not in st.REGISTRY_ORDER and strategy not in ("composite", "gated"):
            raise HTTPException(400, "策略无效")
        equity = float(payload.get("initial_equity") or config.data()["paper"]["initial_balance"])
        cfg = _backtest_cfg(config.data(), payload.get("overrides") or {})
        if payload.get("threshold") is not None:
            cfg["engine"]["threshold"] = float(payload["threshold"])
        try:
            rows = await client.candles(market.symbol, interval, limit)
        except GateError as exc:
            raise HTTPException(502, f"行情获取失败：{exc}") from exc
        if len(rows) < 60:
            raise HTTPException(400, "K 线数量不足")
        warm = int(payload.get("warmup_bars") or 250)
        warm = max(0, min(500, warm))
        result = await asyncio.to_thread(run_backtest, rows, cfg, strategy, equity, interval, None, True, warm)
        result["interval"] = interval
        result["limit"] = len(rows)
        result["from_ts"] = rows[0]["t"]
        result["to_ts"] = rows[-1]["t"]
        return result


@app.post("/api/optimize")
async def api_optimize(payload: dict[str, Any]) -> dict[str, Any]:
    if _optimize_lock.locked():
        raise HTTPException(429, "已有寻优任务在运行")
    async with _optimize_lock:
        interval = payload.get("interval") or "1h"
        if interval not in INTERVALS:
            raise HTTPException(400, "周期无效")
        limit = max(200, min(1500, int(payload.get("limit") or 800)))
        strategy = payload.get("strategy") or "composite"
        equity = float(payload.get("initial_equity") or 10000)
        cfg = _backtest_cfg(config.data(), payload.get("overrides") or {})
        try:
            rows = await client.candles(market.symbol, interval, limit)
        except GateError as exc:
            raise HTTPException(502, f"行情获取失败：{exc}") from exc
        result = await asyncio.to_thread(
            optimize, rows, cfg, strategy, equity, interval,
            str(payload.get("objective") or "calmar"),
            int(payload.get("min_trades") or 6),
            int(payload.get("top_n") or 8),
            200,
        )
        result["interval"] = interval
        result["limit"] = len(rows)
        return result


@app.get("/api/account")
async def api_account() -> dict[str, Any]:
    price = market.last_price
    acct = paper.snapshot(price)
    return {
        "paper": acct,
        "equity_history": paper.equity_history(400),
        "fills": paper.fills(60),
        "stats": acct["stats"],
        "live": live.status(),
    }


@app.get("/api/signals")
async def api_signals() -> dict[str, Any]:
    return {
        "signal": engine.last_signal,
        "history": paper.recent_signals(40),
        "alerts": paper.alerts(30),
    }


@app.post("/api/paper/order")
async def api_paper_order(payload: dict[str, Any]) -> dict[str, Any]:
    side = str(payload.get("side") or "").upper()
    cfg = config.data()
    price = float(payload.get("price") or market.last_price or 0)
    if price <= 0:
        raise HTTPException(400, "暂无有效价格")
    stop = payload.get("stop")
    tp = payload.get("tp")
    stop = float(stop) if stop not in (None, "", 0) else None
    tp = float(tp) if tp not in (None, "", 0) else None
    risk_pct = payload.get("risk_pct")
    qty = payload.get("qty")
    try:
        p = paper.open_position(
            side=side, price=price,
            qty=float(qty) if qty not in (None, "") else None,
            risk_pct=float(risk_pct) if risk_pct not in (None, "") else float(cfg["risk"]["risk_per_trade_pct"]),
            stop=stop, take_profit=tp,
            leverage=float(cfg["paper"]["leverage"]),
            strategy="manual", symbol=market.symbol, note="手动开仓",
        )
        paper.add_alert("info", "trade", f"手动开{('多' if side == 'LONG' else '空')} {p['qty']:.4f} ETH @ {price:,.2f}")
        return {"ok": True, "position": p, "account": paper.snapshot(price)}
    except PaperError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/paper/close")
async def api_paper_close(payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    payload = payload or {}
    price = float(payload.get("price") or market.last_price or 0)
    if price <= 0:
        raise HTTPException(400, "暂无有效价格")
    try:
        closed = paper.close_position(
            int(payload["id"]) if payload.get("id") else None,
            price, str(payload.get("reason") or "手动平仓"),
        )
        for c in closed:
            paper.add_alert("info" if c["pnl"] >= 0 else "warn", "trade",
                            f"手动平仓 #{c['id']} @ {price:,.2f}，盈亏 {c['pnl']:+,.2f} USDT")
        return {"ok": True, "closed": closed, "account": paper.snapshot(price)}
    except PaperError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/paper/reset")
async def api_paper_reset(payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    payload = payload or {}
    balance = payload.get("balance")
    return paper.reset(float(balance) if balance not in (None, "") else None)


@app.get("/api/alerts")
async def api_alerts(limit: int = 30, since_id: int = 0) -> dict[str, Any]:
    return {"alerts": paper.alerts(min(200, limit), since_id)}


@app.post("/api/alerts/ack")
async def api_alerts_ack() -> dict[str, Any]:
    paper.ack_alerts()
    return {"ok": True}


@app.get("/api/notify/status")
async def api_notify_status() -> dict[str, Any]:
    return notifier.snapshot()


@app.post("/api/notify/test")
async def api_notify_test() -> dict[str, Any]:
    if not config.data()["notify"]["enabled"]:
        raise HTTPException(400, "请先启用 Server酱推送（并保存）")
    return await notifier.send_test()


@app.post("/api/notify/email/test")
async def api_notify_email_test() -> dict[str, Any]:
    return await notifier.send_email_test()


# ---------------- 资讯雷达 ----------------
@app.get("/api/news")
async def api_news(limit: int = 50, category: str = "", min_impact: float = 0.0) -> dict[str, Any]:
    return news.snapshot(limit=limit, category=category, min_impact=min_impact)


@app.get("/api/news/status")
async def api_news_status() -> dict[str, Any]:
    snap = news.snapshot(limit=1)
    return {
        "count": snap["count"],
        "last_refresh": snap["last_refresh"],
        "last_error": snap["last_error"],
        "sources": snap["sources"],
    }


@app.post("/api/news/refresh")
async def api_news_refresh() -> dict[str, Any]:
    return await news.refresh()


@app.post("/api/news/translate")
async def api_news_translate(payload: dict[str, Any]) -> dict[str, Any]:
    ids = payload.get("ids") or []
    if not isinstance(ids, list):
        raise HTTPException(400, "ids 必须是数组")
    return await news.translate_items([str(x) for x in ids])


# ---------------- Phase 2：历史数据与验证 ----------------
@app.get("/api/history/status")
async def api_history_status() -> dict[str, Any]:
    return history.stats()


@app.post("/api/history/sync")
async def api_history_sync(payload: dict[str, Any]) -> dict[str, Any]:
    sym = str(payload.get("symbol") or config.data()["symbol"]).upper()
    interval = str(payload.get("interval") or "1h")
    if interval not in INTERVALS:
        raise HTTPException(400, "周期无效")
    target = max(200, min(10000, int(payload.get("target_bars") or 8760)))
    job_id = _new_job("history")
    asyncio.create_task(_run_job(
        job_id, history.sync, sym, interval, target, _job_progress(job_id),
    ))
    return {"ok": True, "job_id": job_id}


def _load_for_validation(symbol: str, interval: str, limit: int) -> tuple[list[dict[str, Any]], str]:
    """优先读本地缓存；缓存不足则回退实时 API（并记录来源）。"""
    rows = history.load(symbol, interval)
    if len(rows) >= limit:
        return rows[-limit:], "cache"
    live_rows = market.all_candles(interval)
    if len(live_rows) >= limit:
        return live_rows[-limit:], "market"
    return rows, "cache"


@app.post("/api/walkforward")
async def api_walkforward(payload: dict[str, Any]) -> dict[str, Any]:
    if _validation_lock.locked():
        raise HTTPException(429, "已有验证任务在运行，请稍候")
    sym = str(payload.get("symbol") or config.data()["symbol"]).upper()
    interval = str(payload.get("interval") or "4h")
    if interval not in INTERVALS:
        raise HTTPException(400, "周期无效")
    multi = bool(payload.get("multi", True))
    mode = str(payload.get("mode") or "fixed")
    if mode not in ("fixed", "optimize"):
        raise HTTPException(400, "mode 只能是 fixed 或 optimize")
    need = int(payload.get("train_bars") or 4000) + int(payload.get("test_bars") or 800)
    # 尽量用满本地缓存（最多 10000 根），滚动段数才足够
    rows, source = _load_for_validation(sym, interval, 10000)
    if len(rows) < 1200:
        raise HTTPException(400, f"历史数据不足：{len(rows)} 根，请先同步更长历史（建议 {interval} ≥ 6000 根）")
    job_id = _new_job("walkforward")
    _jobs[job_id]["source"] = source
    _jobs[job_id]["multi"] = multi

    async def _work():
        cfg = _backtest_cfg(config.data(), payload.get("overrides") or {})
        strategy = str(payload.get("strategy") or "composite")
        if mode == "fixed":
            result = await asyncio.to_thread(
                walk_forward_fixed, rows, cfg, strategy,
                None,
                int(payload.get("warmup_bars") or 250),
                float(payload.get("initial_equity") or 10000),
                interval,
                _job_progress(job_id),
            )
        elif multi:
            result = await asyncio.to_thread(
                walk_forward_multi, rows, cfg, strategy,
                None,
                int(payload.get("warmup_bars") or 250),
                float(payload.get("initial_equity") or 10000),
                interval, int(payload.get("max_combos") or 96),
                _job_progress(job_id),
            )
        else:
            result = await asyncio.to_thread(
                walk_forward, rows, cfg, strategy,
                int(payload.get("train_bars") or 4000),
                int(payload.get("test_bars") or 800),
                int(payload.get("step_bars") or 800),
                int(payload.get("warmup_bars") or 250),
                float(payload.get("initial_equity") or 10000),
                interval, int(payload.get("max_combos") or 200),
                _job_progress(job_id),
            )
        result["source"] = source
        result["symbol"] = sym
        result["interval"] = interval
        return result

    asyncio.create_task(_run_job(job_id, _work))
    return {"ok": True, "job_id": job_id, "source": source, "bars": len(rows)}


@app.post("/api/montecarlo")
async def api_montecarlo(payload: dict[str, Any]) -> dict[str, Any]:
    if _validation_lock.locked():
        raise HTTPException(429, "已有验证任务在运行，请稍候")
    sym = str(payload.get("symbol") or config.data()["symbol"]).upper()
    interval = str(payload.get("interval") or "1h")
    limit = max(300, min(3000, int(payload.get("limit") or 800)))
    rows, source = _load_for_validation(sym, interval, limit)
    if len(rows) < 300:
        raise HTTPException(400, "历史数据不足")

    async def _work():
        cfg = _backtest_cfg(config.data(), payload.get("overrides") or {})
        warm = int(payload.get("warmup_bars") or 250)
        bt = await asyncio.to_thread(
            run_backtest, rows, cfg, str(payload.get("strategy") or "composite"),
            float(payload.get("initial_equity") or 10000), interval, None, True, warm,
        )
        if not bt.get("ok"):
            return bt
        mode = str(payload.get("mode") or "bootstrap")
        if mode not in ("bootstrap", "candles"):
            raise HTTPException(400, "模式只能是 bootstrap 或 candles")
        bt = await asyncio.to_thread(
            run_backtest, rows, cfg, str(payload.get("strategy") or "composite"),
            float(payload.get("initial_equity") or 10000), interval, None, True, warm,
        )
        if not bt.get("ok"):
            return bt
        mc = await asyncio.to_thread(
            monte_carlo, bt["trades"], bt["equity_curve"],
            rows, cfg, str(payload.get("strategy") or "composite"), interval,
            int(payload.get("runs") or 200), mode,
            float(payload.get("initial_equity") or 10000), warm,
            _job_progress(job_id),
        )
        mc["source"] = source
        mc["symbol"] = sym
        mc["interval"] = interval
        return mc

    job_id = _new_job("montecarlo")
    asyncio.create_task(_run_job(job_id, _work))
    return {"ok": True, "job_id": job_id, "source": source}


@app.get("/api/job/{job_id}")
async def api_job_status(job_id: str) -> dict[str, Any]:
    job = _jobs.get(job_id)
    if not job:
        raise HTTPException(404, "任务不存在")
    return dict(job)


@app.post("/api/sensitivity")
async def api_sensitivity(payload: dict[str, Any]) -> dict[str, Any]:
    sym = str(payload.get("symbol") or config.data()["symbol"]).upper()
    interval = str(payload.get("interval") or "1h")
    limit = max(300, min(3000, int(payload.get("limit") or 800)))
    rows, source = _load_for_validation(sym, interval, limit)
    if len(rows) < 300:
        raise HTTPException(400, "历史数据不足")
    cfg = _backtest_cfg(config.data(), payload.get("overrides") or {})
    result = await asyncio.to_thread(
        sensitivity, rows, cfg, str(payload.get("strategy") or "composite"),
        str(payload.get("param") or "threshold"),
        float(payload.get("initial_equity") or 10000), interval,
        int(payload.get("warmup_bars") or 250),
    )
    result["source"] = source
    return result


@app.post("/api/live/preview")
async def api_live_preview(payload: dict[str, Any]) -> dict[str, Any]:
    cfg = config.data()
    qty = float(payload.get("qty") or 0.01)
    # 参考价仅用于展示名义价值，不参与下单
    cfg["__price"] = market.last_price
    live.cfg = cfg
    return await live.preview(str(payload.get("side") or "LONG"), qty,
                              float(payload.get("stop") or 0), float(payload.get("tp") or 0))


@app.post("/api/live/open")
async def api_live_open(payload: dict[str, Any]) -> dict[str, Any]:
    if not payload.get("confirm"):
        raise HTTPException(400, "实盘下单需要 confirm=true 二次确认")
    try:
        res = await live.open(
            str(payload.get("side") or "LONG"),
            float(payload.get("qty") or 0),
            float(payload.get("stop") or 0),
            float(payload.get("tp") or 0),
        )
        paper.add_alert("risk", "live", f"实盘开仓已提交：{payload.get('side')} {payload.get('qty')} ETH")
        return {"ok": True, "result": res}
    except (LiveError, GateError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/live/close")
async def api_live_close(payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    try:
        res = await live.close()
        paper.add_alert("risk", "live", "实盘平仓已提交")
        return {"ok": True, "result": res}
    except (LiveError, GateError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket) -> None:
    await websocket.accept()

    async def sender() -> None:
        while True:
            try:
                await websocket.send_json(engine.snapshot())
            except (WebSocketDisconnect, RuntimeError):
                return
            await asyncio.sleep(1.0)

    send_task = asyncio.create_task(sender())
    try:
        while True:
            raw = await websocket.receive_text()
            if raw == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        pass
    finally:
        send_task.cancel()


@app.get("/api/showcase/series")
async def showcase_series(interval: str = "1h", limit: int = 96) -> dict[str, Any]:
    """设计演示页的轻量走势数据。

    只读取内存中的 K 线，不切换 engine/market 的活动周期，也不触发网络请求。
    数据不足时返回空数组，由前端显示占位符，而不是伪造曲线。
    """
    if interval not in INTERVALS:
        raise HTTPException(400, f"不支持的周期 {interval}")
    limit = max(2, min(400, int(limit)))
    rows = market.all_candles(interval)[-limit:]
    return {
        "interval": interval,
        "symbol": market.symbol,
        "price": market.last_price,
        "points": [round(float(c["c"]), 2) for c in rows if c.get("c") is not None],
    }


@app.exception_handler(PaperError)
async def paper_error_handler(_request, exc: PaperError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.get("/")
async def index() -> Any:
    idx = WEB_DIR / "index.html"
    if not idx.exists():
        return JSONResponse({"error": "前端文件缺失"}, status_code=500)
    return FileResponse(str(idx))


@app.get("/showcase")
async def showcase() -> Any:
    """Apple 设计语言演示页（纯静态，无服务端状态）。"""
    page = WEB_DIR / "showcase.html"
    if not page.exists():
        return JSONResponse({"error": "showcase 文件缺失"}, status_code=500)
    return FileResponse(str(page))


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("server.main:app", host="127.0.0.1", port=8787, reload=False)