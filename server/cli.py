"""Futures Exchange CLI：面向人和模型的统一命令行入口。

设计原则：
- 薄客户端：所有业务逻辑仍由 FastAPI 提供，CLI 不复制策略/回测逻辑。
- 机器优先：`--json` 输出稳定 envelope；非 TTY 默认也是 JSON。
- 可发现：`commands` / `describe` / `schema` 提供命令目录。
- 安全：写操作要求 `--yes`，实盘还要求 `--confirm-live`；支持 `--dry-run`。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import httpx

DEFAULT_BASE_URL = os.environ.get("FXE_BASE_URL", "http://127.0.0.1:8787")
DEFAULT_TIMEOUT = float(os.environ.get("FXE_TIMEOUT", "30"))
ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = ROOT / "data" / "app.log"
INTERVALS = ["1m", "5m", "15m", "30m", "1h", "4h", "8h", "1d"]


class CliError(Exception):
    def __init__(self, code: str, message: str, hint: str = "", exit_code: int = 5):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.exit_code = exit_code


def _cmd(name: str, summary: str, *, read_only: bool = True, danger: bool = False,
         params: str = "", examples: Optional[list[str]] = None) -> dict[str, Any]:
    return {
        "name": name,
        "summary": summary,
        "read_only": read_only,
        "danger": danger,
        "params": params,
        "examples": examples or [],
    }


COMMANDS: list[dict[str, Any]] = [
    _cmd("health", "检查服务、行情 WS 和最新价格", examples=["fxe health --json"]),
    _cmd("doctor", "一次检查服务、配置、行情和通知状态", examples=["fxe doctor --json"]),
    _cmd("commands", "列出所有 CLI 命令", examples=["fxe commands --json"]),
    _cmd("describe", "查看一个命令的说明和示例", params="<command>", examples=["fxe describe backtest.run --json"]),
    _cmd("schema", "输出面向模型的命令目录", examples=["fxe schema --json"]),
    _cmd("config.get", "读取配置（敏感字段自动脱敏）", examples=["fxe config get --json"]),
    _cmd("config.set", "更新配置，支持 --file 或 --stdin", read_only=False,
         params="--file <json> | --stdin", examples=['echo \'{"engine":{"threshold":40}}\' | fxe config set --stdin --yes --json']),
    _cmd("symbols.list", "列出 Gate USDT 永续合约", params="--category --search --sort --limit",
         examples=["fxe symbols list --category hot --limit 10 --json"]),
    _cmd("symbols.switch", "切换当前交易合约", read_only=False, params="<symbol> --yes",
         examples=["fxe symbols switch BTC_USDT --yes --json"]),
    _cmd("analysis", "读取 K 线、指标和当前信号摘要", params="--interval --limit --full",
         examples=["fxe analysis --interval 4h --limit 400 --json"]),
    _cmd("signal.current", "读取当前推荐信号", examples=["fxe signal current --json"]),
    _cmd("signal.history", "读取最近推荐信号", params="--limit", examples=["fxe signal history --limit 20 --json"]),
    _cmd("account.summary", "读取模拟账户摘要", examples=["fxe account summary --json"]),
    _cmd("account.positions", "读取当前持仓", examples=["fxe account positions --json"]),
    _cmd("account.fills", "读取最近成交", examples=["fxe account fills --json"]),
    _cmd("alerts.list", "读取告警", params="--limit --since-id", examples=["fxe alerts list --limit 20 --json"]),
    _cmd("alerts.ack", "将告警标记为已读", read_only=False, params="--yes", examples=["fxe alerts ack --yes --json"]),
    _cmd("paper.open", "模拟盘开仓", read_only=False, params="--side --risk-pct --stop --tp --yes",
         examples=["fxe paper open --side LONG --risk-pct 1 --stop 1500 --yes --json"]),
    _cmd("paper.close", "模拟盘平仓", read_only=False, params="--id --price --reason --yes",
         examples=["fxe paper close --yes --json"]),
    _cmd("paper.reset", "重置模拟账本", read_only=False, danger=True, params="--balance --yes",
         examples=["fxe paper reset --yes --json"]),
    _cmd("backtest.run", "运行回测", params="--interval --limit --strategy --threshold --overrides",
         examples=["fxe backtest run --interval 4h --limit 1500 --json"]),
    _cmd("optimize.run", "运行参数寻优", params="--interval --limit --objective --overrides",
         examples=["fxe optimize run --interval 4h --limit 1500 --json"]),
    _cmd("history.status", "查看本地历史缓存状态", examples=["fxe history status --json"]),
    _cmd("history.sync", "同步历史 K 线（后台任务）", read_only=False, params="--interval --bars --wait --yes",
         examples=["fxe history sync --interval 4h --bars 6000 --yes --wait --json"]),
    _cmd("validate.walkforward", "滚动样本外验证（后台任务）", params="--interval --mode --wait",
         examples=["fxe validate walkforward --interval 4h --wait --json"]),
    _cmd("validate.montecarlo", "蒙特卡洛验证（后台任务）", params="--interval --mode --runs --wait",
         examples=["fxe validate montecarlo --interval 4h --runs 200 --wait --json"]),
    _cmd("validate.sensitivity", "参数敏感性扫描", params="--interval --param --wait",
         examples=["fxe validate sensitivity --interval 4h --param threshold --json"]),
    _cmd("job.get", "读取后台任务状态", params="<job_id>", examples=["fxe job get <job_id> --json"]),
    _cmd("job.wait", "等待后台任务完成", params="<job_id>", examples=["fxe job wait <job_id> --json"]),
    _cmd("notify.status", "查看 Server酱和邮件通知状态", examples=["fxe notify status --json"]),
    _cmd("notify.test_email", "发送邮件通知测试", read_only=False, params="--yes", examples=["fxe notify test-email --yes --json"]),
    _cmd("notify.test_serverchan", "发送 Server酱测试", read_only=False, params="--yes", examples=["fxe notify test-serverchan --yes --json"]),
    _cmd("live.preview", "实盘下单预检（不发送）", params="--side --qty --stop --tp",
         examples=["fxe live preview --side LONG --qty 0.01 --stop 1500 --json"]),
    _cmd("live.open", "实盘开仓（必须显式确认）", read_only=False, danger=True,
         params="--side --qty --stop --tp --confirm-live --yes",
         examples=["fxe live open --side LONG --qty 0.01 --stop 1500 --confirm-live --yes --json"]),
    _cmd("live.close", "实盘平仓（必须显式确认）", read_only=False, danger=True,
         params="--confirm-live --yes", examples=["fxe live close --confirm-live --yes --json"]),
    _cmd("news.list", "读取资讯雷达新闻", params="--limit --category --min-impact",
         examples=["fxe news list --limit 20 --json"]),
    _cmd("news.status", "查看资讯源健康状态", examples=["fxe news status --json"]),
    _cmd("news.refresh", "立即刷新资讯源", examples=["fxe news refresh --json"]),
    _cmd("news.translate", "批量翻译资讯标题和摘要", params="--ids id1,id2",
         examples=["fxe news translate --ids id1,id2 --json"]),
    _cmd("logs.tail", "读取本地 app.log 尾部", params="--lines", examples=["fxe logs tail --lines 100 --json"]),
    _cmd("serve", "启动本地 FastAPI 服务", params="--host --port --reload", examples=["fxe serve"]),
]

COMMAND_MAP = {c["name"]: c for c in COMMANDS}


# --------------------------------------------------------------------------- #
# HTTP client
# --------------------------------------------------------------------------- #
class ApiClient:
    def __init__(self, args: argparse.Namespace):
        self.base_url = str(args.base_url).rstrip("/")
        self.timeout = float(args.timeout)
        self.dry_run = bool(args.dry_run)

    async def request(self, method: str, path: str, params: Optional[dict[str, Any]] = None,
                      body: Optional[dict[str, Any]] = None) -> Any:
        method = method.upper()
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        if self.dry_run and method != "GET":
            return {
                "dry_run": True,
                "request": {"method": method, "path": path, "params": clean_params, "body": body},
            }
        try:
            async with httpx.AsyncClient(timeout=self.timeout, trust_env=False) as client:
                resp = await client.request(method, self.base_url + path, params=clean_params, json=body)
        except httpx.ConnectError as exc:
            raise CliError("SERVER_UNAVAILABLE", f"无法连接 {self.base_url}",
                           "先运行 `fxe serve`，或检查 --base-url", 3) from exc
        except httpx.TimeoutException as exc:
            raise CliError("TIMEOUT", f"请求超时：{method} {path}", "增大 --timeout 或检查服务", 3) from exc
        except httpx.HTTPError as exc:
            raise CliError("HTTP_ERROR", str(exc), "", 5) from exc

        try:
            data = resp.json()
        except ValueError:
            data = {"raw": resp.text[:1000]}
        if resp.status_code >= 400:
            detail = ""
            if isinstance(data, dict):
                detail = str(data.get("detail") or data.get("error") or data)
            else:
                detail = str(data)
            raise CliError(f"HTTP_{resp.status_code}", detail[:500], "", 5)
        return data


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _command_name(args: argparse.Namespace) -> str:
    parts = [str(getattr(args, "group", "") or "")]
    action = getattr(args, "action", None)
    if action:
        parts.append(str(action))
    return ".".join(x for x in parts if x).replace("-", "_")


def _json_mode(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "as_json", False) or not sys.stdout.isatty())


def _meta(args: argparse.Namespace, started: float) -> dict[str, Any]:
    return {
        "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
        "duration_ms": round((time.perf_counter() - started) * 1000.0, 1),
        "base_url": getattr(args, "base_url", DEFAULT_BASE_URL),
    }


def _select_path(data: Any, path: str) -> Any:
    tokens = re.findall(r"[^.\[\]]+|\[\d+\]", path)

    def walk(cur: Any, index: int) -> Any:
        if index >= len(tokens):
            return cur
        token = tokens[index]
        if isinstance(cur, list):
            if token.startswith("["):
                try:
                    return walk(cur[int(token[1:-1])], index + 1)
                except IndexError:
                    return None
            return [walk(item, index) for item in cur]
        if isinstance(cur, dict):
            return walk(cur.get(token), index + 1)
        return None

    return walk(data, 0)


def _apply_select(data: Any, select: str) -> Any:
    paths = [x.strip() for x in str(select or "").split(",") if x.strip()]
    if not paths:
        return data
    out = {}
    for path in paths:
        lookup = path[5:] if path.startswith("data.") else path
        out[path] = _select_path(data, lookup)
    return out


def _emit(command: str, data: Any, args: argparse.Namespace, started: float, human: Optional[str] = None) -> None:
    data = _apply_select(data, getattr(args, "select", ""))
    if _json_mode(args):
        out = {"ok": True, "command": command, "data": data, "meta": _meta(args, started)}
        if getattr(args, "compact", False):
            print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
        else:
            print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(human if human else json.dumps(data, ensure_ascii=False, indent=2))


def _emit_error(command: str, args: argparse.Namespace, exc: CliError, started: float) -> None:
    if _json_mode(args):
        out = {
            "ok": False,
            "command": command,
            "error": {"code": exc.code, "message": exc.message, "hint": exc.hint},
            "meta": _meta(args, started),
        }
        if getattr(args, "compact", False):
            print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
        else:
            print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(f"错误 [{exc.code}] {exc.message}", file=sys.stderr)
        if exc.hint:
            print(f"提示：{exc.hint}", file=sys.stderr)


def _require_yes(args: argparse.Namespace, action: str) -> None:
    if getattr(args, "dry_run", False):
        return
    if not getattr(args, "yes", False):
        raise CliError("CONFIRMATION_REQUIRED", f"{action} 需要显式确认", "加上 --yes；先看请求可加 --dry-run", 10)


def _require_live(args: argparse.Namespace, action: str) -> None:
    if getattr(args, "dry_run", False):
        return
    if not getattr(args, "confirm_live", False):
        raise CliError("LIVE_CONFIRMATION_REQUIRED", f"{action} 需要实盘确认", "加上 --confirm-live", 10)
    if not getattr(args, "yes", False):
        raise CliError("CONFIRMATION_REQUIRED", f"{action} 需要再次确认", "同时加上 --yes", 10)


def _read_json_input(args: argparse.Namespace) -> dict[str, Any]:
    if getattr(args, "file", None):
        raw = Path(args.file).read_text(encoding="utf-8")
    elif getattr(args, "stdin", False):
        raw = sys.stdin.read()
    else:
        raise CliError("INPUT_REQUIRED", "需要 JSON 输入", "使用 --file <path> 或 --stdin", 2)
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CliError("INVALID_JSON", f"JSON 解析失败：{exc}", "", 2) from exc
    if not isinstance(value, dict):
        raise CliError("INVALID_JSON", "配置必须是 JSON 对象", "", 2)
    return value


def _overrides(args: argparse.Namespace) -> dict[str, Any]:
    raw = getattr(args, "overrides", None)
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CliError("INVALID_JSON", f"--overrides 不是合法 JSON：{exc}", "", 2) from exc
    if not isinstance(value, dict):
        raise CliError("INVALID_JSON", "--overrides 必须是 JSON 对象", "", 2)
    return value


async def _wait_job(client: ApiClient, job_id: str, timeout: float, interval: float) -> dict[str, Any]:
    deadline = time.monotonic() + max(1.0, timeout)
    while True:
        job = await client.request("GET", f"/api/job/{job_id}")
        if job.get("status") in ("done", "error"):
            return job
        if time.monotonic() >= deadline:
            raise CliError("JOB_TIMEOUT", f"任务 {job_id} 等待超时", "增大 --wait-timeout 或稍后用 job get", 5)
        await asyncio.sleep(max(0.2, interval))


def _pretty(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def _human_health(data: dict[str, Any]) -> str:
    return f"服务正常 · WS={'已连接' if data.get('ws') else '重连中'} · 价格={data.get('price', 0):,.2f} · {data.get('symbol', '')}"


def _human_doctor(data: dict[str, Any]) -> str:
    lines = [f"总体：{'OK' if data.get('ok') else '需检查'}"]
    for c in data.get("checks", []):
        lines.append(f"- {c.get('name')}: {'OK' if c.get('ok') else 'WARN'} · {c.get('detail', '')}")
    return "\n".join(lines)


def _human_signal(data: Optional[dict[str, Any]]) -> str:
    if not data:
        return "暂无信号"
    return f"{data.get('side')} · 评分 {data.get('score', 0):+.1f} · 价格 {data.get('price', 0):,.2f} · {data.get('regime', {}).get('trend', '')}"


def _human_account(data: dict[str, Any]) -> str:
    p = data.get("paper") or {}
    return f"权益 {p.get('equity', 0):,.2f} · 余额 {p.get('balance', 0):,.2f} · 日盈亏 {p.get('daily_pnl', 0):+,.2f} · 持仓 {len(p.get('positions', []))}"


def _human_backtest(data: dict[str, Any]) -> str:
    m = data.get("metrics") or {}
    return (
        f"收益 {m.get('total_return_pct', 0):+.2f}% · 回撤 {m.get('max_drawdown_pct', 0):.2f}% · "
        f"交易 {m.get('trades', 0)} · 胜率 {m.get('win_rate_pct', 0):.1f}% · PF {m.get('profit_factor', 0)}"
    )


def _human_notify(data: dict[str, Any]) -> str:
    e = data.get("email") or {}
    return f"Server酱={'已启用' if data.get('enabled') else '关闭'} · 邮件={'已启用' if e.get('enabled') else '关闭'} · 收件人={e.get('to') or '-'}"


def _human_commands(data: dict[str, Any]) -> str:
    return "\n".join(f"{c['name']:<26} {c['summary']}" for c in data.get("commands", []))


# --------------------------------------------------------------------------- #
# Command handlers
# --------------------------------------------------------------------------- #
async def _cmd_commands(args: argparse.Namespace) -> tuple[str, Any, str]:
    return "commands", {"commands": COMMANDS, "count": len(COMMANDS)}, _human_commands({"commands": COMMANDS})


async def _cmd_describe(args: argparse.Namespace) -> tuple[str, Any, str]:
    name = str(args.command).replace(" ", ".").replace("-", "_").strip()
    item = COMMAND_MAP.get(name)
    if item is None:
        matches = [c for c in COMMANDS if c["name"].startswith(name)]
        if len(matches) == 1:
            item = matches[0]
    if item is None:
        raise CliError("COMMAND_NOT_FOUND", f"未知命令：{name}", "先运行 `fxe commands --json`", 2)
    return "describe", item, _pretty(item)


async def _cmd_schema(args: argparse.Namespace) -> tuple[str, Any, str]:
    data = {
        "name": "fxe",
        "version": "1.1.0",
        "base_url_env": "FXE_BASE_URL",
        "global_options": ["--base-url", "--timeout", "--json", "--compact", "--select", "--dry-run", "--yes", "--wait"],
        "commands": COMMANDS,
    }
    return "schema", data, _pretty(data)


async def _cmd_health(args: argparse.Namespace) -> tuple[str, Any, str]:
    data = await ApiClient(args).request("GET", "/api/health")
    return "health", data, _human_health(data)


async def _cmd_doctor(args: argparse.Namespace) -> tuple[str, Any, str]:
    client = ApiClient(args)
    checks: list[dict[str, Any]] = []
    health = await client.request("GET", "/api/health")
    checks.append({"name": "api", "ok": bool(health.get("ok")), "detail": client.base_url})
    checks.append({"name": "market_ws", "ok": bool(health.get("ws")),
                   "detail": "行情实时" if health.get("ws") else "行情重连中，REST 兜底"})
    cfg_resp = await client.request("GET", "/api/config")
    cfg = cfg_resp.get("config") or {}
    checks.append({"name": "config", "ok": True,
                   "detail": f"{cfg.get('symbol')} / {cfg.get('engine', {}).get('interval')}"})
    notify = await client.request("GET", "/api/notify/status")
    email = notify.get("email") or {}
    checks.append({"name": "email", "ok": bool(email.get("configured")), "detail": email.get("to") or "未配置"})
    data = {"ok": bool(health.get("ok")), "base_url": client.base_url, "checks": checks,
            "health": health, "config": cfg, "notify": notify}
    return "doctor", data, _human_doctor(data)


async def _cmd_config_get(args: argparse.Namespace) -> tuple[str, Any, str]:
    data = await ApiClient(args).request("GET", "/api/config")
    return "config.get", data, _pretty(data)


async def _cmd_config_set(args: argparse.Namespace) -> tuple[str, Any, str]:
    _require_yes(args, "更新配置")
    body = _read_json_input(args)
    data = await ApiClient(args).request("PUT", "/api/config", body=body)
    return "config.set", data, _pretty(data)


async def _cmd_symbols_list(args: argparse.Namespace) -> tuple[str, Any, str]:
    resp = await ApiClient(args).request("GET", "/api/symbols")
    items = list(resp.get("symbols") or [])
    category = str(args.category or "all").lower()
    if category not in ("all", "", "hot"):
        items = [x for x in items if str(x.get("category")) == category]
    search = str(args.search or "").strip().upper()
    if search:
        items = [x for x in items if search in str(x.get("symbol", "")).upper()]
    sort = str(args.sort or "vol")
    if sort == "gain":
        items.sort(key=lambda x: float(x.get("change_pct") or 0), reverse=True)
    elif sort == "loss":
        items.sort(key=lambda x: float(x.get("change_pct") or 0))
    elif sort == "name":
        items.sort(key=lambda x: str(x.get("symbol") or ""))
    else:
        items.sort(key=lambda x: float(x.get("volume") or 0), reverse=True)
    items = items[: max(1, int(args.limit))]
    data = {"current": resp.get("current"), "count": len(items), "symbols": items}
    human = "\n".join(f"{x.get('symbol'):<18} {x.get('change_pct', 0):>8.2f}% {x.get('volume', 0):>14,.0f}" for x in items[:30])
    return "symbols.list", data, human


async def _cmd_symbols_switch(args: argparse.Namespace) -> tuple[str, Any, str]:
    _require_yes(args, "切换合约")
    data = await ApiClient(args).request("POST", "/api/symbol", body={"symbol": args.symbol.upper()})
    return "symbols.switch", data, _pretty(data)


async def _cmd_analysis(args: argparse.Namespace) -> tuple[str, Any, str]:
    resp = await ApiClient(args).request("GET", "/api/analysis", params={"interval": args.interval, "limit": args.limit})
    if not args.full:
        candles = resp.get("candles") or []
        resp = {
            "symbol": resp.get("symbol"), "interval": resp.get("interval"), "price": resp.get("price"),
            "forming": resp.get("forming"), "candle_count": len(candles),
            "last_candle": candles[-1] if candles else None,
            "signal": resp.get("signal"), "signal_closed": resp.get("signal_closed"),
            "params": resp.get("params"),
        }
    return "analysis", resp, _human_signal(resp.get("signal"))


async def _cmd_signal_current(args: argparse.Namespace) -> tuple[str, Any, str]:
    resp = await ApiClient(args).request("GET", "/api/signals")
    data = resp.get("signal")
    return "signal.current", data, _human_signal(data)


async def _cmd_signal_history(args: argparse.Namespace) -> tuple[str, Any, str]:
    resp = await ApiClient(args).request("GET", "/api/signals")
    data = (resp.get("history") or [])[: max(1, int(args.limit))]
    return "signal.history", data, _pretty(data)


async def _cmd_account(args: argparse.Namespace) -> tuple[str, Any, str]:
    resp = await ApiClient(args).request("GET", "/api/account")
    if args.action == "positions":
        data = (resp.get("paper") or {}).get("positions") or []
        return "account.positions", data, _pretty(data)
    if args.action == "fills":
        data = resp.get("fills") or []
        return "account.fills", data, _pretty(data)
    data = {"paper": resp.get("paper"), "stats": resp.get("stats"), "live": resp.get("live")}
    return "account.summary", data, _human_account(data)


async def _cmd_alerts(args: argparse.Namespace) -> tuple[str, Any, str]:
    client = ApiClient(args)
    if args.action == "ack":
        _require_yes(args, "标记告警已读")
        data = await client.request("POST", "/api/alerts/ack", body={})
        return "alerts.ack", data, _pretty(data)
    data = await client.request("GET", "/api/alerts", params={"limit": args.limit, "since_id": args.since_id})
    return "alerts.list", data, _pretty(data)


async def _cmd_paper(args: argparse.Namespace) -> tuple[str, Any, str]:
    client = ApiClient(args)
    if args.action == "open":
        _require_yes(args, "模拟盘开仓")
        body = {"side": args.side.upper(), "risk_pct": args.risk_pct, "qty": args.qty,
                "stop": args.stop, "tp": args.tp, "price": args.price}
        data = await client.request("POST", "/api/paper/order", body=body)
        return "paper.open", data, _pretty(data)
    if args.action == "close":
        _require_yes(args, "模拟盘平仓")
        body = {"id": args.id, "price": args.price, "reason": args.reason}
        data = await client.request("POST", "/api/paper/close", body=body)
        return "paper.close", data, _pretty(data)
    _require_yes(args, "重置模拟账本")
    data = await client.request("POST", "/api/paper/reset", body={"balance": args.balance})
    return "paper.reset", data, _pretty(data)


async def _cmd_backtest(args: argparse.Namespace) -> tuple[str, Any, str]:
    body = {"interval": args.interval, "limit": args.limit, "strategy": args.strategy,
            "initial_equity": args.initial_equity, "threshold": args.threshold,
            "warmup_bars": args.warmup_bars, "overrides": _overrides(args)}
    data = await ApiClient(args).request("POST", "/api/backtest", body=body)
    return "backtest.run", data, _human_backtest(data)


async def _cmd_optimize(args: argparse.Namespace) -> tuple[str, Any, str]:
    body = {"interval": args.interval, "limit": args.limit, "strategy": args.strategy,
            "initial_equity": args.initial_equity, "objective": args.objective,
            "min_trades": args.min_trades, "top_n": args.top_n, "overrides": _overrides(args)}
    data = await ApiClient(args).request("POST", "/api/optimize", body=body)
    return "optimize.run", data, _pretty(data)


async def _cmd_history(args: argparse.Namespace) -> tuple[str, Any, str]:
    client = ApiClient(args)
    if args.action == "status":
        data = await client.request("GET", "/api/history/status")
        return "history.status", data, _pretty(data)
    _require_yes(args, "同步历史数据")
    body = {"symbol": args.symbol, "interval": args.interval, "target_bars": args.bars}
    data = await client.request("POST", "/api/history/sync", body=body)
    if args.wait and data.get("job_id"):
        data = await _wait_job(client, data["job_id"], args.wait_timeout, args.poll_interval)
    return "history.sync", data, _pretty(data)


async def _cmd_validate(args: argparse.Namespace) -> tuple[str, Any, str]:
    client = ApiClient(args)
    common = {"symbol": args.symbol, "interval": args.interval, "strategy": args.strategy,
              "initial_equity": args.initial_equity, "warmup_bars": args.warmup_bars,
              "overrides": _overrides(args)}
    if args.action == "walkforward":
        body = {**common, "mode": args.mode, "multi": args.multi,
                "train_bars": args.train_bars, "test_bars": args.test_bars,
                "step_bars": args.step_bars, "max_combos": args.max_combos}
        path = "/api/walkforward"
    elif args.action == "montecarlo":
        body = {**common, "limit": args.limit, "mode": args.mode, "runs": args.runs}
        path = "/api/montecarlo"
    else:
        body = {**common, "limit": args.limit, "param": args.param}
        path = "/api/sensitivity"
    data = await client.request("POST", path, body=body)
    if args.wait and data.get("job_id"):
        data = await _wait_job(client, data["job_id"], args.wait_timeout, args.poll_interval)
    return f"validate.{args.action}", data, _pretty(data)


async def _cmd_job(args: argparse.Namespace) -> tuple[str, Any, str]:
    client = ApiClient(args)
    if args.action == "wait":
        data = await _wait_job(client, args.job_id, args.wait_timeout, args.poll_interval)
    else:
        data = await client.request("GET", f"/api/job/{args.job_id}")
    return f"job.{args.action}", data, _pretty(data)


async def _cmd_notify(args: argparse.Namespace) -> tuple[str, Any, str]:
    client = ApiClient(args)
    action = str(args.action).replace("-", "_")
    if action == "status":
        data = await client.request("GET", "/api/notify/status")
        return "notify.status", data, _human_notify(data)
    _require_yes(args, "发送通知测试")
    path = "/api/notify/email/test" if action == "test_email" else "/api/notify/test"
    data = await client.request("POST", path, body={})
    return f"notify.{action}", data, _pretty(data)


async def _cmd_live(args: argparse.Namespace) -> tuple[str, Any, str]:
    client = ApiClient(args)
    if args.action == "preview":
        body = {"side": args.side.upper(), "qty": args.qty, "stop": args.stop, "tp": args.tp}
        data = await client.request("POST", "/api/live/preview", body=body)
        return "live.preview", data, _pretty(data)
    _require_live(args, "实盘操作")
    if args.action == "open":
        body = {"side": args.side.upper(), "qty": args.qty, "stop": args.stop,
                "tp": args.tp, "confirm": True}
        data = await client.request("POST", "/api/live/open", body=body)
        return "live.open", data, _pretty(data)
    data = await client.request("POST", "/api/live/close", body={})
    return "live.close", data, _pretty(data)


async def _cmd_news(args: argparse.Namespace) -> tuple[str, Any, str]:
    client = ApiClient(args)
    if args.action == "status":
        data = await client.request("GET", "/api/news/status")
        return "news.status", data, _pretty(data)
    if args.action == "refresh":
        data = await client.request("POST", "/api/news/refresh", body={})
        return "news.refresh", data, _pretty(data)
    if args.action == "translate":
        ids = [x.strip() for x in str(args.ids or "").split(",") if x.strip()]
        data = await client.request("POST", "/api/news/translate", body={"ids": ids})
        return "news.translate", data, _pretty(data)
    data = await client.request("GET", "/api/news", params={
        "limit": args.limit, "category": args.category, "min_impact": args.min_impact,
    })
    return "news.list", data, _pretty(data)


async def _cmd_logs(args: argparse.Namespace) -> tuple[str, Any, str]:
    lines = max(1, int(args.lines))
    if not LOG_PATH.exists():
        raise CliError("LOG_NOT_FOUND", f"日志不存在：{LOG_PATH}", "先启动服务", 4)
    content = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
    data = {"path": str(LOG_PATH), "lines": content}
    return "logs.tail", data, "\n".join(content)


async def _dispatch(args: argparse.Namespace) -> tuple[str, Any, str]:
    group = args.group
    if group == "commands":
        return await _cmd_commands(args)
    if group == "describe":
        return await _cmd_describe(args)
    if group == "schema":
        return await _cmd_schema(args)
    if group == "health":
        return await _cmd_health(args)
    if group == "doctor":
        return await _cmd_doctor(args)
    if group == "config":
        return await (_cmd_config_get(args) if args.action == "get" else _cmd_config_set(args))
    if group == "symbols":
        return await (_cmd_symbols_list(args) if args.action == "list" else _cmd_symbols_switch(args))
    if group == "analysis":
        return await _cmd_analysis(args)
    if group == "signal":
        return await (_cmd_signal_current(args) if args.action == "current" else _cmd_signal_history(args))
    if group == "account":
        return await _cmd_account(args)
    if group == "alerts":
        return await _cmd_alerts(args)
    if group == "paper":
        return await _cmd_paper(args)
    if group == "backtest":
        return await _cmd_backtest(args)
    if group == "optimize":
        return await _cmd_optimize(args)
    if group == "history":
        return await _cmd_history(args)
    if group == "validate":
        return await _cmd_validate(args)
    if group == "job":
        return await _cmd_job(args)
    if group == "notify":
        return await _cmd_notify(args)
    if group == "live":
        return await _cmd_live(args)
    if group == "news":
        return await _cmd_news(args)
    if group == "logs":
        return await _cmd_logs(args)
    raise CliError("UNKNOWN_COMMAND", f"未知命令：{group}", "运行 `fxe commands`", 2)


# --------------------------------------------------------------------------- #
# Parser
# --------------------------------------------------------------------------- #
def _add_global_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="API 地址")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="HTTP 超时秒数")
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON envelope")
    parser.add_argument("--compact", action="store_true", help="紧凑 JSON")
    parser.add_argument("--select", default="", help="只输出 data 中指定字段，逗号分隔")
    parser.add_argument("--dry-run", action="store_true", help="写操作只展示请求，不执行")
    parser.add_argument("--yes", action="store_true", help="确认写操作")
    parser.add_argument("--wait", action="store_true", help="后台任务完成后返回结果")
    parser.add_argument("--wait-timeout", type=float, default=1800.0, help="等待后台任务超时秒数")
    parser.add_argument("--poll-interval", type=float, default=1.0, help="轮询后台任务间隔")


def _add_overrides(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--overrides", default="", help="回测/验证参数覆盖 JSON")


def _add_common_job_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--symbol", default=None, help="交易对，默认使用当前配置")
    parser.add_argument("--interval", default="4h", choices=INTERVALS)
    parser.add_argument("--strategy", default="composite")
    parser.add_argument("--initial-equity", type=float, default=10000.0)
    parser.add_argument("--warmup-bars", type=int, default=250)


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    _add_global_args(common)
    parser = argparse.ArgumentParser(prog="fxe", description="Futures Exchange 命令行工具", parents=[common])
    parser.add_argument("--version", action="version", version="fxe 1.1.0")
    sub = parser.add_subparsers(dest="group", required=True)

    for name, summary in (("health", "检查服务"), ("doctor", "环境诊断"),
                          ("commands", "命令目录"), ("schema", "机器可读目录")):
        p = sub.add_parser(name, help=summary, parents=[common])
        if name == "commands":
            p.set_defaults(handler=_cmd_commands)
        elif name == "schema":
            p.set_defaults(handler=_cmd_schema)
        elif name == "doctor":
            p.set_defaults(handler=_cmd_doctor)
        else:
            p.set_defaults(handler=_cmd_health)

    p = sub.add_parser("describe", help="命令说明", parents=[common])
    p.add_argument("command")

    config = sub.add_parser("config", help="配置", parents=[common])
    config_sub = config.add_subparsers(dest="action", required=True)
    config_sub.add_parser("get", help="读取配置", parents=[common])
    p = config_sub.add_parser("set", help="更新配置", parents=[common])
    p.add_argument("--file")
    p.add_argument("--stdin", action="store_true")

    symbols = sub.add_parser("symbols", help="合约", parents=[common])
    symbols_sub = symbols.add_subparsers(dest="action", required=True)
    p = symbols_sub.add_parser("list", help="合约列表", parents=[common])
    p.add_argument("--category", default="all")
    p.add_argument("--search", default="")
    p.add_argument("--sort", choices=["vol", "gain", "loss", "name"], default="vol")
    p.add_argument("--limit", type=int, default=50)
    p = symbols_sub.add_parser("switch", help="切换合约", parents=[common])
    p.add_argument("symbol")

    p = sub.add_parser("analysis", help="行情分析", parents=[common])
    p.add_argument("--interval", default="4h", choices=INTERVALS)
    p.add_argument("--limit", type=int, default=400)
    p.add_argument("--full", action="store_true", help="返回完整 K 线/指标数据")

    signal = sub.add_parser("signal", help="信号", parents=[common])
    signal_sub = signal.add_subparsers(dest="action", required=True)
    signal_sub.add_parser("current", help="当前信号", parents=[common])
    p = signal_sub.add_parser("history", help="历史信号", parents=[common])
    p.add_argument("--limit", type=int, default=20)

    account = sub.add_parser("account", help="账户", parents=[common])
    account_sub = account.add_subparsers(dest="action", required=True)
    for name in ("summary", "positions", "fills"):
        account_sub.add_parser(name, parents=[common])

    alerts = sub.add_parser("alerts", help="告警", parents=[common])
    alerts_sub = alerts.add_subparsers(dest="action", required=True)
    p = alerts_sub.add_parser("list", parents=[common])
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--since-id", type=int, default=0)
    alerts_sub.add_parser("ack", parents=[common])

    paper = sub.add_parser("paper", help="模拟盘", parents=[common])
    paper_sub = paper.add_subparsers(dest="action", required=True)
    p = paper_sub.add_parser("open", parents=[common])
    p.add_argument("--side", required=True, choices=["LONG", "SHORT"])
    p.add_argument("--risk-pct", type=float, default=None)
    p.add_argument("--qty", type=float, default=None)
    p.add_argument("--stop", type=float, default=None)
    p.add_argument("--tp", type=float, default=None)
    p.add_argument("--price", type=float, default=None)
    p = paper_sub.add_parser("close", parents=[common])
    p.add_argument("--id", type=int, default=None)
    p.add_argument("--price", type=float, default=None)
    p.add_argument("--reason", default="手动平仓")
    p = paper_sub.add_parser("reset", parents=[common])
    p.add_argument("--balance", type=float, default=None)


    p = sub.add_parser("backtest", help="回测", parents=[common])
    backtest_sub = p.add_subparsers(dest="action", required=True)
    p = backtest_sub.add_parser("run", parents=[common])
    _add_common_job_args(p)
    p.add_argument("--limit", type=int, default=1500)
    p.add_argument("--threshold", type=float, default=None)
    _add_overrides(p)

    p = sub.add_parser("optimize", help="寻优", parents=[common])
    optimize_sub = p.add_subparsers(dest="action", required=True)
    p = optimize_sub.add_parser("run", parents=[common])
    p.add_argument("--interval", default="4h", choices=INTERVALS)
    p.add_argument("--limit", type=int, default=1500)
    p.add_argument("--strategy", default="composite")
    p.add_argument("--initial-equity", type=float, default=10000.0)
    p.add_argument("--objective", choices=["calmar", "return", "profit_factor", "sharpe"], default="calmar")
    p.add_argument("--min-trades", type=int, default=6)
    p.add_argument("--top-n", type=int, default=8)
    _add_overrides(p)

    history = sub.add_parser("history", help="历史数据", parents=[common])
    history_sub = history.add_subparsers(dest="action", required=True)
    history_sub.add_parser("status", parents=[common])
    p = history_sub.add_parser("sync", parents=[common])
    p.add_argument("--symbol", default=None)
    p.add_argument("--interval", default="4h", choices=INTERVALS)
    p.add_argument("--bars", type=int, default=6000)

    validate = sub.add_parser("validate", help="验证", parents=[common])
    validate_sub = validate.add_subparsers(dest="action", required=True)
    p = validate_sub.add_parser("walkforward", parents=[common])
    _add_common_job_args(p)
    p.add_argument("--mode", choices=["fixed", "optimize"], default="fixed")
    p.add_argument("--multi", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--train-bars", type=int, default=4000)
    p.add_argument("--test-bars", type=int, default=800)
    p.add_argument("--step-bars", type=int, default=800)
    p.add_argument("--max-combos", type=int, default=96)
    _add_overrides(p)
    p = validate_sub.add_parser("montecarlo", parents=[common])
    _add_common_job_args(p)
    p.add_argument("--limit", type=int, default=800)
    p.add_argument("--mode", choices=["bootstrap", "candles"], default="bootstrap")
    p.add_argument("--runs", type=int, default=200)
    _add_overrides(p)
    p = validate_sub.add_parser("sensitivity", parents=[common])
    _add_common_job_args(p)
    p.add_argument("--limit", type=int, default=800)
    p.add_argument("--param", choices=["threshold", "stop_atr_mult", "tp_rr", "trailing_atr_mult"], default="threshold")
    _add_overrides(p)

    job = sub.add_parser("job", help="后台任务", parents=[common])
    job_sub = job.add_subparsers(dest="action", required=True)
    for name in ("get", "wait"):
        p = job_sub.add_parser(name, parents=[common])
        p.add_argument("job_id")

    notify = sub.add_parser("notify", help="通知", parents=[common])
    notify_sub = notify.add_subparsers(dest="action", required=True)
    notify_sub.add_parser("status", parents=[common])
    notify_sub.add_parser("test-email", parents=[common])
    notify_sub.add_parser("test-serverchan", parents=[common])

    live = sub.add_parser("live", help="实盘", parents=[common])
    live_sub = live.add_subparsers(dest="action", required=True)
    p = live_sub.add_parser("preview", parents=[common])
    p.add_argument("--side", required=True, choices=["LONG", "SHORT"])
    p.add_argument("--qty", type=float, default=0.01)
    p.add_argument("--stop", type=float, default=0.0)
    p.add_argument("--tp", type=float, default=0.0)
    p = live_sub.add_parser("open", parents=[common])
    p.add_argument("--side", required=True, choices=["LONG", "SHORT"])
    p.add_argument("--qty", type=float, required=True)
    p.add_argument("--stop", type=float, default=0.0)
    p.add_argument("--tp", type=float, default=0.0)
    p.add_argument("--confirm-live", action="store_true")
    p = live_sub.add_parser("close", parents=[common])
    p.add_argument("--confirm-live", action="store_true")

    news = sub.add_parser("news", help="资讯雷达", parents=[common])
    news_sub = news.add_subparsers(dest="action", required=True)
    p = news_sub.add_parser("list", parents=[common])
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--category", default="")
    p.add_argument("--min-impact", type=float, default=0.0)
    news_sub.add_parser("status", parents=[common])
    news_sub.add_parser("refresh", parents=[common])
    p = news_sub.add_parser("translate", parents=[common])
    p.add_argument("--ids", required=True, help="逗号分隔的资讯 ID")

    p = sub.add_parser("logs", help="日志", parents=[common])
    logs_sub = p.add_subparsers(dest="action", required=True)
    p = logs_sub.add_parser("tail", parents=[common])
    p.add_argument("--lines", type=int, default=100)

    p = sub.add_parser("serve", help="启动服务", parents=[common])
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8787)
    p.add_argument("--reload", action="store_true")

    return parser


def _serve(args: argparse.Namespace) -> int:
    import uvicorn
    if args.dry_run:
        print(json.dumps({"ok": True, "command": "serve",
                          "data": {"host": args.host, "port": args.port, "reload": args.reload}},
                         ensure_ascii=False, indent=2))
        return 0
    uvicorn.run("server.main:app", host=args.host, port=args.port, reload=args.reload)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    parser = build_parser()
    args = parser.parse_args(argv)
    command = _command_name(args)
    started = time.perf_counter()
    if args.group == "serve":
        try:
            return _serve(args)
        except KeyboardInterrupt:
            return 130
    try:
        command, data, human = asyncio.run(_dispatch(args))
        _emit(command, data, args, started, human)
        return 0
    except CliError as exc:
        _emit_error(command, args, exc, started)
        return exc.exit_code
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001
        err = CliError("INTERNAL_ERROR", str(exc), "设置 FXE_DEBUG=1 查看详细错误", 1)
        _emit_error(command, args, err, started)
        return err.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
