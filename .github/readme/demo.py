"""The README demo: the real segmenter, router and name keys on a short invented chat.

Run from the repository root:  PYTHONPATH=. python .github/readme/demo.py
Needs numpy only; no database, no model, no network.
"""
from datetime import datetime, timedelta

from chronicle.resolve import translit_key
from chronicle.route import route, window
from chronicle.segment import Event, fit_gap_threshold, segment_chat

T0 = datetime(2026, 1, 12, 9, 0)
SAMPLE = [  # (minutes after T0, sender, text)
    (0, "Anna", "found a flat on Lisova street, 54 m2, 700 a month"),
    (2, "Yehor", "ok, is the heating central or a boiler?"),
    (3, "Anna", "boiler, the owner pays the first winter"),
    (5, "Yehor", "send the listing"),
    (6, "Anna", "sent"),
    (400, "Yehor", "ага"),
    (401, "Anna", "+1"),
    (402, "Yehor", "thinking about the Lisova flat again, signing on Friday"),
    (404, "Anna", "I will call the owner tomorrow about the deposit"),
    (405, "Yehor", "good, ask for the contract in advance"),
]

events = [
    Event(i, 1, 1 if who == "Yehor" else 2, who, T0 + timedelta(minutes=m), text)
    for i, (m, who, text) in enumerate(SAMPLE, start=1)
]

gap = fit_gap_threshold([e.ts for e in events], chat_id=1).threshold_seconds  # few messages: the default gap
print(f"messages in: {len(events)}")
for n, seg in enumerate(segment_chat(events, gap_seconds=gap, merge_below=2), start=1):
    kept = "kept" if seg.is_substantive() else "filler, not indexed"
    print(f"segment {n}: {len(seg.messages)} messages, {seg.started_at:%H:%M}-{seg.ended_at:%H:%M}, {kept}")

print()
for q in ("when did I first mention the Lisova flat", "how many flats did we look at",
          "how did my view of the flat change over time", "what did Anna say about the deposit in January 2026"):
    r = route(q)
    w = window(q)
    span = f", window {w[0]:%Y-%m-%d}..{w[1]:%Y-%m-%d}" if w else ""
    print(f"{q!r} -> {r.kind}{span}")

print()
print("name keys:", {n: translit_key(n) for n in ("Егор", "Єгор", "Yehor", "Egor")})
