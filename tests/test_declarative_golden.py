"""Acceptance check E: with only the shipped defaults, nothing an existing adapter
or `/signals` emits has changed since before declarative sources.

`golden/pre_change.json` is generated from the commit before the change
(`CHRONICLE_WRITE_GOLDEN=1 pytest tests/test_declarative_golden.py`, run once, before the change). A
failure here means a definition or a reader drifted from the hand-written code.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_adapters import telegram_db, wakapi_db  # noqa: F401  (fixtures)

from chronicle.adapters.mail import MailAdapter
from chronicle.adapters.telegram import TelegramAdapter
from chronicle.adapters.wakapi import WakapiAdapter
import golden_snapshot as G

GOLDEN = Path(__file__).parent / "golden" / "pre_change.json"


def _build(tmp_path, wakapi_db, telegram_db):
    mail_root = tmp_path / "mail"
    G.write_mail(mail_root)
    return G.snapshot(MailAdapter, mail_root, WakapiAdapter(wakapi_db, "yehor"),
                      TelegramAdapter(telegram_db, exclude_bot_chats=False))


def test_shipped_defaults_equal_the_pre_change_output(tmp_path, wakapi_db, telegram_db, monkeypatch):
    monkeypatch.delenv("CHRONICLE_SIGNALS_DIR", raising=False)
    monkeypatch.delenv("CHRONICLE_SOURCES_DIR", raising=False)
    got = _build(tmp_path, wakapi_db, telegram_db)
    want = json.loads(GOLDEN.read_text(encoding="utf-8"))
    for part in want:
        assert got[part] == want[part], f"{part} drifted from the pre-change output"
    # the fixture must keep exercising what it claims to
    assert any(e["kind"] == "sent" for e in want["mail"])
    assert {s["kind"] for s in want["signals"]} >= {"contact-gap", "spend", "sleep", "agent-gap",
                                                    "board-done", "awaiting-reply"}


def test_write_golden_only_when_asked(tmp_path, wakapi_db, telegram_db):
    """`CHRONICLE_WRITE_GOLDEN=1` regenerates the file; it was run once, on the code before the change."""
    import os
    if not os.environ.get("CHRONICLE_WRITE_GOLDEN"):
        pytest.skip("golden is read-only")
    GOLDEN.parent.mkdir(exist_ok=True)
    GOLDEN.write_text(json.dumps(_build(tmp_path, wakapi_db, telegram_db), indent=1, sort_keys=True,
                                 ensure_ascii=False) + "\n", encoding="utf-8")
