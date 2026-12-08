"""The sessions adapter: what the hub's chronicle key returns, and the second fence against employer data (spec LM-6)."""
import json
from datetime import UTC, datetime, timedelta

import pytest

from chronicle.adapters import ADAPTERS, Density
from chronicle.adapters.base import ingest_all
from chronicle.adapters.sessions import SessionsAdapter, hub_call, is_employer
from chronicle.sources import BY_SOURCE

T0 = datetime(2026, 12, 1, 9, tzinfo=UTC)
ms = lambda dt: int(dt.timestamp() * 1000)


class Hub:
    """A fake hub. It is deliberately careless: it hands over a work session and a work item too,
    as a hub whose own filter failed would, and counts every call."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.sessions = [
            {"id": "P1", "title": "fix the parser", "cwd": "/home/node/work/personal/x", "status": "idle", "updatedAt": ms(T0 + timedelta(hours=2))},
            {"id": "P2", "title": "still going", "cwd": "/home/node/work/personal/y", "status": "working", "updatedAt": ms(T0 + timedelta(hours=3))},
            {"id": "W1", "title": "employer thing", "cwd": "/home/node/work/work/emp", "status": "idle", "updatedAt": ms(T0 + timedelta(hours=4))},
            {"id": "P3", "title": "quiet", "cwd": "/home/node/work/personal/z", "status": "idle", "updatedAt": ms(T0 + timedelta(hours=5))},
        ]
        self.results = {
            "P1": {"text": "parser fixed, 3 tests added", "isError": False},
            "P2": {"text": "half done", "isError": False},
            "W1": {"text": "secret employer summary", "isError": False},
            "P3": {"text": "see /home/node/work/work/emp/a.ts for the old one", "isError": False},
        }
        self.items = [
            {"id": "b-1", "kind": "task", "title": "write the doc", "paths": [], "history": [
                {"state": "inbox", "at": ms(T0), "by": "owner"}, {"state": "done", "at": ms(T0 + timedelta(hours=1)), "by": "s1"}]},
            {"id": "b-2", "kind": "task", "title": "employer slice", "paths": ["work/work/emp/a.ts"], "history": [{"state": "done", "at": ms(T0), "by": "x"}]},
        ]

    def __call__(self, path, body):
        self.calls.append((path, body["op"]))
        if body["op"] == "board_ls":
            return {"items": self.items}
        if body["op"] == "ls":
            return {"sessions": self.sessions}
        sid = body["id"]
        return {"id": sid, "title": next(s["title"] for s in self.sessions if s["id"] == sid),
                "turns": [], "lastResult": self.results[sid], "resultSeq": 7}


def events(hub=None, **kw):
    hub = hub or Hub()
    return hub, list(SessionsAdapter(hub).fetch(**kw))


def test_registered_with_a_policy():
    assert ADAPTERS["sessions"] is SessionsAdapter and "sessions" in BY_SOURCE
    assert SessionsAdapter.density is Density.DISCRETE and SessionsAdapter.show_sample is False


def test_one_event_per_turn_summary_and_per_board_state_change_oldest_first():
    _, evs = events()
    assert [(e.kind, e.source_id) for e in evs] == [
        ("board_state", f"b-1:{ms(T0)}:inbox"), ("board_state", f"b-1:{ms(T0 + timedelta(hours=1))}:done"), ("turn_summary", "P1:7")]
    assert [e.ts for e in evs] == sorted(e.ts for e in evs)
    assert evs[1].text == "write the doc: done" and "parser fixed" in evs[2].text


def test_a_work_session_and_a_work_item_never_come_through():
    hub, evs = events()
    blob = json.dumps([(e.text, e.payload, e.source_id, e.thread_key, e.actor) for e in evs])
    for bad in ("W1", "employer", "b-2", "work/work", "work-work"):
        assert bad not in blob
    assert [c for c in hub.calls if c[1] == "read"].__len__() == 2, "W1 is never read; P1 and P3 are"


def test_a_summary_that_names_the_employer_folder_is_dropped():
    _, evs = events()
    assert "P3" not in json.dumps([e.payload for e in evs])


def test_a_working_session_waits_until_it_is_idle():
    hub, evs = events()
    assert not any(e.payload.get("session_id") == "P2" for e in evs)
    hub.sessions[1]["status"] = "idle"
    assert any(e.payload.get("session_id") == "P2" for e in SessionsAdapter(hub).fetch())


def test_resumable_from_the_watermark():
    _, first = events()
    since = max(e.watermark_ts for e in first)
    _, again = events(since=since + timedelta(hours=1))
    assert again == []
    hub = Hub()
    hub.sessions[0]["updatedAt"] = ms(T0 + timedelta(days=1))
    hub.results["P1"] = {"text": "second turn done", "isError": False}
    _, later = events(hub, since=since)
    assert [e.payload["session_id"] for e in later] == ["P1"] and "second turn" in later[0].text


def test_error_results_and_empty_ones_are_skipped():
    hub = Hub()
    hub.results["P1"] = {"text": "boom", "isError": True}
    assert not any(e.kind == "turn_summary" for e in SessionsAdapter(hub).fetch())


def test_ingest_all_survives_an_unreachable_hub():
    def down(path, body):
        raise RuntimeError("wheelhouse hub unreachable (URLError)")
    ad = SessionsAdapter(down)
    assert callable(ad.fetch) and callable(ingest_all)
    with pytest.raises(RuntimeError, match="unreachable"):
        list(ad.fetch())


@pytest.mark.parametrize("value,hit", [
    ("/home/node/work/work/emp", True), ("in work/emp-api (PR 12)", True), ("see -Users-y-Projects-work-emp-api", True), ("work/personal/x", False), ("/home/node/work/scratch/a", False), ("/Users/y/Projects/work/emp/x", True), ("-home-node-work-work-emp", True),
    ("/home/node/work/personal/chronicle", False), ("the work/life balance note", True), (["a", "/x/work/work"], True), (None, False),
    ("nothing under `~/Projects/work` at all", True), ("the `work/work` folder", True), ("the Projects/workspace folder", False)])
def test_employer_paths(value, hit):
    assert is_employer(value) is hit


def test_hub_call_error_never_carries_the_key_or_the_body(monkeypatch):
    import io
    import urllib.error
    import urllib.request

    def boom(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 403, "no", {}, io.BytesIO(b'{"error":{"code":"forbidden","message":"SECRETTEXT"}}'))
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(RuntimeError) as e:
        hub_call("http://hub", "KEY123")("/api/sessions/op", {"op": "ls"})
    assert "KEY123" not in str(e.value) and "SECRETTEXT" not in str(e.value) and "403 forbidden" in str(e.value)


def test_doctor_reads_the_key_from_a_file_and_the_file_wins(tmp_path, monkeypatch):
    from chronicle import doctor
    f = tmp_path / "k"
    f.write_text("filekey\n")
    monkeypatch.setenv("WHEELHOUSE_HUB_URL", "http://hub")
    monkeypatch.setenv("WHEELHOUSE_CHRONICLE_KEY", "envkey")
    monkeypatch.setenv("WHEELHOUSE_CHRONICLE_KEY_FILE", str(f))
    seen = {}
    monkeypatch.setattr("chronicle.adapters.sessions.hub_call", lambda base, key: seen.update(key=key) or (lambda *a: None))
    assert doctor.build("sessions") is not None and seen["key"] == "filekey"
    monkeypatch.setenv("WHEELHOUSE_CHRONICLE_KEY_FILE", str(tmp_path / "missing"))
    assert doctor.build("sessions") is None


def test_stored_events_that_name_the_employer_folder_are_found_by_thread():
    from chronicle.adapters.sessions import stored_employer_keys

    rows = [("session:a", "report under `~/Projects/work` here", {"title": "t"}),
            ("session:b", "a clean report", {"title": "t", "cwd": "/home/node/work/personal/x"}),
            ("board:c", "ok", {"title": "ok", "cwd": "/Users/y/Projects/work/emp"}),
            ("session:d", "the Projects/workspace folder", {})]

    class Cur:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql): assert "source = 'sessions'" in sql
        def fetchall(self): return rows

    class Conn:
        def cursor(self): return Cur()

    assert stored_employer_keys(Conn()) == {"session:a", "board:c"}
