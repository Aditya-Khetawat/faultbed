from __future__ import annotations

import json
from typing import TYPE_CHECKING

from faultbed.cli import main
from faultbed.lint.checker import check_source

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def codes(src: str) -> list[str]:
    return [f.code for f in check_source(src)]


def test_each_rule_fires() -> None:
    assert codes("import time\ndef f():\n    time.sleep(1)\n") == ["FB001"]
    assert codes("from time import sleep as zz\nasync def f():\n    zz(1)\n") == ["FB001"]
    assert codes("import threading\n") == ["FB002"]
    assert codes("import concurrent.futures\nconcurrent.futures.ThreadPoolExecutor()\n") == [
        "FB002"
    ]
    assert codes("import subprocess\nsubprocess.run(['ls'])\n") == ["FB003"]
    assert codes("import os\nos.system('ls')\n") == ["FB003"]
    assert codes("import socket\nsocket.create_connection(('h', 1))\n") == ["FB004"]
    assert codes("import random\ndef f():\n    return random.choice([1, 2])\n") == ["FB005"]
    assert codes("from datetime import datetime\nSTARTED = datetime.now()\n") == ["FB006"]
    assert codes("import time\ndef f(at=time.time()):\n    pass\n") == ["FB006"]
    assert codes("import sqlite3\nasync def f():\n    sqlite3.connect('x')\n") == ["FB007"]
    assert codes("import requests\nasync def f():\n    requests.get('u')\n") == ["FB007"]
    assert codes("import asyncio\ndef f():\n    asyncio.get_event_loop()\n") == ["FB008"]
    assert codes("from time import monotonic\n") == ["FB009"]
    assert codes(
        "import asyncio\nasync def f():\n    for t in asyncio.all_tasks():\n        pass\n"
    ) == ["FB010"]


def test_correct_code_is_clean() -> None:
    clean = """
import asyncio
import random
import time
from datetime import datetime, timezone

rng = random.Random(42)

def handler(at=None):
    now = datetime.now(timezone.utc)
    return now, time.monotonic(), rng.random()

async def main():
    loop = asyncio.get_running_loop()
    await asyncio.sleep(1)
    tasks = [asyncio.create_task(asyncio.sleep(0))]
    for t in tasks:
        await t
    import sqlite3
    def sync_helper():
        return sqlite3.connect(":memory:")
"""
    assert codes(clean) == []


def test_cli_lint_text_and_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "bad.py").write_text("import time\ntime.sleep(1)\n", encoding="utf-8")
    (tmp_path / "good.py").write_text("x = 1\n", encoding="utf-8")
    assert main(["lint", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "bad.py:2:1: FB001 time.sleep blocks" in out
    assert "1 finding(s)" in out
    assert main(["lint", "--json", str(tmp_path / "good.py")]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_lint_finds_nothing_in_faultbed_examples() -> None:
    from faultbed.lint.checker import check_paths

    assert [str(f) for f in check_paths(["examples"])] == []


def test_ignore_comments() -> None:
    sleep = "import time\ntime.sleep(1)"
    assert codes(sleep + "  # faultbed: ignore\n") == []
    assert codes(sleep + "  # faultbed: ignore[FB001]\n") == []
    assert codes(sleep + "  # faultbed: ignore[FB005]\n") == ["FB001"]
