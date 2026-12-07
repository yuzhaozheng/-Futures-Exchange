"""资讯雷达 RSS 解析、分类、评分和过滤测试。"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.news import FeedSource, NewsFeed, _clean_text, _impact, _parse_google_translation, _sentiment, _tag_text


class DummyConfig:
    def data(self):
        return {"news": {"enabled": True, "refresh_sec": 300, "max_items": 20}}


RSS = b'''<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <item>
    <title>SEC approves new Ether ETF</title>
    <link>https://example.com/eth-etf?utm_source=test</link>
    <description><![CDATA[<p>Ethereum ETF approval brings inflow.</p>]]></description>
    <pubDate>Fri, 04 Dec 2026 08:55:00 -0500</pubDate>
  </item>
  <item>
    <title>Exchange hack causes liquidation risk</title>
    <link>https://example.com/hack</link>
    <description>Exploit and outflow warning.</description>
    <pubDate>Fri, 04 Dec 2026 09:55:00 -0500</pubDate>
  </item>
</channel></rss>'''


def test_parse():
    feed = NewsFeed(DummyConfig())
    src = FeedSource("Test", "https://example.com/rss", "crypto_media", "media")
    items = feed._parse_feed(src, RSS)
    assert len(items) == 2
    first = items[0]
    assert first["title"] == "SEC approves new Ether ETF"
    assert first["url"] == "https://example.com/eth-etf"
    assert "ETH" in first["tags"]
    assert "监管" in first["tags"]
    assert first["impact"] >= 3
    assert first["sentiment"] > 0
    second = items[1]
    assert second["sentiment"] < 0
    assert "安全" in second["tags"]
    print("parse OK")


def test_scoring():
    assert _clean_text("<p>Hello&nbsp;ETH</p>") == "Hello ETH"
    assert _sentiment("ETF approval and inflow", "") > 0
    assert _sentiment("exchange hack and exploit", "") < 0
    tags = _tag_text("Ethereum SEC ETF", "Federal Reserve rate decision")
    assert "ETH" in tags and "监管" in tags and "宏观" in tags
    assert 1 <= _impact("SEC ETF approval", "", "official", tags) <= 5
    print("scoring OK")


def test_translation_parser():
    data = [[["Ripple 首席执行官表示 2028 年不够快\n\n", "Ripple CEO says 2028 is not soon enough\n\n", None],
             ["Ripple 正在加快计划。", "Ripple is speeding up the plan.", None]], None, "en"]
    assert _parse_google_translation(data) == "Ripple 首席执行官表示 2028 年不够快\n\nRipple 正在加快计划。"
    print("translation parser OK")


def test_snapshot_filter():
    feed = NewsFeed(DummyConfig())
    src = FeedSource("Test", "https://example.com/rss", "crypto_media", "media")
    feed._items = feed._parse_feed(src, RSS)
    first_id = str(feed._items[0]["id"])
    feed._translations[first_id] = {"title": "SEC 批准新的以太坊 ETF", "summary": "资金流入。"}
    eth = feed.snapshot(category="ETH")
    assert eth["translations"][first_id]["title"].startswith("SEC")
    assert eth["count"] == 1
    high = feed.snapshot(min_impact=4)
    assert all(x["impact"] >= 4 for x in high["items"])
    print("snapshot OK")


def main():
    test_parse()
    test_scoring()
    test_translation_parser()
    test_snapshot_filter()
    print("news tests passed")


if __name__ == "__main__":
    main()
