"""The selfmarks adapter: approvals' felt-change feed as source `selfmarks` (issue #100)."""
import io
import re
import urllib.error
from datetime import UTC, datetime, timedelta

import pytest

from chronicle.adapters import ADAPTERS, Density
from chronicle.adapters.base import ingest_all
from chronicle.adapters.selfmarks import PAGE, SelfmarksAdapter, feed_call
from chronicle.sources import BY_SOURCE

T0 = datetime(2026, 12, 1, 9, tzinfo=UTC)
ms = lambda dt: int(dt.timestamp() * 1000)

# What the guardrails forbid in anything the adapter writes (spec 2026-12-14, decision 1).
BANNED = re.compile(r"score|threshold|risk|detect|alert|warn|diagnos|disorder|depress|anxi|accura|streak|grade",
                    re.I)


class Feed:
    """A fake approvals feed: one entry per mark, ordered by the last event that touched it, with
    the same `after` and `limit` rules as the server."""

    def __init__(self, n=100, late_every=10):
        self.marks, self.seq, self.calls = {}, 0, []
        for i in range(n):
            self.touch(f"m{i:03d}", delta=("better", "same", "worse")[i % 3], size=None if i % 3 == 1 else 1 + i % 3,
                       occurred_at=ms(T0 + timedelta(hours=i)),
                       captured_at=ms(T0 + timedelta(hours=i, minutes=(90 if i % late_every == 0 else 0))),
                       late=i % late_every == 0, undone=False, has_word=i % 4 == 0)

    def touch(self, key, **fields):
        self.seq += 1
        self.marks[key] = {**self.marks.get(key, {}), "key": key, **fields, "seq": self.seq}

    def undo(self, key):
        self.touch(key, undone=True)

    def redo(self, key):
        self.touch(key, undone=False)

    def __call__(self, after, limit):
        self.calls.append((after, limit))
        rows = sorted((m for m in self.marks.values() if m["seq"] > after), key=lambda m: m["seq"])[:limit]
        return {"events": [dict(r) for r in rows], "cursor": rows[-1]["seq"] if rows else after}


def events(feed):
    return list(SelfmarksAdapter(feed).fetch())


class Store:
    """The worker's upsert in miniature: `(source, source_id, ts)` is the key and a row is rewritten
    only when its text changed and the new text is not empty (`_write_events`)."""

    def __init__(self):
        self.rows = {}

    def __call__(self, ev):
        k = (ev.source, ev.source_id, ev.ts)
        old = self.rows.get(k)
        if old is None or (old.text != ev.text and ev.text):
            self.rows[k] = ev


def test_registered_with_a_policy():
    assert ADAPTERS["selfmarks"] is SelfmarksAdapter and "selfmarks" in BY_SOURCE
    assert SelfmarksAdapter.density is Density.DISCRETE


def test_a_hundred_marks_with_ten_late():
    store, feed = Store(), Feed(100)
    report = ingest_all([SelfmarksAdapter(feed)], store, lambda s: None)
    assert report["selfmarks"] == {"ok": True, "events": 100}
    rows = [e for k, e in store.rows.items() if k[0] == "selfmarks"]
    assert len(rows) == 100
    late = [e for e in rows if e.payload["late"]]
    assert len(late) == 10 and all("after the moment" in e.text for e in late)
    assert not any("after the moment" in e.text for e in rows if not e.payload["late"])


def test_pages_are_read_to_the_end():
    feed = Feed(PAGE + 7)
    assert len(events(feed)) == PAGE + 7
    assert [a for a, _ in feed.calls][0] == 0 and len(feed.calls) == 3      # two full-or-partial pages, then an empty one
    assert all(limit == PAGE for _, limit in feed.calls)


def test_ts_is_when_it_was_felt_and_the_key_is_the_source_id():
    feed = Feed(3)
    got = events(feed)[2]
    assert got.source_id == "m002" and got.ts == T0 + timedelta(hours=2)
    assert got.payload["captured_at"] == feed.marks["m002"]["captured_at"] and got.thread_key == "selfmarks"


def test_undo_flips_the_same_event_and_redo_clears_it():
    feed, store = Feed(5), Store()
    ingest_all([SelfmarksAdapter(feed)], store, lambda s: None)
    before = dict(store.rows)

    feed.undo("m003")
    ingest_all([SelfmarksAdapter(feed)], store, lambda s: None)
    assert len(store.rows) == 5 and store.rows.keys() == before.keys()
    key = ("selfmarks", "m003", T0 + timedelta(hours=3))
    assert store.rows[key].payload["undone"] is True and "undone" in store.rows[key].text
    assert store.rows[key].payload["seq"] > before[key].payload["seq"]
    assert all(store.rows[k] is before[k] for k in before if k != key)           # nothing else was rewritten

    feed.redo("m003")
    ingest_all([SelfmarksAdapter(feed)], store, lambda s: None)
    assert len(store.rows) == 5
    assert store.rows[key].payload["undone"] is False and "undone" not in store.rows[key].text
    assert store.rows[key].text == before[key].text


def test_a_re_read_changes_nothing():
    feed, store = Feed(20), Store()
    ingest_all([SelfmarksAdapter(feed)], store, lambda s: None)
    first = dict(store.rows)
    ingest_all([SelfmarksAdapter(feed)], store, lambda s: None)
    assert store.rows == first and all(store.rows[k] is first[k] for k in first)


def test_the_word_is_never_read_or_written():
    feed = Feed(8)
    for m in feed.marks.values():
        m["word"] = "a private sentence"                   # a feed that leaked it must not reach an event
    for e in events(feed):
        assert "private" not in e.text and "word" not in e.payload.keys() - {"has_word"}
        assert "private" not in repr(e.payload)
    assert any(e.payload["has_word"] and "has a word" in e.text for e in events(feed))


def test_text_has_no_score_threshold_or_medical_wording():
    feed = Feed(30)
    feed.undo("m001")
    for e in events(feed):
        assert not BANNED.search(e.text), e.text


def test_an_entry_it_cannot_read_is_skipped_not_fatal():
    feed = Feed(3)
    feed.marks["bad"] = {"key": "bad", "seq": 99, "delta": "sideways", "captured_at": 1, "occurred_at": 1}
    feed.marks["gone"] = {"key": "gone", "seq": 100, "captured_at": 1}
    assert [e.source_id for e in events(feed)] == ["m000", "m001", "m002"]


def test_an_unknown_shape_fails_loudly():
    with pytest.raises(RuntimeError, match="shape"):
        events(lambda after, limit: {"nope": 1})


def test_a_feed_whose_cursor_stalls_does_not_loop():
    page = {"events": [dict(Feed(1).marks["m000"])], "cursor": 0}
    assert len(events(lambda after, limit: page)) == 1


# ---- the wire -------------------------------------------------------------

def _http(monkeypatch, status=None, body=b'{"events": [], "cursor": 0}'):
    seen = {}

    def urlopen(req, timeout):
        seen["url"], seen["auth"] = req.full_url, req.get_header("Authorization")
        if status:
            raise urllib.error.HTTPError(req.full_url, status, "no", {}, io.BytesIO(b'{"error": "secret body"}'))
        return io.BytesIO(body)
    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    return seen


def test_the_call_sends_the_bearer_token_and_the_cursor(monkeypatch):
    seen = _http(monkeypatch)
    assert feed_call("http://approvals:8110/", "TOK123")(42, 500) == {"events": [], "cursor": 0}
    assert seen["url"] == "http://approvals:8110/selfmarks/events?after=42&limit=500"
    assert seen["auth"] == "Bearer TOK123"


def test_a_bad_token_fails_loudly_and_ingests_nothing(monkeypatch):
    _http(monkeypatch, status=401)
    store = Store()
    report = ingest_all([SelfmarksAdapter(feed_call("http://approvals:8110", "WRONGTOKEN"))], store,
                        lambda s: None)
    assert store.rows == {}
    assert report["selfmarks"]["ok"] is False and "HTTP 401" in report["selfmarks"]["error"]
    assert "WRONGTOKEN" not in report["selfmarks"]["error"] and "secret body" not in report["selfmarks"]["error"]


def test_unreachable_says_so_without_the_url(monkeypatch):
    def down(req, timeout):
        raise urllib.error.URLError("boom http://approvals:8110")
    monkeypatch.setattr("urllib.request.urlopen", down)
    with pytest.raises(RuntimeError, match=r"unreachable \(URLError\)") as e:
        list(SelfmarksAdapter(feed_call("http://approvals:8110", "T")).fetch())
    assert "8110" not in str(e.value) and "boom" not in str(e.value)


# ---- configuration --------------------------------------------------------

def test_doctor_builds_it_only_when_url_and_token_are_set(monkeypatch, tmp_path):
    from chronicle import doctor
    seen = {}
    monkeypatch.setattr("chronicle.adapters.selfmarks.feed_call",
                        lambda base, token: seen.update(base=base, token=token) or (lambda *a: None))
    for name in ("SELFMARKS_URL", "SELFMARKS_TOKEN", "SELFMARKS_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    assert doctor.build("selfmarks") is None
    monkeypatch.setenv("SELFMARKS_URL", "http://approvals:8110")
    assert doctor.build("selfmarks") is None
    monkeypatch.setenv("SELFMARKS_TOKEN", "fromenv")
    assert doctor.build("selfmarks") is not None and seen["token"] == "fromenv"
    f = tmp_path / "tok"
    f.write_text("fromfile\n")
    monkeypatch.setenv("SELFMARKS_TOKEN_FILE", str(f))
    doctor.build("selfmarks")
    assert seen["token"] == "fromfile"
    monkeypatch.setenv("SELFMARKS_TOKEN_FILE", str(tmp_path / "missing"))
    assert doctor.build("selfmarks") is None
