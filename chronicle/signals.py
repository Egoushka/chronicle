"""Signals: things that are unusual against his own history, no constants.

Each detector takes his history and returns a candidate or None. The yardstick
is always his own distribution (median, spread), derived at run time, so a
quiet month is judged against his quiet months. Classes (spec LM-4):
contact gap per person, spend against his median month, sleep against his
baseline, coding gap, agent gap, board items done, and awaiting-reply: a human
wrote and the wait has outlasted what is normal for him (his reply latencies).
"""

from __future__ import annotations

import logging
from itertools import pairwise
import re
import statistics
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from . import defs, signal_defs


@dataclass
class Signal:
    kind: str            # a signal definition's name: contact-gap, spend, sleep, coding-gap, agent-gap, board-done, awaiting-reply, or his own
    subject: str         # person, category, source
    at: datetime         # when it became true: the cursor orders on this
    detail: str
    value: float
    baseline: float
    evidence: list[int]  # event ids; erasure follows these
    ref: str = ""        # tells apart two signals of one subject and day (two threads from one sender)
    label: str = ""      # the title a definition's template produced; empty for the built-in wording

    @property
    def key(self) -> str:
        base = f"{self.kind}:{self.subject}:{self.at.date().isoformat()}"
        return f"{base}:{self.ref}" if self.ref else base

    @property
    def title(self) -> str:
        if self.label:
            return self.label
        return {"contact-gap": f"Silent with {self.subject}", "spend": f"Big spend in {self.subject}",
                "sleep": f"Short night on {self.subject}",
                "coding-gap": f"No coding ({self.subject})",
                "agent-gap": "No agent sessions", "board-done": f"Done: {self.subject}",
                "awaiting-reply": f"{self.subject} is waiting for your reply"}.get(self.kind, self.kind)


def _midnight(d: date) -> datetime:
    return datetime.combine(d, time.min, tzinfo=UTC)


def _spread(xs: list[float]) -> float:
    """Median absolute deviation, scaled to be comparable with a stdev."""
    m = statistics.median(xs)
    return 1.4826 * statistics.median(abs(x - m) for x in xs)


def _outlier(value: float, history: list[float], high: bool) -> bool:
    """Beyond everything he has done before AND beyond median + spread.

    Needs history to mean anything: with fewer than 3 points there is no
    baseline, so say nothing rather than guess.
    """
    if len(history) < 3:
        return False
    med, spread = statistics.median(history), _spread(history)
    if high:
        return value > max(history) and value > med + 2 * spread
    return value < min(history) and value < med - 2 * spread


def contact_gap(person: str, message_days: list[date], now: datetime,
                evidence: list[int] | None = None) -> Signal | None:
    """Silent with someone for longer than any previous gap with them."""
    days = sorted(set(message_days))
    if len(days) < 4:
        return None
    gaps = [(b - a).days for a, b in zip(days, days[1:])]
    quiet = (now.date() - days[-1]).days
    if not _outlier(quiet, [float(g) for g in gaps], high=True):
        return None
    # Anchored where the gap first passed his longest, not at `now`: the cursor
    # orders on `at`, so a growing silence must not look new on every poll.
    return Signal("contact-gap", person, _midnight(days[-1] + timedelta(max(gaps) + 1)),
                  f"no contact with {person} for {quiet} days; the longest "
                  f"gap before was {max(gaps)}",
                  quiet, float(statistics.median(gaps)), evidence or [])


def spend(month: str, total: float, previous_months: list[float], at: datetime,
          evidence: list[int] | None = None) -> Signal | None:
    """A month's spend above every earlier month and well above his median."""
    if not _outlier(total, previous_months, high=True):
        return None
    med = statistics.median(previous_months)
    return Signal("spend", month, at,
                  f"spent {total:.0f} in {month}; his median month is {med:.0f}",
                  total, med, evidence or [])


def sleep(day: date, hours: float, history: list[float],
          evidence: list[int] | None = None) -> Signal | None:
    """A night shorter than any earlier night and well under his median."""
    if not _outlier(hours, history, high=False):
        return None
    med = statistics.median(history)
    return Signal("sleep", day.isoformat(), _midnight(day),
                  f"slept {hours:.1f} h on {day}; his median night is {med:.1f} h",
                  hours, med, evidence or [])


def coding_gap(source: str, active_days: list[date], now: datetime,
               evidence: list[int] | None = None) -> Signal | None:
    """No coding for longer than any earlier break."""
    days = sorted(set(active_days))
    if len(days) < 4:
        return None
    gaps = [float((b - a).days) for a, b in zip(days, days[1:])]
    quiet = (now.date() - days[-1]).days
    if not _outlier(float(quiet), gaps, high=True):
        return None
    return Signal("coding-gap", source, _midnight(days[-1] + timedelta(int(max(gaps)) + 1)),
                  f"no coding for {quiet} days; the longest earlier break was "
                  f"{int(max(gaps))}", float(quiet), statistics.median(gaps),
                  evidence or [])


def agent_gap(active_days: list[date], now: datetime,
              evidence: list[int] | None = None) -> Signal | None:
    """No agent session for longer than any earlier break (the coding gap, over `sessions`)."""
    days = sorted(set(active_days))
    if len(days) < 4:
        return None
    gaps = [float((b - a).days) for a, b in zip(days, days[1:])]
    quiet = (now.date() - days[-1]).days
    if not _outlier(float(quiet), gaps, high=True):
        return None
    return Signal("agent-gap", "sessions", _midnight(days[-1] + timedelta(int(max(gaps)) + 1)),
                  f"no agent session for {quiet} days; the longest earlier break was "
                  f"{int(max(gaps))}", float(quiet), statistics.median(gaps), evidence or [])


@dataclass
class MailEvent:
    """One mail event reduced to what the reply detector needs (no text, no subject)."""
    event_id: int
    node: str            # the message's own id (`source_id`)
    refs: list[str]      # ids of the messages it answers, same hash domain
    ts: datetime
    sent: bool           # he wrote it
    sender: str          # inbound: who wrote; sent: his own address
    name: str = ""


def _ago(seconds: float) -> str:
    h = seconds / 3600
    return f"{h:.0f} h" if h < 48 else f"{h / 24:.0f} days"


def awaiting_reply(mails: list[MailEvent], now: datetime, kind: str = "awaiting-reply",
                   wording: Callable[[dict], tuple[str, str]] | None = None) -> list[Signal]:
    """Threads where a person wrote and he has not answered for longer than he normally takes.

    Threads join on message ids (In-Reply-To/References), so a reply that
    quotes an earlier message of the thread still counts. His yardstick is his
    own past reply latencies (an inbound message to his next message in its
    thread): that sender's if he has at least 3 of them, else everyone's;
    fewer than 3 anywhere says nothing. Beyond median + 2 spread, same as
    `_outlier`, and no longer than the slowest answer he has ever given in that
    pool: a wait past that is dormant (he has never taken so long to answer
    anyone, so it is not an open wait). The upper bound is also what keeps the
    first poll after a deploy small: `/signals` stamps every signal true now,
    so without it each unanswered thread of the backfill would arrive at once.
    `at` is when the message arrived, not when the wait crossed the line,
    because the line moves as his history grows and the key must not.

    A thread is whatever the events' `refs` join: message ids for mail, or one shared
    value (a chat id) for a source that has no ids to quote, so the same detector serves
    every source with inbound and outbound events. `wording` turns the numbers into
    (title, detail) for a definition's templates; without it the mail wording stays.
    """
    mine = {m.sender for m in mails if m.sent}
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for m in mails:
        for r in m.refs:
            parent[find(r)] = find(m.node)
        find(m.node)
    threads: dict[str, list[MailEvent]] = {}
    for m in mails:
        if m.sent or m.sender not in mine:       # mail he sent himself is not a person waiting
            threads.setdefault(find(m.node), []).append(m)

    latencies: list[tuple[str, float]] = []
    waiting: list[MailEvent] = []
    for thread in threads.values():
        pending: MailEvent | None = None
        for m in sorted(thread, key=lambda m: (m.ts, m.sent)):
            if m.sent:
                if pending is not None:
                    latencies.append((pending.sender, (m.ts - pending.ts).total_seconds()))
                pending = None
            else:
                pending = m
        if pending is not None:
            waiting.append(pending)

    out = []
    for m in waiting:
        pool = [s for who, s in latencies if who == m.sender]
        whose = "them"
        if len(pool) < 3:
            pool, whose = [s for _, s in latencies], "anyone"
        wait = (now - m.ts).total_seconds()
        if len(pool) < 3 or wait <= statistics.median(pool) + 2 * _spread(pool) or wait > max(pool):
            continue
        usual = statistics.median(pool)
        who = m.name or m.sender
        title, detail = "", (f"{who} wrote {_ago(wait)} ago and has had no reply from you; "
                             f"you usually answer {whose} within {_ago(usual)}")
        if wording:
            title, detail = wording({"subject": who, "who": who, "ago": _ago(wait), "usual": _ago(usual),
                                     "whose": whose, "wait": wait / 3600, "name": kind})
        out.append(Signal(kind, who, m.ts, detail, wait / 3600, usual / 3600, [m.event_id],
                          ref=m.node, label=title))
    return out


def after_cursor(signals: list[Signal], cursor: datetime | None) -> list[Signal]:
    """Candidates newer than the cursor, oldest first, so a consumer can resume."""
    out = [s for s in signals if cursor is None or s.at > cursor]
    return sorted(out, key=lambda s: s.at)


RAISED_TABLE = ("CREATE TABLE IF NOT EXISTS signal_raised "
                "(id text PRIMARY KEY, raised_at timestamptz NOT NULL DEFAULT now())")


def raised(q, found: list[Signal], cursor: datetime | None) -> list[dict]:
    """The spec's `/signals` rows: `at` is when chronicle FIRST raised the signal.

    A signal's own date can lie in the past (a source that syncs late, a gap
    anchored where it first passed the longest one), so a cursor on that date
    would skip it. The first call that sees an id stamps it in `signal_raised`;
    the stamp only grows, so every signal arrives after the cursor that
    preceded it. `>=` re-sends the tie at the cursor; the consumer upserts.
    """
    q(RAISED_TABLE)
    by_id = {s.key: s for s in found}
    if by_id:
        q("INSERT INTO signal_raised (id) SELECT unnest(%s::text[]) ON CONFLICT DO NOTHING RETURNING id",
          (list(by_id),))
    rows = q("""SELECT id, raised_at FROM signal_raised
                WHERE id = ANY(%s) AND (%s::timestamptz IS NULL OR raised_at >= %s::timestamptz)
                ORDER BY raised_at, id""", (list(by_id), cursor, cursor)) if by_id else []
    return [{"id": i, "kind": by_id[i].kind, "at": at.isoformat(), "title": by_id[i].title,
             "detail": f"{by_id[i].detail} (dated {by_id[i].at.date().isoformat()})", "url": ""}
            for i, at in rows]


def parse_cursor(text: str | None) -> datetime | None:
    if not text:
        return None
    d = datetime.fromisoformat(text)
    return d if d.tzinfo else d.replace(tzinfo=UTC)


# --- collection: SQL feeds the detectors above ------------------------------
# `q(sql, params) -> rows` is the api's reader, passed in so this module needs
# no connection of its own and tests can hand it a fake. What to look at and how to
# word it comes from the signal definitions (`signal_defs`), shipped and user's.

log = logging.getLogger("chronicle.signals")


def gap_signal(kind: str, subject: str, active_days: list[date], now: datetime,
               evidence: list[int] | None, title: str, detail: str) -> Signal | None:
    """The generic gap rule: quiet for longer than any earlier break (the three gap
    detectors above are this with their own words). Titles and details are templates."""
    days = sorted(set(active_days))
    if len(days) < 4:
        return None
    gaps = [float((b - a).days) for a, b in pairwise(days)]
    quiet = (now.date() - days[-1]).days
    if not _outlier(float(quiet), gaps, high=True):
        return None
    longest = int(max(gaps))
    names = {"subject": subject, "quiet": quiet, "longest": longest,
             "usual": statistics.median(gaps), "name": kind}
    # anchored where the gap first passed his longest, not at `now` (see contact_gap)
    return Signal(kind, subject, _midnight(days[-1] + timedelta(longest + 1)),
                  defs.render(detail, names), float(quiet), float(statistics.median(gaps)),
                  evidence or [], label=defs.render(title, names))


def _esc(sql: str) -> str:
    return sql.replace("%", "%%")


def _scope(d, params: bool = False) -> str:
    """`source = 'x' AND kind IN (...) AND <where clauses>`: the events a definition looks at."""
    parts = [f"source = {defs.sql_literal(d.source)}"]
    if d.kind:
        parts.append(f"kind IN ({', '.join(defs.sql_literal(k) for k in d.kind)})")
    parts += [defs.clause_sql(c) for c in d.where]
    sql = " AND ".join(parts)
    return _esc(sql) if params else sql


def _json_field(path: str) -> str:
    """`payload.refs` -> `payload->'refs'` (the value as JSON, not text)."""
    defs.sql_field(path)
    head, *rest = path.split(".")
    return head if not rest else head + "".join(f"->'{p}'" for p in rest)


def _nest(path: str, value) -> dict:
    out: dict = value
    for part in reversed(path.split(".")):
        out = {part: out}
    return out


def _run_gap(d, q, now: datetime) -> list[Signal | None]:
    where = _scope(d)
    if d.group:
        key, label = defs.sql_field(d.group), defs.sql_field(d.label or d.group)
        rows = q(f"SELECT {key}, max({label}), array_agg(DISTINCT ts::date), max(event_id) "
                 f"FROM event WHERE {where} GROUP BY {key}")
        return [gap_signal(d.name, title or chat, list(days), now, [last_id], d.title, d.detail)
                for chat, title, days, last_id in rows]
    if d.evidence:
        rows = q(f"SELECT DISTINCT ts::date, max(event_id) FROM event WHERE {where} GROUP BY 1")
        return [gap_signal(d.name, d.subject or d.source, [r[0] for r in rows], now,
                           [rows[-1][1]] if rows else [], d.title, d.detail)]
    rows = q(f"SELECT DISTINCT ts::date FROM event WHERE {where}")
    return [gap_signal(d.name, d.subject or d.source, [r[0] for r in rows], now, None, d.title, d.detail)]


def _extract_sql(d) -> tuple[str, int]:
    """The value template as SQL over the pattern's groups, and how many `%s` it took."""
    n = 0

    def group(m):
        nonlocal n
        n += 1
        return f"(regexp_match(text, %s))[{m[1]}]::numeric"
    return re.sub(r"\{(\d+)\}", group, d.extract["value"]), n


def _run_outlier(d, q, now: datetime) -> list[Signal | None]:
    high = d.direction == "high"
    month = d.period == "month"
    day = f"({defs.sql_field(d.day_from)})::date" if d.day_from else "ts::date"
    if d.extract:
        expr, n = _extract_sql(d)
        pat = d.extract["pattern"]
        rows = q(f"SELECT {day}, {expr}, event_id FROM event WHERE {_scope(d, True)} AND text ~ %s "
                 "ORDER BY 1", (pat,) * (n + 1))
    else:
        total = f"sum(abs(({defs.sql_field(d.value_field)})::float))"
        if month:
            rows = q(f"SELECT to_char(ts, 'YYYY-MM'), {total}, max(event_id), max(ts) "
                     f"FROM event WHERE {_scope(d)} GROUP BY 1 ORDER BY 1")
        else:
            rows = q(f"SELECT {day}, {total}, max(event_id) FROM event WHERE {_scope(d)} "
                     "GROUP BY 1 ORDER BY 1")
    if len(rows) < 2:
        return []
    key, value, eid, *rest = rows[-1]
    history = [float(r[1]) for r in rows[:-1]]
    value = float(value)
    if not _outlier(value, history, high):
        return []
    subject = key if isinstance(key, str) else key.isoformat()
    at = rest[0] if month and rest else _midnight(key)
    base = statistics.median(history)
    names = {"subject": subject, "value": value, "baseline": base, "name": d.name}
    return [Signal(d.name, subject, at, defs.render(d.detail, names), value, base, [eid],
                   label=defs.render(d.title, names))]


def _run_awaiting(d, q, now: datetime) -> list[Signal | None]:
    link = _json_field(d.refs) if d.refs else defs.sql_field(d.thread)
    who = defs.sql_field(d.who) if d.who else "NULL::text"
    rows = q(f"SELECT event_id, source_id, ts, {defs.sql_field(d.mine.field)}, actor, {who}, {link} "
             f"FROM event WHERE {_scope(d)} ORDER BY ts")
    mails = []
    for eid, sid, ts, mine, actor, name, ref in rows:
        sent = defs.eval_clause(d.mine, _nest(d.mine.field, mine))
        refs = list(ref or []) if d.refs else ([str(ref)] if ref else [])
        mails.append(MailEvent(eid, sid, refs, ts, sent, actor or "", name or ""))

    def wording(names: dict) -> tuple[str, str]:
        return defs.render(d.title, names), defs.render(d.detail, names)
    return awaiting_reply(mails, now, d.name, wording)


def _run_latest(d, q, now: datetime) -> list[Signal | None]:
    where = _scope(d)
    subject = defs.sql_field(d.subject_from) if d.subject_from else "NULL::text"
    rows = q(f"SELECT {subject}, ts, event_id FROM event WHERE {where} "
             f"AND ts >= (SELECT max(ts)::date FROM event WHERE {where}) ORDER BY ts")
    out: list[Signal | None] = []
    for title, ts, eid in rows:
        names = {"subject": title or d.subject or d.name, "name": d.name}
        out.append(Signal(d.name, names["subject"], ts, defs.render(d.detail, names), 1.0, 0.0, [eid],
                          label=defs.render(d.title, names)))
    return out


_RULES = {"gap": _run_gap, "outlier": _run_outlier, "awaiting": _run_awaiting, "latest": _run_latest}


def collect(q, now: datetime) -> list[Signal]:
    """Every enabled signal definition over his history. A definition of his own that fails
    (a typo in a field, a source with no such column) is logged and skipped: one bad file must
    not take `/signals` down. A shipped one is not shielded; a failure there is a bug."""
    out: list[Signal | None] = []
    for d in signal_defs.active():
        if d.shipped:
            out.extend(_RULES[d.rule](d, q, now))
            continue
        try:
            out.extend(_RULES[d.rule](d, q, now))
        except Exception:
            log.exception("signal definition %s (%s) failed; skipped", d.name, d.file)
    return [s for s in out if s]
