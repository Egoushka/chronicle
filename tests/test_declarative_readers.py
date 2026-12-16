"""Every reader of docs/sources.md, plus rollup, the template renderer and the query rewriter.

sqlite and maildir are exercised end to end in test_declarative_sources.py; here the rest:
jsonl, mbox, http-json (against a real local server), postgres and mysql (the driver call is
replaced, there is no database on the box), a derived-gap rollup, and the two pieces of
text handling that were wrong once (single-pass render, comments in a query).
"""

from __future__ import annotations

import json
import textwrap
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

import golden_snapshot as G
from chronicle import declared, defs, readers
from chronicle.defs import DefError
from chronicle.rollup import derive_gap, rollup

UTC = timezone.utc


@pytest.fixture(autouse=True)
def dirs(tmp_path, monkeypatch):
    d = {"sources": tmp_path / "sources.d", "signals": tmp_path / "signals.d", "plugins": tmp_path / "plugins"}
    for p in d.values():
        p.mkdir()
    monkeypatch.setenv("CHRONICLE_SOURCES_DIR", str(d["sources"]))
    monkeypatch.setenv("CHRONICLE_SIGNALS_DIR", str(d["signals"]))
    monkeypatch.setenv("CHRONICLE_PLUGINS_DIR", str(d["plugins"]))
    declared.reset()
    yield d
    declared.reset()


def define(dirs, name: str, body: str):
    (dirs["sources"] / f"{name}.toml").write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
    reg = declared.load()
    assert not reg.errors, reg.errors
    return declared.build(name)


# ---------------------------------------------------------------------------
#  jsonl
# ---------------------------------------------------------------------------

def test_jsonl_reads_a_directory_and_resumes(dirs, tmp_path):
    d = tmp_path / "log"
    d.mkdir()
    (d / "a.jsonl").write_text(
        '{"id": "a1", "at": "2026-03-01T09:00:00Z", "msg": "one"}\nnot json\n[1]\n'
        '{"id": "a2", "at": "2026-03-02T09:00:00Z", "msg": "two"}\n', encoding="utf-8")
    (d / "b.jsonl").write_text('{"id": "b1", "at": 1772500000, "msg": "three"}\n', encoding="utf-8")
    ad = define(dirs, "applog", f"""
        reader = "jsonl"
        path = "{d}"
        [map]
        ts = "{{at}}"
        source_id = "{{id}}"
        text = "{{msg}}"
        kind = "log"
        """)
    evs = list(ad.fetch())
    assert [e.source_id for e in evs] == ["a1", "a2", "b1"] and evs[0].ts.tzinfo is not None
    assert evs[0].thread_key == "applog" and evs[0].payload["msg"] == "one"
    again = list(ad.fetch(since=evs[1].watermark_ts))
    assert [e.source_id for e in again] == ["b1"], "resume reads only what is after the watermark"


def test_jsonl_missing_path_env_is_named(dirs, monkeypatch):
    monkeypatch.delenv("CHRONICLE_TEST_LOGS", raising=False)
    (dirs["sources"] / "x.toml").write_text(
        'reader = "jsonl"\npath_env = "CHRONICLE_TEST_LOGS"\n[map]\nts = "{at}"\nsource_id = "{id}"\n',
        encoding="utf-8")
    declared.load()
    got = declared.problems()
    assert [e.field for e in got] == ["path_env"] and got[0].file.endswith("x.toml")
    assert declared.build("x") is None


# ---------------------------------------------------------------------------
#  mbox
# ---------------------------------------------------------------------------

def test_mbox_gives_the_same_fields_as_maildir(dirs, tmp_path):
    box = tmp_path / "boxes"
    box.mkdir()
    (box / "INBOX.mbox").write_text(
        "From a@x Sun Mar  1 09:00:00 2026\nFrom: Ann <ann@example.org>\nTo: me@example.net\n"
        "Subject: hello\nMessage-ID: <m1@x>\nDate: Sun, 01 Mar 2026 09:00:00 +0000\n\n"
        "Body line one\nBody line two\n\n"
        "From b@x Mon Mar  2 09:00:00 2026\nFrom: News <n@example.com>\nSubject: sale\n"
        "List-Unsubscribe: <mailto:u@x>\nMessage-ID: <m2@x>\nDate: Mon, 02 Mar 2026 09:00:00 +0000\n\nbuy\n",
        encoding="utf-8")
    ad = define(dirs, "boxes", f"""
        reader = "mbox"
        path = "{box}"
        folders = ["INBOX"]
        sent_folders = []
        """)
    evs = list(ad.fetch())
    assert [e.kind for e in evs] == ["message"], "the bulk message is dropped by the shipped default filter"
    assert evs[0].text == "From Ann: hello - Body line one Body line two"
    assert evs[0].thread_key == "mail:mbox:INBOX" and evs[0].actor == "ann@example.org"
    assert list(ad.fetch(since=evs[0].watermark_ts)) == []


# ---------------------------------------------------------------------------
#  http-json, against a real local server
# ---------------------------------------------------------------------------

class _Api(BaseHTTPRequestHandler):
    seen: list[tuple[str, str | None]] = []

    def do_GET(self):                                          # noqa: N802
        type(self).seen.append((self.path, self.headers.get("X-Api-Key")))
        pages = {"/items?page=1": {"data": {"rows": [{"id": 1, "when": "2026-03-01T00:00:00Z", "t": "a"},
                                                      {"id": 2, "when": "2026-03-02T00:00:00Z", "t": "b"}]}},
                 "/items?page=2": {"data": {"rows": [{"id": 3, "when": "2026-03-03T00:00:00Z", "t": "c"}]}},
                 "/items?page=3": {"data": {"rows": []}}}
        body = pages.get(self.path.split("&")[0], {"data": {"rows": []}})
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):                                 # keep the test output clean
        pass


def test_http_json_pages_and_sends_the_token_from_the_environment(dirs, monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), _Api)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Api.seen = []
    monkeypatch.setenv("CHRONICLE_TEST_KEY", "k-123")
    try:
        ad = define(dirs, "api", f"""
            reader = "http-json"
            url = "http://127.0.0.1:{srv.server_port}/items"
            token_env = "CHRONICLE_TEST_KEY"
            token_header = "X-Api-Key"
            token_prefix = ""
            items = "data.rows"
            page = "page"
            [params]
            since = "{{since}}"
            [map]
            ts = "{{when}}"
            source_id = "api:{{id}}"
            text = "{{t}}"
            """)
        evs = list(ad.fetch())
    finally:
        srv.shutdown()
    assert [e.source_id for e in evs] == ["api:1", "api:2", "api:3"]
    assert all(key == "k-123" for _, key in _Api.seen), "the token went in the header"
    assert not list(dirs["sources"].glob("*")) == [] and "k-123" not in (dirs["sources"] / "api.toml").read_text()


def test_http_json_rejects_a_fixed_number_in_params(dirs):
    (dirs["sources"] / "api.toml").write_text(
        'reader = "http-json"\nurl = "https://x.example/a"\n[params]\nlimit = 100\n'
        '[map]\nts = "{a}"\nsource_id = "{b}"\n', encoding="utf-8")
    errs = declared.load().errors
    assert errs and errs[0].field == "params" or "limit" in errs[0].message or errs[0].field.startswith("params")


# ---------------------------------------------------------------------------
#  postgres and mysql: the driver call is replaced
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind,dialect,marker", [("postgres", "postgres", "%(since)s"),
                                                  ("mysql", "mariadb", "%(since)s")])
def test_sql_readers_hand_the_driver_a_read_only_query(dirs, monkeypatch, kind, dialect, marker):
    monkeypatch.setenv("CHRONICLE_TEST_DSN", "postgres://u@h/db")
    calls = []

    def fake_stream(self, sql, params):
        calls.append((self.dialect, sql, dict(params), self.read_only))
        self.columns = ("id", "at", "body")
        yield (7, datetime(2026, 3, 1, 9, tzinfo=UTC), "hello 100% sure")

    monkeypatch.setattr(readers._Stream, "_stream", fake_stream)
    ad = define(dirs, "db", f"""
        reader = "{kind}"
        dsn_env = "CHRONICLE_TEST_DSN"
        query = "SELECT id, at, body FROM t WHERE at > :since AND at <= :until -- :since in a comment"
        [map]
        ts = "{{at}}"
        source_id = "{{id}}"
        text = "{{body}}"
        """)
    evs = list(ad.fetch(since=datetime(2026, 1, 1, tzinfo=UTC)))
    assert [e.source_id for e in evs] == ["7"] and evs[0].text == "hello 100% sure"
    got_dialect, sql, params, ro = calls[0]
    assert got_dialect == dialect and ro is True
    assert marker in sql and ":since" not in sql.split("--")[0]
    assert params["until"] is not None, "an open end is a sentinel, never NULL (fact 16)"


def test_a_connection_value_written_into_the_file_is_refused(dirs):
    (dirs["sources"] / "db.toml").write_text(
        'reader = "postgres"\ndsn_env = "postgres://user:pw@host/db"\nquery = "SELECT 1"\n'
        '[map]\nts = "{a}"\nsource_id = "{b}"\n', encoding="utf-8")
    errs = declared.load().errors
    assert errs and errs[0].field == "dsn_env"


# ---------------------------------------------------------------------------
#  rollup
# ---------------------------------------------------------------------------

def _beats(start: datetime, n: int, every: timedelta, group="p"):
    return [(start + i * every, group, {"project": group, "n": i}) for i in range(n)]


def test_derived_gap_separates_sessions_from_pauses():
    # 100 beats a minute apart, then a pause of 3 hours: the gap sits between the two scales
    gap = derive_gap([60.0] * 99 + [10800.0])
    assert 60 < gap < 10800
    assert derive_gap([]) == 0.0 and derive_gap([90.0]) == 90.0


def test_rollup_makes_one_span_per_run_and_holds_back_the_open_one():
    t0 = datetime(2026, 3, 1, 9, tzinfo=UTC)
    rows = _beats(t0, 30, timedelta(minutes=1)) + _beats(t0 + timedelta(hours=5), 30, timedelta(minutes=1))
    now = t0 + timedelta(hours=5, minutes=31)
    spans = rollup(rows, None, now)
    assert len(spans) == 1, "the second run ended 1 minute ago and may still grow"
    assert spans[0].count == 30 and spans[0].start == t0
    later = rollup(rows, None, now + timedelta(days=1))
    assert [s.count for s in later] == [30, 30]


def test_rollup_keeps_an_open_span_per_group():
    t0 = datetime(2026, 3, 1, 9, tzinfo=UTC)
    rows = []
    for i in range(40):                       # two projects interleaved minute by minute
        rows.append((t0 + timedelta(minutes=i), "a", {}))
        rows.append((t0 + timedelta(minutes=i, seconds=30), "b", {}))
    spans = rollup(rows, None, t0 + timedelta(days=2))
    assert sorted((s.group, s.count) for s in spans) == [("a", 40), ("b", 40)], "no fragmenting (fact 43)"


def test_a_rollup_source_resumes_without_duplicates(dirs, tmp_path):
    t0 = datetime(2026, 3, 1, 9, tzinfo=UTC)
    f = tmp_path / "beats.jsonl"
    lines = []
    for run, start in enumerate((t0, t0 + timedelta(hours=6))):
        for i in range(20):
            lines.append(json.dumps({"at": (start + timedelta(minutes=i)).isoformat(), "project": "p"}))
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ad = define(dirs, "beats", f"""
        reader = "jsonl"
        density = "telemetry"
        path = "{f}"
        rollup = {{ gap = "derived", by = "{{project}}", at = "at" }}
        [map]
        ts = "{{start}}"
        watermark = "{{end}}"
        source_id = "beats:{{group}}:{{start}}"
        text = "{{group}} {{minutes}} min"
        """)
    first = list(ad.fetch())
    assert len(first) == 2 and all(e.watermark_ts > e.ts for e in first)
    assert list(ad.fetch(since=first[-1].watermark_ts)) == []


def test_a_numeric_gap_is_refused(dirs):
    (dirs["sources"] / "b.toml").write_text(
        'reader = "jsonl"\npath = "/tmp"\nrollup = { gap = "30m" }\n[map]\nts = "{a}"\nsource_id = "{b}"\n',
        encoding="utf-8")
    errs = declared.load().errors
    assert errs and errs[0].field == "rollup.gap"


# ---------------------------------------------------------------------------
#  templates and queries
# ---------------------------------------------------------------------------

def test_render_is_single_pass_so_data_is_never_expanded():
    rec = {"a": "{b}", "b": "SECRET", "opt": "x {b} y"}
    assert defs.render("{a}", rec) == "{b}"
    assert defs.render("[[ {opt} ]]{a}", rec) == " x {b} y {b}"
    assert defs.render("{missing|a}", rec) == "{b}"
    assert defs.render("From {n|'someone'}[[ - {gone}]]", {}) == "From someone"


def test_prepare_query_rewrites_params_outside_strings_and_comments():
    q = "SELECT '{:since}' AS s, note FROM t -- don't :until here\nWHERE at > :since AND at <= :until"
    out = readers.prepare_query(q, "postgres", "f.toml")
    assert "'{:since}'" in out and "-- don't :until here" in out
    assert out.count("%(since)s") == 1 and out.count("%(until)s") == 1
    assert readers.prepare_query("SELECT 'a%b' FROM t WHERE at > :since", "postgres", "f").count("%%") == 1
    assert readers.prepare_query("SELECT 'a%b' FROM t", "sqlite", "f") == "SELECT 'a%b' FROM t", "sqlite has no % escaping"


@pytest.mark.parametrize("bad", ["DELETE FROM t", "SELECT 1; DROP TABLE t", "SELECT :other FROM t",
                                 "UPDATE t SET a = 1"])
def test_prepare_query_refuses_anything_but_one_read(bad):
    with pytest.raises(DefError):
        readers.prepare_query(bad, "postgres", "f.toml")


def test_maildir_says_which_wanted_folders_are_not_mirrored(tmp_path, caplog):
    acct = tmp_path / "gmail-1"
    for folder in ("INBOX", "Drafts"):
        (acct / folder / "cur").mkdir(parents=True)
    with caplog.at_level("INFO", logger=readers.log.name):
        readers._report_folders(acct, ("INBOX",), ("[Gmail]/Sent Mail", "Sent"))
    line = next(r.getMessage() for r in caplog.records if "not found" in r.getMessage())
    assert "[Gmail]/Sent Mail, Sent" in line and "INBOX" not in line.split("folders present")[0]
    assert "Drafts, INBOX" in line


def test_maildir_is_quiet_when_every_wanted_folder_exists(tmp_path, caplog):
    acct = tmp_path / "gmail-1"
    (acct / "INBOX" / "cur").mkdir(parents=True)
    (acct / "Sent" / "cur").mkdir(parents=True)
    with caplog.at_level("INFO", logger=readers.log.name):
        readers._report_folders(acct, ("INBOX",), ("Sent",))
    assert not [r for r in caplog.records if "not found" in r.getMessage()]


# ---------------------------------------------------------------------------
#  mail resumes per folder (one source watermark left Sent unread behind INBOX)
# ---------------------------------------------------------------------------

def _mail(dirs, tmp_path):
    root = tmp_path / "mail"
    G.write_mail(root)
    return define(dirs, "inbox", f"""
        name = "inbox"
        reader = "maildir"
        density = "discrete"
        tier = 3
        bank = "personal"
        why = "a test mailbox"
        show_sample = false
        path = "{root}"
    """)


def _kinds(events):
    return {e.kind for e in events}


def test_a_folder_with_nothing_stored_is_read_though_the_source_watermark_is_newer(dirs, tmp_path):
    ad = _mail(dirs, tmp_path)
    newest_inbox = datetime(2026, 11, 22, tzinfo=timezone.utc)
    # before the fix: since alone, so every Sent file (all older) stayed unread
    assert not list(ad.fetch(since=newest_inbox))
    got = list(ad.fetch(since=newest_inbox, known={"INBOX": newest_inbox}))
    assert _kinds(got) == {"sent"} and len(got) == 6


def test_a_folder_with_stored_events_resumes_where_it_stopped(dirs, tmp_path):
    ad = _mail(dirs, tmp_path)
    last = datetime(2026, 11, 22, tzinfo=timezone.utc)
    got = list(ad.fetch(since=last, known={"INBOX": last, "[Gmail]/Sent Mail": last}))
    assert got == []
    older = datetime(2026, 10, 7, tzinfo=timezone.utc)
    got = list(ad.fetch(since=last, known={"INBOX": last, "[Gmail]/Sent Mail": older}))
    assert _kinds(got) == {"sent"} and 0 < len(got) < 6


def test_events_stored_before_arrived_was_kept_fall_back_to_the_source_watermark(dirs, tmp_path):
    ad = _mail(dirs, tmp_path)
    last = datetime(2026, 11, 22, tzinfo=timezone.utc)
    assert list(ad.fetch(since=last, known={"INBOX": None, "[Gmail]/Sent Mail": None})) == []


def test_a_mail_event_keeps_when_it_arrived(dirs, tmp_path):
    ev = next(iter(_mail(dirs, tmp_path).fetch()))
    assert datetime.fromisoformat(ev.payload["arrived"]).tzinfo is not None


def test_the_worker_asks_the_store_for_each_part_and_a_reader_without_parts_for_nothing():
    from chronicle import worker

    class Cur:
        def __init__(self): self.sql = None
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql, params): self.sql, self.params = sql, params
        def fetchall(self): return [("INBOX", datetime(2026, 11, 22, tzinfo=timezone.utc)), ("Sent", None)]

    class Conn:
        def __init__(self): self.c = Cur()
        def cursor(self): return self.c

    class Parted:
        part_key = "folder"

    conn = Conn()
    assert worker._known_parts(conn, "mail", Parted()) == {
        "INBOX": datetime(2026, 11, 22, tzinfo=timezone.utc), "Sent": None}
    assert conn.c.params == ("folder", "mail", "folder")
    assert worker._known_parts(conn, "telegram", object()) is None


def test_the_mail_adapter_the_worker_builds_resumes_per_folder_too(dirs, tmp_path):
    """The worker gets `MailAdapter`, a facade over the declared adapter; it must pass the parts on
    (1.0.1 shipped without this and Sent was still never read)."""
    from chronicle.adapters.mail import MailAdapter
    root = tmp_path / "mail"
    G.write_mail(root)
    ad = MailAdapter(root)
    assert ad.part_key == "folder"
    newest_inbox = datetime(2026, 11, 22, tzinfo=timezone.utc)
    got = list(ad.fetch(since=newest_inbox, known={"INBOX": newest_inbox}))
    assert _kinds(got) == {"sent"} and len(got) == 6
