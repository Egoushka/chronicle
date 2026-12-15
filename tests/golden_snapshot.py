"""What the shipped defaults produce on fixed fixtures, as plain JSON.

`tests/golden/pre_change.json` was written by this module against the code BEFORE
the declarative-sources change (acceptance check E). The golden test builds the
same snapshot with the new code and requires it to be equal, so moving a
detector or an adapter into a definition file cannot change what it emits.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from chronicle import signals as S

NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
ME = "me@example.com"
H = timedelta(hours=1)


def _enc(o):
    if isinstance(o, (datetime, date)):
        return o.isoformat()
    if isinstance(o, (set, tuple)):
        return sorted(o) if isinstance(o, set) else list(o)
    raise TypeError(type(o))


def event_dict(e) -> dict:
    return json.loads(json.dumps({
        "source": e.source, "source_id": e.source_id, "ts": e.ts, "text": e.text,
        "actor": e.actor, "kind": e.kind, "payload": e.payload, "reply_to": e.reply_to,
        "thread_key": e.thread_key, "watermark_ts": e.watermark_ts}, default=_enc, sort_keys=True))


def signal_dict(s) -> dict:
    return json.loads(json.dumps({
        "kind": s.kind, "subject": s.subject, "at": s.at, "detail": s.detail, "value": s.value,
        "baseline": s.baseline, "evidence": s.evidence, "ref": s.ref, "key": s.key, "title": s.title},
        default=_enc, sort_keys=True))


def write_mail(root: Path) -> datetime:
    """A small mailbox: six answered threads, one open, three bulk, one excluded sender."""
    def put(folder, name, headers, body="Hello there\nsecond line\nthird line"):
        d = root / "acct" / folder / "cur"
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text("".join(f"{k}: {v}\n" for k, v in headers.items()) + "\n" + body,
                              encoding="utf-8")

    fmt = lambda dt: dt.strftime("%a, %d %b %Y %H:%M:%S +0000")
    t0 = datetime(2026, 10, 1, 9, tzinfo=timezone.utc)
    waits = [2, 3, 5, 8, 30, 40]
    for n, w in enumerate(waits):
        t = t0 + timedelta(days=2 * n)
        put("INBOX", f"{int(t.timestamp())}.{n}_1.host,U={n}:2,S",
            {"From": "Ann <ann@example.org>", "To": ME, "Subject": f"q{n}",
             "Message-ID": f"<in{n}@x>", "Date": fmt(t)})
        t2 = t + w * H
        put("[Gmail]/Sent Mail", f"{int(t2.timestamp())}.{n}_2.host,U={n}:2,S",
            {"From": ME, "To": "Ann <ann@example.org>, bob@example.org", "Subject": f"Re: q{n}",
             "Message-ID": f"<out{n}@x>", "In-Reply-To": f"<in{n}@x>",
             "References": f"<in{n}@x>", "Date": fmt(t2)}, "Thanks, will do.\n> quoted\nmore")
    wrote = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
    put("INBOX", f"{int(wrote.timestamp())}.9_1.host,U=9:2,S",
        {"From": "Ann <ann@example.org>", "To": ME, "Subject": "still   there?",
         "Message-ID": "<open@x>", "Date": fmt(wrote)}, "Are you around?\nCall me.")
    for i, extra in enumerate(({"List-Unsubscribe": "<mailto:u@x>"}, {"Precedence": "bulk"},
                               {"Auto-Submitted": "auto-generated"})):
        t = datetime(2026, 11, 10 + i, tzinfo=timezone.utc)
        put("INBOX", f"{int(t.timestamp())}.{20 + i}_1.host,U={20 + i}:2,S",
            {"From": "Deals <deals@example.net>", "To": ME, "Subject": "offer",
             "Message-ID": f"<bulk{i}@x>", "Date": fmt(t), **extra})
    t = datetime(2026, 11, 14, tzinfo=timezone.utc)
    put("INBOX", f"{int(t.timestamp())}.30_1.host,U=30:2,S",
        {"From": "Boss <boss@corp.example>", "To": ME, "Subject": "no date header"})
    return datetime(2026, 11, 22, tzinfo=timezone.utc)


def fake_q(mail_events):
    """The same fake as tests/test_signals.py's collect test, plus a mailbox."""
    every = lambda n, count, last: [last - timedelta(days=n * i) for i in range(count)]

    def q(sql, params=()):
        if "telegram" in sql:
            return [("telegram:1", "Олена", every(5, 20, date(2026, 10, 1)), 9)]
        if "firefly" in sql:
            return [("2026-07", 1000.0, 1, NOW), ("2026-08", 1100.0, 2, NOW),
                    ("2026-09", 900.0, 3, NOW), ("2026-12", 5000.0, 4, NOW)]
        if "oura" in sql:
            return [(date(2026, 12, d), 7.0 + d % 2 / 10, d) for d in range(1, 6)] + \
                   [(date(2026, 12, 6), 3.0, 99)]
        if "source = 'mail'" in sql:
            return [(i, e.source_id, e.ts, e.kind, e.actor, e.payload.get("from_name"),
                     e.payload.get("refs")) for i, e in enumerate(mail_events, 1)]
        if "board_state" in sql:
            return [("Ship the thing", NOW, 77)]
        if "turn_summary" in sql:
            return [(date(2026, 11, d), 50 + d) for d in (1, 2, 4, 5, 8, 9)]
        return [(date(2026, 12, 7) - timedelta(days=i),) for i in range(1, 30, 2)]
    return q


def snapshot(mail_adapter, mail_root: Path, wakapi, telegram) -> dict:
    since = datetime(2026, 1, 1, tzinfo=timezone.utc)
    mail = list(mail_adapter(mail_root).fetch(since=since))
    later = datetime(2026, 11, 22, tzinfo=timezone.utc)
    return {
        "mail": [event_dict(e) for e in mail],
        "wakapi": [event_dict(e) for e in wakapi.fetch()],
        "telegram": [event_dict(e) for e in telegram.fetch()],
        "signals": [signal_dict(s) for s in S.collect(fake_q(mail), later)],
        "signals_at_now": [signal_dict(s) for s in S.collect(fake_q(mail), NOW)],
    }
