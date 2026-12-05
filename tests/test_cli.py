"""CLI 解析、命令目录、dry-run 和确认机制测试。"""
from __future__ import annotations

import asyncio
import io
import json
import os
import sys
from contextlib import redirect_stdout
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.cli import COMMANDS, COMMAND_MAP, ApiClient, _apply_select, build_parser, main


def test_parser():
    parser = build_parser()
    args = parser.parse_args(["commands", "--json"])
    assert args.group == "commands" and args.as_json
    args = parser.parse_args(["config", "set", "--stdin", "--yes", "--json"])
    assert args.group == "config" and args.action == "set" and args.stdin and args.yes
    args = parser.parse_args([
        "backtest", "run", "--interval", "4h", "--limit", "1200",
        "--overrides", '{"threshold":40}', "--json",
    ])
    assert args.interval == "4h" and args.limit == 1200 and args.overrides == '{"threshold":40}'
    print("parser OK")


def test_catalog():
    assert len(COMMANDS) >= 30
    assert COMMAND_MAP["notify.test_email"]["read_only"] is False
    assert COMMAND_MAP["live.open"]["danger"] is True
    print("catalog OK")


def test_select():
    data = {"signal": {"side": "LONG", "score": 42.1}, "items": [{"x": 1}, {"x": 2}]}
    assert _apply_select(data, "signal.side,items[1].x") == {
        "signal.side": "LONG",
        "items[1].x": 2,
    }
    assert _apply_select(data, "data.signal.side") == {"data.signal.side": "LONG"}
    assert _apply_select({"items": [{"source": "A"}, {"source": "B"}]}, "items.source") == {
        "items.source": ["A", "B"],
    }
    print("select OK")


def test_dry_run():
    args = SimpleNamespace(base_url="http://127.0.0.1:8787", timeout=3.0, dry_run=True)
    client = ApiClient(args)
    out = asyncio.run(client.request("POST", "/api/notify/email/test", body={}))
    assert out["dry_run"] is True
    assert out["request"]["path"] == "/api/notify/email/test"
    print("dry-run OK")


def test_confirmation_error():
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = main(["notify", "test-email", "--json"])
    assert rc == 10
    out = json.loads(buf.getvalue())
    assert out["ok"] is False
    assert out["error"]["code"] == "CONFIRMATION_REQUIRED"
    print("confirmation OK")


def main_test():
    test_parser()
    test_catalog()
    test_select()
    test_dry_run()
    test_confirmation_error()
    print("cli tests passed")


if __name__ == "__main__":
    main_test()
