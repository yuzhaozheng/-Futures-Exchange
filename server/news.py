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
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

import httpx

log = logging.getLogger("news")
logging.getLogger("argostranslate").setLevel(logging.WARNING)
logging.getLogger("stanza").setLevel(logging.WARNING)
_ARGOS_INSTALL_LOCK = threading.Lock()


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


def _parse_google_translation(data: Any) -> str:
    try:
        segments = data[0]
        return "".join(str(seg[0]) for seg in segments if seg and seg[0]).strip()
    except (IndexError, TypeError, ValueError):
        return ""


class NewsFeed:
    def __init__(self, config: Any):
        self.config = config
        self._items: list[dict[str, Any]] = []
        self._status: dict[str, dict[str, Any]] = {}
        self._translations: dict[str, dict[str, str]] = {}
        self._bing_auth_data: dict[str, Any] = {}
        self._bing_lock = asyncio.Lock()
        self._translate_lock = asyncio.Lock()
        self._task: Optional[asyncio.Task] = None
        self._translate_task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()
        self._last_refresh = 0.0
        self._last_error = ""

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="news-feed")

    async def stop(self) -> None:
        for task in (self._task, self._translate_task):
            if task:
                task.cancel()
        self._task = None
        self._translate_task = None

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
            self._schedule_translation_prewarm()
            return self.snapshot()

    def _schedule_translation_prewarm(self) -> None:
        cfg = self._cfg()
        if not cfg.get("translate_enabled", True) or not self._items:
            return
        if self._translate_task and not self._translate_task.done():
            return
        limit = max(1, min(60, int(cfg.get("translate_max_items", 12))))
        ids = [str(item.get("id")) for item in self._items[:limit] if item.get("id")]
        if ids:
            self._translate_task = asyncio.create_task(
                self._prewarm_translations(ids), name="news-translate-prewarm"
            )

    async def _prewarm_translations(self, ids: list[str]) -> None:
        try:
            await self.translate_items(ids)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("资讯翻译预热失败: %s", exc)

    def snapshot(self, limit: int = 50, category: str = "", min_impact: float = 0.0) -> dict[str, Any]:
        items = self._items
        if category and category != "all":
            items = [x for x in items if x.get("category") == category or category in (x.get("tags") or [])]
        if min_impact > 0:
            items = [x for x in items if float(x.get("impact") or 0) >= min_impact]
        visible = items[: max(1, min(200, int(limit)))]
        translations = {
            str(item.get("id")): self._translations[str(item.get("id"))]
            for item in visible
            if item.get("id") and str(item.get("id")) in self._translations
        }
        return {
            "items": visible,
            "translations": translations,
            "count": len(items),
            "last_refresh": int(self._last_refresh) if self._last_refresh else 0,
            "last_error": self._last_error,
            "sources": [{"name": s.name, "category": s.category, "tier": s.tier, **self._status.get(s.name, {})} for s in SOURCES],
        }

    async def translate_items(self, ids: list[str]) -> dict[str, Any]:
        async with self._translate_lock:
            return await self._translate_items_locked(ids)

    async def _translate_items_locked(self, ids: list[str]) -> dict[str, Any]:
        cfg = self._cfg()
        if not cfg.get("translate_enabled", True):
            return {"ok": False, "error": "资讯翻译未启用", "translations": {}}
        target = str(cfg.get("translate_target") or "zh-CN")
        max_items = max(1, min(60, int(cfg.get("translate_max_items", 30))))
        wanted_ids = [str(x) for x in ids[:max_items] if str(x)]
        by_id = {str(item.get("id")): item for item in self._items}
        pending = [by_id[i] for i in wanted_ids if i in by_id and i not in self._translations]
        if pending:
            sem = asyncio.Semaphore(4)
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                              "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
            }
            timeout = httpx.Timeout(30.0, connect=10.0)
            async with httpx.AsyncClient(timeout=timeout, headers=headers) as client:
                provider = str(cfg.get("translate_provider") or "libretranslate").lower()
                if provider == "libretranslate":
                    try:
                        chunks: list[list[dict[str, Any]]] = []
                        current: list[dict[str, Any]] = []
                        current_chars = 0
                        for item in pending:
                            size = len(self._translation_input(item))
                            if current and (len(current) >= 20 or current_chars + size > 3000):
                                chunks.append(current)
                                current = []
                                current_chars = 0
                            current.append(item)
                            current_chars += size
                        if current:
                            chunks.append(current)
                        for chunk in chunks:
                            texts = [self._translation_input(item) for item in chunk]
                            translated = await self._libre_translate_batch(client, texts, target)
                            for item, text in zip(chunk, translated):
                                self._translations[str(item["id"])] = self._split_translation(item, text)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("LibreTranslate 批量翻译失败，回退本地: %s", exc)
                    pending = [item for item in pending if str(item["id"]) not in self._translations]

                async def work(item: dict[str, Any]) -> None:
                    async with sem:
                        try:
                            self._translations[str(item["id"])] = await self._translate_one(client, item, target)
                        except Exception as exc:  # noqa: BLE001
                            log.warning("资讯翻译失败 %s: %s", item.get("source"), exc)
                if pending:
                    await asyncio.gather(*(work(item) for item in pending))
        translations = {
            i: self._translations[i] for i in wanted_ids if i in self._translations
        }
        missing = [i for i in wanted_ids if i not in self._translations]
        return {"ok": True, "target": target, "translations": translations, "missing": missing}

    @staticmethod
    def _translation_input(item: dict[str, Any]) -> str:
        title = str(item.get("title") or "").strip()
        summary = str(item.get("summary") or "").strip()
        return title + ("\n\n" + summary if summary else "")

    @staticmethod
    def _split_translation(item: dict[str, Any], translated: str) -> dict[str, str]:
        parts = str(translated or "").split("\n\n", 1)
        return {
            "title": parts[0].strip() if parts else str(item.get("title") or ""),
            "summary": parts[1].strip() if len(parts) > 1 else "",
        }

    async def _translate_one(self, client: httpx.AsyncClient, item: dict[str, Any], target: str) -> dict[str, str]:
        translated = await self._translate_text(client, self._translation_input(item), target)
        return self._split_translation(item, translated)

    async def _libre_translate_batch(self, client: httpx.AsyncClient, texts: list[str], target: str) -> list[str]:
        cfg = self._cfg()
        url = str(cfg.get("translate_url") or "http://47.92.217.120:5000/translate")
        to_lang = "zh" if str(target).lower().startswith("zh") else str(target)
        payload: dict[str, Any] = {"q": texts, "source": "en", "target": to_lang, "format": "text"}
        api_key = str(cfg.get("translate_api_key") or "").strip()
        if api_key:
            payload["api_key"] = api_key
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()
        translated = data.get("translatedText")
        if isinstance(translated, str):
            return [translated]
        if isinstance(translated, list):
            return [str(x) for x in translated]
        raise RuntimeError("LibreTranslate 返回格式异常")

    async def _translate_text(self, client: httpx.AsyncClient, text: str, target: str) -> str:
        try:
            return await asyncio.to_thread(self._argos_translate, text, target)
        except Exception as exc:  # noqa: BLE001
            log.debug("本地翻译失败，尝试 Bing: %s", exc)
        try:
            return await self._bing_translate(client, text, target)
        except Exception as exc:  # noqa: BLE001
            log.debug("Bing 翻译失败，尝试 Google: %s", exc)
        return await self._google_translate(client, text, target)

    @staticmethod
    def _argos_translate(text: str, target: str) -> str:
        import argostranslate.package as argos_package
        import argostranslate.translate as argos
        to_code = "zh" if str(target).lower().startswith("zh") else str(target).split("-")[0]
        with _ARGOS_INSTALL_LOCK:
            installed = argos_package.get_installed_packages()
            if not any(p.from_code == "en" and p.to_code == to_code for p in installed):
                argos_package.update_package_index()
                packages = argos_package.get_available_packages()
                package = next((p for p in packages if p.from_code == "en" and p.to_code == to_code), None)
                if package is None:
                    raise RuntimeError(f"没有可用的本地翻译模型 en->{to_code}")
                argos_package.install_from_path(package.download())
        return argos.translate(text, "en", to_code)

    async def _bing_auth(self, client: httpx.AsyncClient) -> dict[str, str]:
        now = time.time()
        if self._bing_auth_data and now - float(self._bing_auth_data.get("ts", 0)) < 1800:
            return self._bing_auth_data
        async with self._bing_lock:
            now = time.time()
            if self._bing_auth_data and now - float(self._bing_auth_data.get("ts", 0)) < 1800:
                return self._bing_auth_data
            resp = await client.get("https://www.bing.com/translator")
            resp.raise_for_status()
            abuse = re.search(r'params_AbusePreventionHelper\s*=\s*\[(\d+),"([^"]+)",(\d+)\]', resp.text)
            ig = re.search(r'IG:"([^"]+)"', resp.text)
            if not abuse or not ig:
                raise RuntimeError("Bing 翻译令牌解析失败")
            self._bing_auth_data = {"key": abuse.group(1), "token": abuse.group(2), "ig": ig.group(1), "ts": now}
            return self._bing_auth_data

    async def _bing_translate(self, client: httpx.AsyncClient, text: str, target: str) -> str:
        to_lang = "zh-Hans" if str(target).lower().startswith("zh") else target
        for attempt in range(2):
            auth = await self._bing_auth(client)
            url = f"https://www.bing.com/ttranslatev3?isVertical=1&&IG={auth['ig']}&IID=translator.5028.1"
            resp = await client.post(
                url,
                data={"fromLang": "en", "to": to_lang, "text": text, "token": auth["token"], "key": auth["key"]},
                headers={"Referer": "https://www.bing.com/translator", "Origin": "https://www.bing.com"},
            )
            if resp.status_code == 200:
                data = resp.json()
                translated = data[0]["translations"][0]["text"]
                if translated:
                    return str(translated)
            self._bing_auth_data = {}
            if attempt == 0:
                await asyncio.sleep(0.6)
        raise RuntimeError("Bing 翻译失败")

    async def _google_translate(self, client: httpx.AsyncClient, text: str, target: str) -> str:
        resp = await client.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "auto", "tl": target, "dt": "t", "q": text},
            headers={"Referer": "https://translate.google.com/"},
        )
        resp.raise_for_status()
        return _parse_google_translation(resp.json())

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
