"""The files under examples/ are what docs/sources.md tells a stranger to copy, so each one must parse."""

from __future__ import annotations

from pathlib import Path

from chronicle import declared, signal_defs

ROOT = Path(__file__).resolve().parent.parent / "examples"


def test_every_example_source_parses(monkeypatch, tmp_path):
    monkeypatch.setenv("CHRONICLE_SOURCES_DIR", str(ROOT / "sources.d"))
    monkeypatch.setenv("CHRONICLE_PLUGINS_DIR", str(tmp_path))
    declared.reset()
    try:
        reg = declared.load()
        assert not reg.errors, [str(e) for e in reg.errors]
        files = sorted(p.stem for p in (ROOT / "sources.d").glob("*.toml"))
        assert len(files) >= 8
        mine = {d.reader for d in reg.sources.values() if not d.shipped}
        assert mine >= {"maildir", "mbox", "sqlite", "postgres", "mysql", "jsonl", "http-json"}
    finally:
        declared.reset()


def test_every_example_signal_parses_and_the_switch_disables_a_shipped_one():
    loaded = signal_defs.load(ROOT / "signals.d")
    assert not loaded.errors, [str(e) for e in loaded.errors]
    names = [s.name for s in signal_defs.active(ROOT / "signals.d")]
    assert {"chat-awaiting", "reading-gap", "steps"} <= set(names)
    assert "spend" not in names and "sleep" in names
