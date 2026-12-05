"""资讯雷达：聚合公开 RSS/Atom 新闻源，做去重、分类、情绪和影响评分。

第一版只使用公开 RSS，不依赖付费 API：
- Cointelegraph / Decrypt / Blockworks / The Block
- SEC / Federal Reserve / Ethereum Foundation

输出同时供前端资讯面板、CLI 和后续事件回测使用。
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

import httpx

log = logging.getLogger("news")


@dataclass(frozen=True)
class FeedSource:
    name: str
    url: str
    category: str
    tier: str


SOURCES: list[FeedSource] = [
    FeedSource("Cointelegraph", "https://cointelegraph.com/rss", "crypto_media", "media"),
    FeedSource("Decrypt", "https://decrypt.co/feed", "crypto_media", "media"),
    FeedSource("Blockworks", "https://blockworks.com/feed", "market", "media"),
    FeedSource("The Block", "https://www.theblock.co/rss.xml", "market", "media"),
    FeedSource("SEC", "https://www.sec.gov/news/pressreleases.rss", "regulation", "official"),
    FeedSource("Federal Reserve", "https://www.federalreserve.gov/feeds/press_all.xml", "macro", "official"),
    FeedSource("Ethereum Foundation", "https://blog.ethereum.org/en/feed.xml", "ethereum", "official"),
]

POSITIVE = (
    "approve", "approval", "inflow", "upgrade", "launch", "partnership", "adoption",
    "record", "surge", "rally", "bullish", "gain", "growth", "greenlight",
)
NEGATIVE = (
    "hack", "exploit", "breach", "lawsuit", "charge", "charges", "charged", "fraud",
    "theft", "stole", "scam", "outflow",
    "ban", "reject", "liquidation", "crash", "selloff", "risk", "warning", "delay",
    "vulnerability", "stolen", "penalty", "investigation",
)
HIGH_IMPACT = (
    "sec", "etf", "federal reserve", "fed", "cpi", "rate", "hack", "exploit",
    "breach", "upgrade", "liquidation", "ban", "lawsuit", "approval", "reject",
)


def _local(tag: str) -> str:
    return tag.split("}")[-1]


def _clean_text(value: Optional[str], limit: int = 500) -> str:
    text = html.unescape(value or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def _clean_url(value: Optional[str]) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                 if not k.lower().startswith("utm_")]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))
    except ValueError:
        return raw


def _parse_time(value: Optional[str], fallback: Optional[float] = None) -> float:
    raw = (value or "").strip()
    if raw:
        try:
            return parsedate_to_datetime(raw).timestamp()
        except (TypeError, ValueError, OverflowError):
            pass
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            pass
    return float(fallback or time.time())


def _has_term(text: str, term: str) -> bool:
    if not term:
        return False
    if term.isascii():
        return bool(re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", text))
    return term in text


def _has_any(text: str, terms: tuple[str, ...] | list[str]) -> bool:
    return any(_has_term(text, term) for term in terms)


def _tag_text(title: str, summary: str) -> list[str]:
    text = f"{title} {summary}".lower()
    tags: list[str] = []
    if _has_any(text, ("ethereum", "ether", "eth")):
        tags.append("ETH")
    if _has_any(text, ("bitcoin", "btc")):
        tags.append("BTC")
    if _has_any(text, ("sec", "etf", "regulation", "lawsuit", "approval", "reject")):
        tags.append("监管")
    if _has_any(text, ("federal reserve", "fed", "cpi", "inflation", "interest rate", "rate cut")):
        tags.append("宏观")
    if _has_any(text, ("hack", "exploit", "breach", "stolen", "vulnerability")):
        tags.append("安全")
    if _has_any(text, ("liquidation", "outflow", "margin call", "selloff")):
        tags.append("风险")
    return tags


def _sentiment(title: str, summary: str) -> float:
    text = f"{title} {summary}".lower()
    pos = sum(1 for w in POSITIVE if _has_term(text, w))
    neg = sum(1 for w in NEGATIVE if _has_term(text, w))
    if pos == neg == 0:
        return 0.0
    return round(max(-1.0, min(1.0, (pos - neg) / max(3, pos + neg))), 2)


def _impact(title: str, summary: str, tier: str, tags: list[str]) -> float:
    text = f"{title} {summary}".lower()
    score = 3.5 if tier == "official" else 2.4
    score += min(1.0, 0.22 * sum(1 for w in HIGH_IMPACT if _has_term(text, w)))
    if "安全" in tags or "监管" in tags:
        score += 0.35
    return round(max(1.0, min(5.0, score)), 1)


class NewsFeed:
    def __init__(self, config: Any):
        self.config = config
        self._items: list[dict[str, Any]] = []
        self._status: dict[str, dict[str, Any]] = {}
        self._task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()
        self._last_refresh = 0.0
        self._last_error = ""

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="news-feed")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("资讯刷新失败")
            cfg = self.config.data().get("news", {})
            await asyncio.sleep(max(60, int(cfg.get("refresh_sec", 300))))

    def _cfg(self) -> dict[str, Any]:
        return self.config.data().get("news", {})

    async def refresh(self) -> dict[str, Any]:
        async with self._lock:
            cfg = self._cfg()
            if not cfg.get("enabled", True):
                return self.snapshot()
            now = time.time()
            headers = {"User-Agent": "FuturesExchange/1.0 (+local research)"}
            timeout = httpx.Timeout(20.0, connect=10.0)
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=headers) as client:
                results = await asyncio.gather(
                    *(self._fetch_source(client, src) for src in SOURCES),
                    return_exceptions=True,
                )
            fresh: list[dict[str, Any]] = []
            status: dict[str, dict[str, Any]] = {}
            for src, result in zip(SOURCES, results):
                if isinstance(result, Exception):
                    err = str(result).strip() or type(result).__name__
                    status[src.name] = {"ok": False, "count": 0, "error": err[:180], "last_fetch": int(now)}
                    log.warning("资讯源 %s 获取失败: %s", src.name, err)
                else:
                    fresh.extend(result)
                    status[src.name] = {"ok": True, "count": len(result), "error": "", "last_fetch": int(now)}
            merged = self._dedupe(self._items + fresh)
            merged.sort(key=lambda x: (float(x.get("published_at") or 0), float(x.get("received_at") or 0)), reverse=True)
            max_items = max(20, int(cfg.get("max_items", 120)))
            self._items = merged[:max_items]
            self._status = status
            self._last_refresh = now
            self._last_error = "; ".join(f"{k}: {v['error']}" for k, v in status.items() if not v["ok"])[:500]
            return self.snapshot()

    def snapshot(self, limit: int = 50, category: str = "", min_impact: float = 0.0) -> dict[str, Any]:
        items = self._items
        if category and category != "all":
            items = [x for x in items if x.get("category") == category or category in (x.get("tags") or [])]
        if min_impact > 0:
            items = [x for x in items if float(x.get("impact") or 0) >= min_impact]
        return {
            "items": items[: max(1, min(200, int(limit)))],
            "count": len(items),
            "last_refresh": int(self._last_refresh) if self._last_refresh else 0,
            "last_error": self._last_error,
            "sources": [{"name": s.name, "category": s.category, "tier": s.tier, **self._status.get(s.name, {})} for s in SOURCES],
        }

    @staticmethod
    def _dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        by_key: dict[str, dict[str, Any]] = {}
        for item in items:
            title = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", str(item.get("title") or "").lower())[:100]
            key = hashlib.sha1(title.encode("utf-8")).hexdigest() if title else str(item.get("id") or "")
            old = by_key.get(key)
            if old is None or float(item.get("impact") or 0) > float(old.get("impact") or 0):
                by_key[key] = item
        return list(by_key.values())


    async def _fetch_source(self, client: httpx.AsyncClient, src: FeedSource) -> list[dict[str, Any]]:
        last_exc: Optional[Exception] = None
        for attempt in range(2):
            try:
                resp = await client.get(src.url)
                resp.raise_for_status()
                return self._parse_feed(src, resp.content)
            except (httpx.HTTPError, ET.ParseError) as exc:
                last_exc = exc
                if attempt == 0:
                    await asyncio.sleep(0.8)
        assert last_exc is not None
        raise last_exc

    def _parse_feed(self, src: FeedSource, content: bytes) -> list[dict[str, Any]]:
        root = ET.fromstring(content)
        nodes = [el for el in root.iter() if _local(el.tag) in ("item", "entry")]
        out: list[dict[str, Any]] = []
        now = time.time()
        for node in nodes[:60]:
            title = _clean_text(self._child(node, ("title",)), 240)
            if not title:
                continue
            link = _clean_url(self._link(node))
            summary = _clean_text(self._child(node, ("description", "summary", "content")), 500)
            published = _parse_time(self._child(node, ("pubDate", "published", "updated", "date")), now)
            tags = _tag_text(title, summary)
            item = {
                "id": hashlib.sha1(f"{src.name}|{title}|{published}".encode("utf-8")).hexdigest()[:16],
                "source": src.name,
                "source_tier": src.tier,
                "category": src.category,
                "title": title,
                "summary": summary,
                "url": link,
                "published_at": int(published),
                "received_at": int(now),
                "sentiment": _sentiment(title, summary),
                "impact": _impact(title, summary, src.tier, tags),
                "tags": tags,
            }
            out.append(item)
        return out

    @staticmethod
    def _child(node: ET.Element, names: tuple[str, ...]) -> str:
        for child in node:
            if _local(child.tag) in names:
                return (child.text or "").strip()
        return ""

    @staticmethod
    def _link(node: ET.Element) -> str:
        for child in node:
            if _local(child.tag) != "link":
                continue
            href = child.attrib.get("href")
            if href:
                return href
            if child.text:
                return child.text.strip()
        return ""
