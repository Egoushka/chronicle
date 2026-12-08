"""Signals: things that are unusual against his own history, no constants.

Each detector takes his history and returns a candidate or None. The yardstick
is always his own distribution (median, spread), derived at run time, so a
quiet month is judged against his quiet months. Four classes (spec LM-4):
contact gap per person, spend against his median month, sleep against his
baseline, coding gap.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone


@dataclass
class Signal:
    kind: str            # contact-gap | spend | sleep | coding-gap | agent-gap | board-done
    subject: str         # person, category, source
    at: datetime         # when it became true: the cursor orders on this
    detail: str
    value: float
    baseline: float
    evidence: list[int]  # event ids; erasure follows these

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.subject}:{self.at.date().isoformat()}"

    @property
    def title(self) -> str:
        return {"contact-gap": f"Silent with {self.subject}", "spend": f"Big spend in {self.subject}",
                "sleep": f"Short night on {self.subject}",
                "coding-gap": f"No coding ({self.subject})",
                "agent-gap": "No agent sessions", "board-done": f"Done: {self.subject}"}.get(self.kind, self.kind)


def _midnight(d: date) -> datetime:
    return datetime.combine(d, time.min, tzinfo=timezone.utc)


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
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# --- collection: SQL feeds the detectors above ------------------------------
# `q(sql, params) -> rows` is the api's reader, passed in so this module needs
# no connection of its own and tests can hand it a fake.

_NIGHT = r"^Sleep\D*(\d+)h(\d\d)"


def collect(q, now: datetime) -> list[Signal]:
    out: list[Signal | None] = []

    # contact gap: one-to-one chats only; a group's silence is not a person's.
    for chat, title, days, last_id in q("""
            SELECT thread_key, max(payload->>'chat_title'),
                   array_agg(DISTINCT ts::date), max(event_id)
            FROM event
            WHERE source = 'telegram' AND kind = 'message'
              AND payload->>'chat_type' = 'user'
            GROUP BY thread_key"""):
        out.append(contact_gap(title or chat, list(days), now, [last_id]))

    # spend: withdrawals per month; the newest month against the earlier ones.
    months = q("""
            SELECT to_char(ts, 'YYYY-MM'), sum(abs((payload->>'amount')::float)),
                   max(event_id), max(ts)
            FROM event
            WHERE source = 'firefly' AND kind = 'transaction'
              AND payload->>'type' = 'Withdrawal'
            GROUP BY 1 ORDER BY 1""")
    if len(months) > 1:
        m, total, eid, last_ts = months[-1]
        out.append(spend(m, total, [r[1] for r in months[:-1]], last_ts, [eid]))

    # sleep: the newest night against all earlier ones.
    nights = q("""
            SELECT (payload->>'day')::date,
                   (regexp_match(text, %s))[1]::int
                 + (regexp_match(text, %s))[2]::int / 60.0,
                   event_id
            FROM event
            WHERE source = 'oura' AND kind = 'sleep' AND text ~ %s
            ORDER BY 1""", (_NIGHT,) * 3)
    if len(nights) > 1:
        day, hours, eid = nights[-1]
        out.append(sleep(day, float(hours), [float(r[1]) for r in nights[:-1]], [eid]))

    days = [r[0] for r in q("""SELECT DISTINCT ts::date FROM event
                               WHERE source = 'wakapi' AND kind = 'coding_session'""")]
    out.append(coding_gap("wakapi", days, now))

    # agents: a break in sessions longer than any earlier one, and the board items that
    # finished since the last one raised (the newest day's, the first time).
    adays = q("""SELECT DISTINCT ts::date, max(event_id) FROM event
                 WHERE source = 'sessions' AND kind = 'turn_summary' GROUP BY 1""")
    out.append(agent_gap([r[0] for r in adays], now, [adays[-1][1]] if adays else []))
    q(RAISED_TABLE)
    for title, ts, eid in q("""
            SELECT payload->>'title', ts, event_id FROM event
            WHERE source = 'sessions' AND kind = 'board_state' AND payload->>'state' = 'done'
              AND ts > COALESCE((SELECT max(raised_at) FROM signal_raised WHERE id LIKE 'board-done:%%'),
                                (SELECT max(ts)::date FROM event WHERE source = 'sessions' AND kind = 'board_state'
                                   AND payload->>'state' = 'done'))
            ORDER BY ts"""):
        out.append(Signal("board-done", title or "board item", ts, "a board item reached done",
                          1.0, 0.0, [eid]))
    return [s for s in out if s]
