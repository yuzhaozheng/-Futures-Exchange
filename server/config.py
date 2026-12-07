"""配置管理：默认值 + 本地 JSON 持久化 + 深度合并 + 数值钳制。"""
from __future__ import annotations

import copy
import json
import os
import re
import threading
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "paper.db"

DEFAULTS: dict[str, Any] = {
    "symbol": "ETH_USDT",
    "settle": "usdt",
    # 引擎：监控哪个周期、是否启用、阈值
    "engine": {
        "enabled": True,
        "auto_trade": False,       # 是否让模拟盘按信号自动下单
        "interval": "4h",
        "threshold": 38.0,         # 综合分绝对值超过该值才给出方向
        "exit_threshold": 0.0,     # 已有方向退出的分数阈值（迟滞，避免阈值边缘抖动）
        "regime_filter": True,     # 按 ADX 区分趋势/震荡，动态调整子策略权重
        "trend_adx": 23.0,          # ADX >= 该值视为趋势模式
        "range_adx": 18.0,          # ADX <= 该值视为震荡模式
        "close_on_flat": False,    # 综合信号回到中性时是否平仓（频繁触发会增加交易成本）
        "cooldown_bars": 2,        # 同方向重复开仓冷却（K线根数）
        "min_score_flip": 12.0,    # 反向开仓需要的额外分差（不足则只平仓）
    },
    # 各子策略参数与权重（权重会自动归一化）
    "strategies": {
        "trend": {
            "enabled": True, "weight": 0.30,
            "fast": 20, "slow": 50, "trend_filter": 200, "adx_min": 18,
        },
        "macd": {
            "enabled": True, "weight": 0.20,
            "fast": 12, "slow": 26, "signal": 9,
        },
        "rsi": {
            "enabled": True, "weight": 0.20,
            "period": 14, "oversold": 30, "overbought": 70,
            "bb_period": 20, "bb_std": 2.0,
        },
        "breakout": {
            "enabled": True, "weight": 0.20,
            "lookback": 20, "vol_mult": 1.4,
        },
        "momentum": {
            "enabled": True, "weight": 0.10,
            "obv_period": 10, "roc_period": 10, "vol_period": 20,
        },
    },
    "risk": {
        "risk_per_trade_pct": 1.0,   # 单笔风险占权益百分比（决定仓位）
        "max_leverage": 3.0,         # 名义价值 / 权益 上限
        "stop_atr_mult": 2.0,        # 止损 = ATR * 倍数
        "tp_rr": 2.5,                # 止盈 = 止损距离 * 盈亏比
        "trailing_atr_mult": 0.0,    # >0 启用 ATR 移动止损
        "fee_rate": 0.0005,          # 单边手续费（taker 0.05%）
        "slippage_bps": 2.0,         # 滑点（基点）
        "max_daily_loss_pct": 6.0,   # 当日亏损达到该比例停止自动交易
    },
    "paper": {
        "initial_balance": 10000.0,
        "leverage": 3.0,
    },
    "live": {
        "enabled": False,
        "api_key": "",
        "api_secret": "",
        "leverage": 3,
        "max_contracts": 10,         # 单笔最大张数（1 张 = 0.01 ETH）
        "allow_no_stop": False,
    },
    "alerts": {
        "price_upper": 0.0,          # 0 表示关闭
        "price_lower": 0.0,
        "rsi_upper": 75.0,
        "rsi_lower": 25.0,
        "signal_alert": True,
        "sound": True,
    },
    "news": {
        "enabled": True,
        "refresh_sec": 300,
        "max_items": 120,
        "translate_enabled": True,
        "translate_provider": "libretranslate",
        "translate_url": "http://127.0.0.1:5000/translate",
        "translate_api_key": "",
        "translate_target": "zh-CN",
        "translate_max_items": 12,
    },
    # 通知：Server酱微信推送 + SMTP 邮件推荐变动通知
    "notify": {
        "enabled": False,
        "min_level": "signal",
        "sendkey": "",
        "email": {
            "enabled": False,
            "smtp_host": "smtp.qq.com",
            "smtp_port": 465,
            "security": "ssl",
            "username": "",
            "password": "",
            "from": "",
            "to": "",
            "action_reminders": True,  # 动能减弱、止损止盈、风控等操作提醒
        },
    },
}


def _merge(base: Any, override: Any) -> Any:
    if isinstance(base, dict) and isinstance(override, dict):
        out = copy.deepcopy(base)
        for k, v in override.items():
            if k in out:
                out[k] = _merge(out[k], v)
            else:
                out[k] = copy.deepcopy(v)
        return out
    return copy.deepcopy(override)


def _num(value: Any, lo: float, hi: float, default: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if v != v:  # NaN
        return default
    return max(lo, min(hi, v))


def sanitize(cfg: dict[str, Any]) -> dict[str, Any]:
    """把外部传入的配置钳制到安全范围，防止前端误填。"""
    cfg = _merge(DEFAULTS, cfg or {})

    sym = str(cfg.get("symbol") or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{2,20}_USDT", sym):
        sym = "ETH_USDT"
    cfg["symbol"] = sym

    eng = cfg["engine"]
    eng["enabled"] = bool(eng.get("enabled", True))
    eng["auto_trade"] = bool(eng.get("auto_trade", False))
    if eng.get("interval") not in ("1m", "5m", "15m", "30m", "1h", "4h", "8h", "1d"):
        eng["interval"] = "5m"
    eng["threshold"] = _num(eng.get("threshold"), 5.0, 95.0, 38.0)
    eng["exit_threshold"] = _num(eng.get("exit_threshold"), 0.0, 95.0, 0.0)
    if eng["exit_threshold"] >= eng["threshold"]:
        eng["exit_threshold"] = round(eng["threshold"] * 0.6, 1)
    eng["regime_filter"] = bool(eng.get("regime_filter", True))
    eng["trend_adx"] = _num(eng.get("trend_adx"), 15.0, 50.0, 23.0)
    eng["range_adx"] = _num(eng.get("range_adx"), 5.0, 45.0, 18.0)
    if eng["range_adx"] >= eng["trend_adx"]:
        eng["trend_adx"], eng["range_adx"] = 23.0, 18.0
    eng["cooldown_bars"] = int(_num(eng.get("cooldown_bars"), 0, 50, 2))
    eng["min_score_flip"] = _num(eng.get("min_score_flip"), 0.0, 60.0, 12.0)
    eng["close_on_flat"] = bool(eng.get("close_on_flat", True))

    for key, params in cfg["strategies"].items():
        params["enabled"] = bool(params.get("enabled", True))
        params["weight"] = _num(params.get("weight"), 0.0, 1.0, 0.2)
        if key == "trend":
            params["fast"] = int(_num(params.get("fast"), 2, 200, 20))
            params["slow"] = int(_num(params.get("slow"), 3, 400, 50))
            if params["fast"] >= params["slow"]:
                params["fast"], params["slow"] = 20, 50
            params["trend_filter"] = int(_num(params.get("trend_filter"), 20, 500, 200))
            params["adx_min"] = _num(params.get("adx_min"), 5, 50, 18)
        elif key == "macd":
            params["fast"] = int(_num(params.get("fast"), 2, 100, 12))
            params["slow"] = int(_num(params.get("slow"), 3, 200, 26))
            if params["fast"] >= params["slow"]:
                params["fast"], params["slow"] = 12, 26
            params["signal"] = int(_num(params.get("signal"), 2, 50, 9))
        elif key == "rsi":
            params["period"] = int(_num(params.get("period"), 2, 100, 14))
            params["oversold"] = _num(params.get("oversold"), 5, 45, 30)
            params["overbought"] = _num(params.get("overbought"), 55, 95, 70)
            params["bb_period"] = int(_num(params.get("bb_period"), 5, 100, 20))
            params["bb_std"] = _num(params.get("bb_std"), 1.0, 4.0, 2.0)
        elif key == "breakout":
            params["lookback"] = int(_num(params.get("lookback"), 3, 200, 20))
            params["vol_mult"] = _num(params.get("vol_mult"), 0.5, 5.0, 1.4)
        elif key == "momentum":
            params["obv_period"] = int(_num(params.get("obv_period"), 2, 100, 10))
            params["roc_period"] = int(_num(params.get("roc_period"), 2, 100, 10))
            params["vol_period"] = int(_num(params.get("vol_period"), 2, 200, 20))

    risk = cfg["risk"]
    risk["risk_per_trade_pct"] = _num(risk.get("risk_per_trade_pct"), 0.1, 10.0, 1.0)
    risk["max_leverage"] = _num(risk.get("max_leverage"), 1.0, 20.0, 3.0)
    risk["stop_atr_mult"] = _num(risk.get("stop_atr_mult"), 0.3, 10.0, 2.0)
    risk["tp_rr"] = _num(risk.get("tp_rr"), 0.3, 10.0, 2.0)
    risk["trailing_atr_mult"] = _num(risk.get("trailing_atr_mult"), 0.0, 10.0, 0.0)
    risk["fee_rate"] = _num(risk.get("fee_rate"), 0.0, 0.01, 0.0005)
    risk["slippage_bps"] = _num(risk.get("slippage_bps"), 0.0, 50.0, 2.0)
    risk["max_daily_loss_pct"] = _num(risk.get("max_daily_loss_pct"), 1.0, 100.0, 6.0)

    cfg["paper"]["initial_balance"] = _num(cfg["paper"].get("initial_balance"), 100.0, 1e9, 10000.0)
    cfg["paper"]["leverage"] = _num(cfg["paper"].get("leverage"), 1.0, 20.0, 3.0)

    live = cfg["live"]
    live["enabled"] = bool(live.get("enabled", False))
    live["leverage"] = int(_num(live.get("leverage"), 1, 20, 3))
    live["max_contracts"] = int(_num(live.get("max_contracts"), 1, 100000, 10))
    live["allow_no_stop"] = bool(live.get("allow_no_stop", False))

    alerts = cfg["alerts"]
    alerts["price_upper"] = _num(alerts.get("price_upper"), 0.0, 1e9, 0.0)
    alerts["price_lower"] = _num(alerts.get("price_lower"), 0.0, 1e9, 0.0)
    alerts["rsi_upper"] = _num(alerts.get("rsi_upper"), 50.0, 99.0, 75.0)
    alerts["rsi_lower"] = _num(alerts.get("rsi_lower"), 1.0, 50.0, 25.0)
    alerts["signal_alert"] = bool(alerts.get("signal_alert", True))
    alerts["sound"] = bool(alerts.get("sound", True))

    news = cfg["news"]
    news["enabled"] = bool(news.get("enabled", True))
    news["refresh_sec"] = int(_num(news.get("refresh_sec"), 60, 3600, 300))
    news["max_items"] = int(_num(news.get("max_items"), 20, 500, 120))
    news["translate_enabled"] = bool(news.get("translate_enabled", True))
    provider = str(news.get("translate_provider") or "libretranslate").lower()
    news["translate_provider"] = provider if provider in ("libretranslate", "argos", "bing", "google") else "libretranslate"
    url = str(news.get("translate_url") or "http://127.0.0.1:5000/translate").strip()
    news["translate_url"] = url[:500] if url.startswith(("http://", "https://")) else "http://127.0.0.1:5000/translate"
    news["translate_api_key"] = str(news.get("translate_api_key") or "").strip()[:256]
    target = str(news.get("translate_target") or "zh-CN").strip()
    news["translate_target"] = target[:16] if target else "zh-CN"
    news["translate_max_items"] = int(_num(news.get("translate_max_items"), 5, 60, 12))

    nt = cfg["notify"]
    nt["enabled"] = bool(nt.get("enabled", False))
    nt["min_level"] = nt.get("min_level") if nt.get("min_level") in ("info", "signal", "warn", "risk") else "signal"
    key = str(nt.get("sendkey") or "").strip()
    nt["sendkey"] = key if re.fullmatch(r"SCT[A-Za-z0-9]{8,64}", key) else ""

    email = nt.setdefault("email", {})
    email["enabled"] = bool(email.get("enabled", False))
    host = str(email.get("smtp_host") or "smtp.qq.com").strip()
    email["smtp_host"] = host[:255] if host else "smtp.qq.com"
    email["smtp_port"] = int(_num(email.get("smtp_port"), 1, 65535, 465))
    security = str(email.get("security") or "ssl").lower()
    email["security"] = security if security in ("ssl", "starttls", "none") else "ssl"
    username = str(email.get("username") or "").strip()
    email["username"] = username[:255]
    email["password"] = str(email.get("password") or "").strip()[:512]

    def _address(value: Any) -> str:
        addr = str(value or "").strip()
        return addr if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", addr) else ""

    email_from = _address(email.get("from"))
    email["from"] = email_from or (_address(username) or "")
    recipients = []
    for part in re.split(r"[,;\s]+", str(email.get("to") or "")):
        addr = _address(part)
        if addr and addr not in recipients:
            recipients.append(addr)
    email["to"] = ",".join(recipients[:10])
    email["action_reminders"] = bool(email.get("action_reminders", True))
    return cfg


class Config:
    """线程安全的配置容器，变更后立即落盘。"""

    def __init__(self, path: Path = CONFIG_PATH):
        self.path = path
        self._lock = threading.RLock()
        self._data = sanitize({})
        self.load()

    def load(self) -> dict[str, Any]:
        with self._lock:
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text("utf-8"))
                except (json.JSONDecodeError, OSError):
                    raw = {}
            else:
                raw = {}
            self._data = sanitize(raw)
            return copy.deepcopy(self._data)

    def save(self) -> dict[str, Any]:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), "utf-8")
            os.replace(tmp, self.path)
            return copy.deepcopy(self._data)

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            merged = _merge(self._data, patch or {})
            self._data = sanitize(merged)
            self.save()
            return copy.deepcopy(self._data)

    def data(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def get(self, path: str, default: Any = None) -> Any:
        cur: Any = self.data()
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur