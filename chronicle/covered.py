"""Which days of a question's window have records, counted here and never by the model.

"On which days did I code the most?" over a week with records for only some days has no
honest one-line answer: the model refuses, or answers as if it had seen the whole week.
This module says what the records cover; `lifeline` adds it to a refusal and to an answer
from partial data.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Callable, Iterable

Query = Callable[[str, tuple], list[tuple]]

#: What one record of a source is called. An oura day has up to four records, and a question is about
#: some of them: the words that name each, and the first word of its text.
_NAMES = {"wakapi": "coding", "telegram": "Telegram", "mail": "mail"}
_OURA = {"Sleep": r"sle(ep|pt)|hrv|\bnight|tired|\brest(ed|ing)?\b", "Readiness": r"readiness|recover|resting|temperature",
         "Activity": r"steps|activity|calor", "Heart": r"heart|bpm"}
#: A day the ring was not worn, as the store has it: an activity row of 0 steps and no heart row.
_UNWORN = re.compile(r"Activity \S+ 0 steps\b")
_LISTED = 3     # that many days are named; more are only counted


def _days(query: Query, source: str, days: list[date], tz: tzinfo) -> dict[date, set[str]]:
    """day -> the texts' heads. A quarter of an hour is the coarsest step that keeps every time zone's midnight."""
    # The oura adapter stores a day under its own date in UTC, late events included: read back the same way.
    zone = timezone.utc if source == "oura" else tz
    lo = datetime.combine(days[0], time.min, tzinfo=zone)
    hi = datetime.combine(days[-1] + timedelta(days=1), time.min, tzinfo=zone)
    out: dict[date, set[str]] = {}
    for _, ts, head in query(
            """SELECT min(event_id), date_bin('15 minutes', ts, timestamptz 'epoch') AS bin,
                      CASE WHEN source = 'oura' THEN left(text, 40) ELSE '' END AS head
                 FROM event WHERE source = %s AND ts >= %s AND ts < %s AND text <> ''
                GROUP BY 2, 3""", (source, lo.astimezone(timezone.utc), hi.astimezone(timezone.utc))):
        if lo <= ts < hi:
            out.setdefault(ts.astimezone(zone).date(), set()).add(head)
    return out


def _named(days: list[date]) -> str:
    return f" ({', '.join(d.isoformat() for d in days)})" if 0 < len(days) <= _LISTED else ""


def _line(name: str, days: list[date], have: list[date], unworn: list[date]) -> str:
    if len(have) == len(days):
        return ""
    out = f"{name[0].upper()}{name[1:]} records cover {len(have)} of {len(days)} days{_named(have)}."
    if unworn:
        out += f" The ring was not worn on {len(unworn)}{_named(unworn)}."
    if gone := [d for d in days if d not in have and d not in unworn]:
        out += f" No record for {len(gone)}{_named(gone)}."
    return out


def coverage(query: Query, question: str, sources: Iterable[str], lo: datetime, hi: datetime, now: datetime,
             tz: tzinfo, cited: Iterable[str] = ()) -> str:
    """One sentence or two per kind of record with a day missing in the window; "" when every day is covered.
    Today is left out: its records are not in yet. `cited`: the texts an answer cites. An oura question is about
    the kinds it names and the kinds its answer used; one that shows neither is about all four."""
    cited = list(cited)
    first = lo.astimezone(tz).date()
    last = min((hi - timedelta(microseconds=1)).astimezone(tz).date(), now.astimezone(tz).date() - timedelta(days=1))
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    if not days:
        return ""
    lines = []
    for source in sources:
        got = _days(query, source, days, tz)
        if source != "oura":
            lines.append(_line(_NAMES[source], days, [d for d in days if d in got], []))
            continue
        kinds = [k for k, words in _OURA.items()
                 if re.search(words, question, re.I) or any(t.startswith(k) for t in cited)] or list(_OURA)
        unworn = [d for d in days if any(map(_UNWORN.match, got.get(d, ()))) and not any(h.startswith("Heart") for h in got[d])]
        for k in kinds:
            have = [d for d in days if d not in unworn and any(h.startswith(k) for h in got.get(d, ()))]
            lines.append(_line(k, days, have, [d for d in unworn if d not in have]))
    return " ".join(x for x in lines if x)


_THING = r"(information|data|events?|records?|evidence|entr(y|ies)|details?|mentions?)"
_VERB = r"(contain|show|include|say|mention|record|cover|provide|have|tell|determine|answer|specify|describe|indicate|support)"
_DECLINES = re.compile(
    rf"\b(((do|does|did|can|could)(\s+not|n['\u2019]t)|cannot)\s+(\w+\s+)?{_VERB}|unable|not enough|insufficient|no (\w+ ){{0,3}}{_THING}"
    r"|none of the|nothing (about|on|regarding)|not (available|possible|covered|included|mentioned|recorded)"
    r"|(is|are) (missing|absent|unavailable)|lack\w*)\b", re.I)
_NEGATES = re.compile(r"\b(no|not|none|nothing|never|neither|nor|cannot|unable|insufficient|missing|without|lack\w*|only|absent"
                      r"|unavailable)\b|n['\u2019]t\b", re.I)
_AMOUNT = re.compile(r"\b\d+(\.\d+)?\s*(h|hours?|min|minutes?)\b", re.I)
_CLAIMS = re.compile(_AMOUNT.pattern + r"|\d{4}-\d\d-\d\d|\b(mon|tues|wednes|thurs|fri|satur|sun)day\b"
                     r"|\b(january|february|march|april|may|june|july|august|september|october|november|december)\s+\d", re.I)


def reply_kind(answer: str) -> str:
    """For the log, of a reply that cites nothing: did the model answer and leave the citation out, or say the records do
    not cover it? One of three fixed words, never the reply. By word lists, so a doubtful one is `unclear`."""
    if _CLAIMS.search(answer) and not _NEGATES.search(answer):
        return "answered_uncited"
    if _DECLINES.search(answer) and not _AMOUNT.search(answer):
        return "said_not_covered"
    return "unclear"
