"""Declarative sources and signals: acceptance checks A-D, F, G of docs/specs/declarative-sources.md.

(E, the golden test, is tests/test_declarative_golden.py.) Every test builds its own
`sources.d`, `signals.d` and plugin directory under tmp_path and points the three
`CHRONICLE_*_DIR` variables at them, so nothing here touches the real /etc.
"""

from __future__ import annotations

import sqlite3
import textwrap
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

import golden_snapshot as G
from chronicle import declared, defs, doctor, signal_defs
from chronicle import signals as S
from chronicle.adapters import ADAPTERS
from chronicle.adapters.mail import MailAdapter
from chronicle.sources import BY_SOURCE

UTC = timezone.utc
SINCE = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def dirs(tmp_path, monkeypatch):
    d = {"sources": tmp_path / "sources.d", "signals": tmp_path / "signals.d",
         "plugins": tmp_path / "plugins"}
    for p in d.values():
        p.mkdir()
    monkeypatch.setenv("CHRONICLE_SOURCES_DIR", str(d["sources"]))
    monkeypatch.setenv("CHRONICLE_SIGNALS_DIR", str(d["signals"]))
    monkeypatch.setenv("CHRONICLE_PLUGINS_DIR", str(d["plugins"]))
    declared.reset()
    yield d
    declared.reset()


def put(path: Path, text: str) -> Path:
    path.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
#  A. a maildir definition ingests with no Python change
# ---------------------------------------------------------------------------

MAILDIR_DEF = """
    name = "inbox"
    reader = "maildir"
    density = "discrete"
    tier = 3
    bank = "personal"
    why = "a test mailbox"
    show_sample = false
    path = "{root}"
    {extra}
"""


def test_a_maildir_definition_equals_the_mail_adapter(tmp_path, dirs):
    root = tmp_path / "mail"
    G.write_mail(root)
    put(dirs["sources"] / "inbox.toml", MAILDIR_DEF.format(root=root, extra=""))
    reg = declared.load()
    assert not reg.errors, reg.errors
    assert "inbox" in ADAPTERS and BY_SOURCE["inbox"].tier == 3

    got = [G.event_dict(e) for e in declared.build("inbox").fetch(since=SINCE)]
    want = [G.event_dict(e) for e in MailAdapter(root).fetch(since=SINCE)]
    assert got and {e["source"] for e in got} == {"inbox"}
    for e in got:
        e["source"] = "mail"
    assert got == want
    assert {e["kind"] for e in got} == {"message", "sent"}, "sent folders are read as well"


def test_a_definition_fields_are_the_mail_knobs(tmp_path, dirs):
    root = tmp_path / "mail"
    G.write_mail(root)
    extra = 'exclude_senders = ["deals@"]\nsent_folders = []\nfolders = ["INBOX"]'
    put(dirs["sources"] / "inbox.toml", MAILDIR_DEF.format(root=root, extra=extra))
    declared.load()
    events = list(declared.build("inbox").fetch(since=SINCE))
    assert events and all(e.kind == "message" for e in events)
    assert not any("deals@" in e.actor for e in events)
    full = list(MailAdapter(root, sent_folders=()).fetch(since=SINCE))
    assert len(events) < len(full) + 1


def test_a_the_shipped_mail_definition_is_the_mail_policy():
    declared.load()
    p = BY_SOURCE["mail"]
    assert p.tier.name == "ARTIFACT" and p.bank == "personal" and "sent folders" in p.why
    assert ADAPTERS["mail"] is MailAdapter


def test_a_mail_env_variables_still_configure_the_shipped_definition(tmp_path, monkeypatch):
    root = tmp_path / "mail"
    G.write_mail(root)
    monkeypatch.setenv("MAIL_MAILDIR", str(root))
    monkeypatch.setenv("MAIL_EXCLUDE_SENDERS", "ann@")
    declared.load()
    ad = doctor.build("mail")
    events = list(ad.fetch(since=SINCE))
    assert events and not any("ann@" in e.actor for e in events if e.kind == "message")
    monkeypatch.delenv("MAIL_MAILDIR")
    assert doctor.build("mail") is None, "unset path means not configured, as before"


# ---------------------------------------------------------------------------
#  B. a sqlite source defined only in TOML
# ---------------------------------------------------------------------------

def _notes_db(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, created TEXT, body TEXT, topic TEXT)")
    con.executemany("INSERT INTO notes VALUES (?,?,?,?)", [
        (1, "2026-03-01T09:00:00+00:00", "first note", "garden"),
        (2, "2026-03-02T10:30:00+00:00", "second note", "garden"),
        (3, "2026-03-05T08:00:00+00:00", "third note", "boat")])
    con.commit()
    return con


NOTES_DEF = """
    name = "notes"
    reader = "sqlite"
    density = "discrete"
    tier = 4
    why = "a notes app"
    path = "{db}"
    ts_storage = "iso"
    query = "SELECT id, created, body, topic FROM notes WHERE created > :since ORDER BY created"

    [map]
    ts = "{{created}}"
    source_id = "{{id}}"
    thread_key = "notes:{{topic}}"
    text = "{{topic}}: {{body}}"
    kind = "note"
"""


def test_b_sqlite_source_in_toml_ingests_and_resumes_without_duplicates(tmp_path, dirs):
    db = tmp_path / "notes.db"
    con = _notes_db(db)
    put(dirs["sources"] / "notes.toml", NOTES_DEF.format(db=db))
    assert not declared.load().errors
    ad = declared.build("notes")

    first = list(ad.fetch())
    assert [e.source_id for e in first] == ["1", "2", "3"]
    assert first[0].ts == datetime(2026, 3, 1, 9, tzinfo=UTC)
    assert first[0].thread_key == "notes:garden" and first[2].thread_key == "notes:boat"
    assert first[0].text == "garden: first note" and first[0].kind == "note"

    mark = max(e.watermark_ts for e in first)
    assert list(ad.fetch(since=mark)) == [], "a second ingest from the watermark reads nothing new"
    con.execute("INSERT INTO notes VALUES (4, '2026-03-09T12:00:00+00:00', 'fourth note', 'boat')")
    con.commit()
    again = list(ad.fetch(since=mark))
    assert [e.source_id for e in again] == ["4"]
    keys = [e.dedupe_key() for e in first + again]
    assert len(keys) == len(set(keys))


@pytest.mark.parametrize("storage, stored", [
    ("space", lambda d: d.isoformat(sep=" ")),
    ("epoch", lambda d: int(d.timestamp())),
    ("epoch_ms", lambda d: int(d.timestamp() * 1000))])
def test_b_the_reader_binds_since_in_the_columns_own_format(tmp_path, dirs, storage, stored):
    db = tmp_path / "x.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (id INTEGER, at, body TEXT)")
    for i, day in enumerate((1, 2, 3), 1):
        con.execute("INSERT INTO t VALUES (?,?,?)", (i, stored(datetime(2026, 3, day, 9, tzinfo=UTC)), f"b{i}"))
    con.commit()
    put(dirs["sources"] / "t.toml", f"""
        name = "t"
        reader = "sqlite"
        density = "discrete"
        tier = 4
        why = "x"
        path = "{db}"
        ts_storage = "{storage}"
        query = "SELECT id, at, body FROM t WHERE at > :since ORDER BY at"
        [map]
        ts = "{{at}}"
        source_id = "{{id}}"
        text = "{{body}}"
        thread_key = "t"
        """)
    assert not declared.load().errors
    ad = declared.build("t")
    assert [e.source_id for e in ad.fetch(since=datetime(2026, 3, 1, 9, tzinfo=UTC))] == ["2", "3"]
    assert [e.source_id for e in ad.fetch(since=datetime(2026, 3, 2, 10, tzinfo=UTC))] == ["3"]


def test_b_rollup_is_declared_and_closes_spans_at_a_derived_gap(tmp_path, dirs):
    db = tmp_path / "beats.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE beats (at TEXT, project TEXT)")
    t0 = datetime(2026, 3, 1, 9, tzinfo=UTC)
    stamps = [t0 + timedelta(minutes=m) for m in (0, 2, 4, 6, 8, 300, 302, 304, 306)]
    stamps += [t0 + timedelta(days=2, minutes=m) for m in (0, 2, 4, 6)]
    con.executemany("INSERT INTO beats VALUES (?, 'p')", [(s.isoformat(),) for s in stamps])
    con.commit()
    put(dirs["sources"] / "beats.toml", f"""
        name = "beats"
        reader = "sqlite"
        density = "telemetry"
        tier = 2
        why = "heartbeats"
        path = "{db}"
        ts_storage = "iso"
        query = "SELECT at, project FROM beats WHERE at > :since ORDER BY at"
        rollup = {{ gap = "derived", by = "{{project}}" }}
        [map]
        ts = "{{start}}"
        watermark = "{{end}}"
        source_id = "beats:{{group}}:{{start}}"
        thread_key = "beats:{{group}}"
        kind = "session"
        text = "{{count}} beats on {{group}}"
        """)
    assert not declared.load().errors
    ad = declared.build("beats")
    spans = list(ad.fetch(until=t0 + timedelta(days=30)))
    assert len(spans) == 3, [(e.ts, e.watermark_ts) for e in spans]
    assert all(e.watermark_ts > e.ts for e in spans), "fact 5: the watermark is the span end"
    assert list(ad.fetch(since=spans[-1].watermark_ts, until=t0 + timedelta(days=30))) == []


# ---------------------------------------------------------------------------
#  C. an awaiting signal in TOML for a telegram-shaped source
# ---------------------------------------------------------------------------

TG_AWAITING = """
    name = "telegram-awaiting"
    rule = "awaiting"
    source = "telegram"
    kind = ["message"]
    mine = "payload.direction = 'sent'"
    thread = "thread_key"
    who = "payload.chat_title"
    title = "{who} is waiting for your reply on Telegram"
    detail = "{who} wrote {ago} ago and you have not answered; you usually answer {whose} within {usual}"
"""


def _telegram_rows(now: datetime):
    """Four answered exchanges in chat c1 (answers after 1,2,3,4 hours) and one unanswered 30 h ago."""
    rows, n = [], 0
    base = now - timedelta(days=40)
    for i, wait in enumerate((1, 2, 3, 4, 100)):
        t = base + timedelta(days=3 * i)
        n += 1
        rows.append((n, f"c1:{n}", t, "received", "u1", "Олена", "c1"))
        n += 1
        rows.append((n, f"c1:{n}", t + timedelta(hours=wait), "sent", "me", "Олена", "c1"))
    n += 1
    rows.append((n, f"c1:{n}", now - timedelta(hours=30), "received", "u1", "Олена", "c1"))
    return rows


def _tg_q(now, seen):
    rows = _telegram_rows(now)

    def q(sql, params=()):
        seen.append(sql)
        if "CREATE TABLE" in sql:
            return []
        if "INSERT INTO signal_raised" in sql:
            return []
        if "FROM signal_raised" in sql:
            return [(i, now) for i in params[0]]
        if "source = 'telegram'" in sql and "'message'" in sql and "payload->>'direction'" in sql:
            return rows
        return []
    return q


def test_c_awaiting_defined_only_in_toml_raises_on_signals(dirs):
    now = datetime(2026, 12, 7, 12, tzinfo=UTC)
    seen: list[str] = []
    assert not [s for s in S.collect(_tg_q(now, seen), now) if s.kind == "telegram-awaiting"]
    put(dirs["signals"] / "telegram-awaiting.toml", TG_AWAITING)
    found = [s for s in S.collect(_tg_q(now, seen), now) if s.kind == "telegram-awaiting"]
    assert len(found) == 1
    sig = found[0]
    assert sig.subject == "Олена" and sig.title == "Олена is waiting for your reply on Telegram"
    assert "wrote 30 h ago" in sig.detail and "you usually answer them within" in sig.detail
    rows = S.raised(_tg_q(now, seen), found, None)
    assert [r["kind"] for r in rows] == ["telegram-awaiting"] and rows[0]["title"] == sig.title


def test_c_names_and_counts_only_the_definition_cannot_ask_for_message_text(dirs):
    put(dirs["signals"] / "bad.toml", TG_AWAITING.replace("{who} wrote", "{text} wrote"))
    errs = signal_defs.load().errors
    assert errs and errs[0].field == "detail" and "text" in errs[0].message


# ---------------------------------------------------------------------------
#  D. invalid definitions fail doctor, and a definition can disable a shipped signal
# ---------------------------------------------------------------------------

BAD = {
    "unknown-field": ("sources", "name = 'x'\nreader = 'sqlite'\ncolour = 'red'\n", "colour"),
    "literal-secret": ("sources", "name = 'pg'\nreader = 'postgres'\ndsn = 'postgres://u:hunter2@h/db'\n", "dsn"),
    "literal-token": ("sources", "name = 'api'\nreader = 'http-json'\n"
                                 "url = 'https://x.example/api'\ntoken = 'ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8" + "'\n",
                      "token"),
    "numeric-threshold": ("signals", "name = 'quiet'\nrule = 'gap'\nsource = 'telegram'\ndays = 30\n", "days"),
    "numeric-comparison": ("signals", "name = 'big'\nrule = 'outlier'\nsource = 'firefly'\n"
                                      "where = [\"payload.amount > 100\"]\n", "where"),
    "missing-env": ("sources", "name = 'pg2'\nreader = 'postgres'\ndsn_env = 'CHRONICLE_TEST_NOT_SET'\n"
                               "query = 'SELECT 1 WHERE :since IS NOT NULL'\n"
                               "[map]\nts = '{at}'\nsource_id = '{id}'\n", "dsn_env"),
}


@pytest.mark.parametrize("case", sorted(BAD))
def test_d_an_invalid_definition_fails_doctor_and_names_file_and_field(case, dirs, capsys, monkeypatch):
    where, body, field = BAD[case]
    monkeypatch.delenv("CHRONICLE_TEST_NOT_SET", raising=False)
    f = dirs[where] / f"{case}.toml"
    put(f, body)
    code = doctor.main([])
    out = capsys.readouterr().out
    assert code != 0, out
    assert f.name in out and field in out, out


def test_d_a_valid_tree_passes_doctor(dirs, capsys):
    put(dirs["signals"] / "fine.toml", TG_AWAITING)
    assert doctor.main([]) == 0, capsys.readouterr().out


def test_d_a_definition_can_disable_a_shipped_signal(dirs):
    mails = []
    now = datetime(2026, 11, 22, tzinfo=UTC)
    before = {s.kind for s in S.collect(G.fake_q(mails), now)}
    assert "spend" in before and "sleep" in before
    put(dirs["signals"] / "spend.toml", 'name = "spend"\nenabled = false\n')
    after = {s.kind for s in S.collect(G.fake_q(mails), now)}
    assert "spend" not in after and "sleep" in after


def test_d_a_user_file_with_a_shipped_name_overrides_it(dirs):
    now = datetime(2026, 11, 22, tzinfo=UTC)
    shipped = signal_defs.shipped()["sleep"]
    put(dirs["signals"] / "sleep.toml", f"""
        name = "sleep"
        rule = "outlier"
        source = "oura"
        kind = ["sleep"]
        period = "day"
        day_from = "payload.day"
        direction = "low"
        extract = {{ pattern = {shipped.extract_pattern!r}, value = "{{1}} + {{2}} / 60.0" }}
        title = "Rough night: {{subject}}"
        detail = "slept {{value:fixed=1}} h on {{subject}}"
        """)
    found = [s for s in S.collect(G.fake_q([]), now) if s.kind == "sleep"]
    assert found and found[0].title == "Rough night: 2026-12-06"
    assert found[0].detail == "slept 3.0 h on 2026-12-06"


# ---------------------------------------------------------------------------
#  F. a drop-in plugin
# ---------------------------------------------------------------------------

PLUGIN = '''
from datetime import datetime, timezone

from chronicle.adapters.base import Adapter, Density, SourceEvent, register


@register
class Weather(Adapter):
    source = "weather"
    density = Density.DISCRETE
    tier = 4
    why = "a drop-in plugin"

    def fetch(self, since=None, until=None):
        for day in (1, 2):
            yield SourceEvent(source="weather", source_id=f"d{day}",
                              ts=datetime(2026, 5, day, tzinfo=timezone.utc),
                              text="rain", thread_key="weather")
'''


def test_f_a_drop_in_plugin_is_listed_by_doctor_and_ingests(dirs, capsys):
    put(dirs["plugins"] / "weather.py", PLUGIN)
    reg = declared.load()
    assert not reg.errors and "weather" in reg.plugins
    assert "weather" in ADAPTERS and BY_SOURCE["weather"].tier.name == "AMBIENT"
    assert [e.source_id for e in declared.build("weather").fetch()] == ["d1", "d2"]

    assert doctor.main(["--tier", "4"]) == 0
    out = capsys.readouterr().out
    assert "weather" in out and "plugin" in out
    declared.load()                          # loading twice must not raise "duplicate adapter"
    assert "weather" in ADAPTERS


def test_f_a_broken_plugin_is_reported_and_does_not_stop_the_others(dirs, capsys):
    put(dirs["plugins"] / "a_broken.py", "raise RuntimeError('nope')\n")
    put(dirs["plugins"] / "weather.py", PLUGIN)
    reg = declared.load()
    assert "weather" in ADAPTERS
    assert any(e.file.endswith("a_broken.py") for e in reg.errors)
    assert doctor.main(["--tier", "4"]) != 0
    assert "a_broken.py" in capsys.readouterr().out


# ---------------------------------------------------------------------------
#  G. doctor --discover
# ---------------------------------------------------------------------------

def test_g_discover_writes_starter_files_that_validate(tmp_path, dirs, capsys):
    tree = tmp_path / "mnt"
    G.write_mail(tree / "mail")
    (tree / "data").mkdir()
    _notes_db(tree / "data" / "notes.db").close()
    (tree / "data" / "empty.db").write_bytes(b"")
    code = doctor.main(["--discover", "--root", str(tree)])
    out = capsys.readouterr().out
    assert code == 0, out
    written = sorted(p.name for p in dirs["sources"].glob("*.toml"))
    assert len(written) == 2, written
    assert not declared.load().errors
    names = set(declared.load().sources)
    assert any(n.startswith("maildir-") or n == "mail-2" or "mail" in n for n in names)
    for f in written:
        assert f in out
    # the sqlite starter works as written
    sqlite_def = next(s for s in declared.load().sources.values() if s.reader == "sqlite")
    events = list(declared.build(sqlite_def.name).fetch())
    assert [e.text for e in events] and all(e.thread_key for e in events)
    assert doctor.main(["--tier", "4"]) == 0, capsys.readouterr().out


def test_g_discover_never_overwrites(tmp_path, dirs, capsys):
    tree = tmp_path / "mnt"
    G.write_mail(tree / "mail")
    assert doctor.main(["--discover", "--root", str(tree)]) == 0
    f = next(dirs["sources"].glob("*.toml"))
    f.write_text("# mine\n" + f.read_text(encoding="utf-8"), encoding="utf-8")
    before = f.read_text(encoding="utf-8")
    capsys.readouterr()
    assert doctor.main(["--discover", "--root", str(tree)]) == 0
    assert f.read_text(encoding="utf-8") == before
    assert len(list(dirs["sources"].glob("*.toml"))) == 1, "a source already defined is not defined twice"


# ---------------------------------------------------------------------------
#  the filter grammar and the template language
# ---------------------------------------------------------------------------

def test_filter_clauses_evaluate_and_become_sql():
    rec = {"h": {"precedence": "Bulk", "auto_submitted": ""}, "n": 3, "tags": ["a", "Bee"]}
    ev = lambda t: defs.eval_clause(defs.parse_clause(t), rec)
    assert ev("h.precedence in ['bulk', 'list']")
    assert not ev("h.auto_submitted not in ['', 'no']")
    assert ev("h.list_unsubscribe missing") and ev("h.precedence exists")
    assert ev("tags contains 'bee'") and ev("h.precedence ~ '^bu'") and ev("n >= 3")
    sql = defs.clause_sql(defs.parse_clause("payload.direction = 'sent'"))
    assert sql == "payload->>'direction' = 'sent'"
    assert defs.clause_sql(defs.parse_clause("kind in ['a', 'b']")) == "kind IN ('a', 'b')"
    assert defs.sql_literal("o'brien") == "'o''brien'"
    for bad in ("nonsense", "kind ~ '('", "payload.x in 'a'", "h.x exists 3"):
        with pytest.raises(defs.DefError):
            defs.parse_clause(bad, "f.toml", "filter")
    with pytest.raises(ValueError):
        defs.clause_sql(defs.parse_clause("secret_col = 'x'"))


def test_templates_fill_fall_back_and_drop_empty_optional_parts():
    rec = {"name": "", "addr": "a@x", "subject": "Hi", "snippet": "", "n": 2.4, "tags": ["p", "q"]}
    assert defs.render("From {name|addr}: {subject}[[ - {snippet}]]", rec) == "From a@x: Hi"
    rec["snippet"] = "more"
    assert defs.render("From {name|addr}: {subject}[[ - {snippet}]]", rec) == "From a@x: Hi - more"
    assert defs.render("{missing|'unknown'} {n:fixed=0} {tags} {subject:upper:trunc=1}", rec) == "unknown 2 p, q H"
    assert defs.render_value("{tags}", rec) == ["p", "q"]
    with pytest.raises(defs.DefError):
        defs.check_template("{x:nope}", "f.toml", "text")
    with pytest.raises(defs.DefError):
        defs.check_template("[[ {x}", "f.toml", "text")
