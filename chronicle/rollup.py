"""Generic rollup for a declared TELEMETRY source: rows in, sessions out.

`rollup = { gap = "derived", by = "{project}" }` turns a stream of timestamped rows
(a heartbeat, a ping, a sensor reading) into spans: one span per run of rows in one
group whose consecutive rows are closer than the gap. The gap is never written in a
file. It is read off the data: the intervals between consecutive rows are sorted and
the largest jump between neighbours, on a log scale, is where "same session" ends and
"new session" begins; the gap is the geometric mean of the two intervals either side
of that jump. When no jump stands out from the spread of the intervals below it, every
row of a group is one span (nothing in the data says it ever stopped).

The rules the hand-written wakapi rollup learned the hard way (facts 5, 43) hold here:

  * every group keeps its own open span, so interleaved groups do not fragment;
  * a span whose last row is within one gap of `until` (or now) may still grow, so it is
    held back, and so is every span that ends after the earliest held start: the resume
    watermark is the span END and must never pass a span that is still open;
  * `watermark_ts` is the span end, so the next run reads only rows after it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone


@dataclass
class Span:
    group: str
    start: datetime
    end: datetime
    count: int = 0
    first: dict = field(default_factory=dict)
    collected: dict[str, set] = field(default_factory=dict)


def derive_gap(intervals: list[float]) -> float:
    """Seconds. See the module docstring; 0 when there are fewer than two rows anywhere."""
    xs = sorted(x for x in intervals if x > 0)
    if not xs:
        return 0.0
    if len(xs) == 1:
        return xs[0]
    ratios = [math.log(xs[i + 1] / xs[i]) for i in range(len(xs) - 1)]
    i = max(range(len(ratios)), key=ratios.__getitem__)
    spread_below = math.log(xs[i] / xs[0])
    if ratios[i] > spread_below and ratios[i] > 0:
        return math.sqrt(xs[i] * xs[i + 1])
    return xs[-1]


def rollup(rows: list[tuple[datetime, str, dict]], until: datetime | None, now: datetime,
           collect: tuple[str, ...] = (), lookup=None) -> list[Span]:
    """`rows`: (time, group, record), any order. Returns the closed spans, oldest first."""
    rows = sorted(rows, key=lambda r: r[0])
    last: dict[str, datetime] = {}
    intervals: list[float] = []
    for t, g, _ in rows:
        if g in last:
            intervals.append((t - last[g]).total_seconds())
        last[g] = t
    gap = timedelta(seconds=derive_gap(intervals))

    spans: list[Span] = []
    open_: dict[str, Span] = {}
    for t, g, rec in rows:
        sp = open_.get(g)
        if sp is None or t - sp.end > gap:
            sp = Span(group=g, start=t, end=t, first=rec)
            open_[g] = sp
            spans.append(sp)
        sp.end = t
        sp.count += 1
        for name in collect:
            v = lookup(rec, name) if lookup else rec.get(name)
            if v not in (None, ""):
                sp.collected.setdefault(name, set()).add(v)

    ref = until or now
    held = [s for s in spans if ref - s.end <= gap]
    frontier = min((s.start for s in held), default=None)
    return [s for s in spans if frontier is None or s.end < frontier]


def utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def span_record(sp: Span, collect: tuple[str, ...]) -> dict:
    out = dict(sp.first)
    out.update({"start": sp.start, "end": sp.end, "count": sp.count, "group": sp.group,
                "minutes": round((sp.end - sp.start).total_seconds() / 60, 1)})
    for name in collect:
        out[name] = sorted(sp.collected.get(name, ()), key=str)
    return out

