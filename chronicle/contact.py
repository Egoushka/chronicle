"""Last contact with a named person: the newest message, not the best-ranked.

Recall ranks by relevance, so "when did I last talk to Yehor" returned the most
on-topic message, not the latest one. This is SQL-first: find every thread and
sender whose name matches under any script spelling (translit_key collapses
«Егор» / «Єгор» / "Yehor" / "Egor"), then take max(ts) over exactly those.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .resolve import translit_key


def _keys(name: str) -> set[str]:
    # A name is several words ("Egor Ivanov", «Іванов Єгор»): any word may be
    # the one asked about, so each is its own key. One-letter keys carry no
    # information and would match everyone.
    return {k for w in name.split() if len(k := translit_key(w)) >= 2}


def names_match(query: str, candidate: str) -> bool:
    """True when every word of the query has a same-sounding word in the candidate."""
    want = [k for w in query.split() if len(k := translit_key(w)) >= 2]
    have = _keys(candidate)
    return bool(want) and all(k in have for k in want)


@dataclass
class Candidate:
    thread_key: str
    names: list[str]          # chat title, sender names, person aliases


def matching_threads(query: str, candidates: list[Candidate]) -> list[str]:
    return [c.thread_key for c in candidates
            if any(names_match(query, n) for n in c.names if n)]


def newest(rows: list[tuple[datetime, str, str]]) -> tuple[datetime, str, str] | None:
    """(ts, thread_key, text) with the greatest ts. Ties keep the later row."""
    return max(rows, key=lambda r: r[0], default=None)


CANDIDATES_SQL = """
SELECT thread_key,
       array_remove(array_agg(DISTINCT payload->>'chat_title') ||
                    array_agg(DISTINCT actor), NULL)
FROM event
WHERE source = 'telegram' AND kind = 'message'
GROUP BY thread_key
"""

PERSON_SQL = """
SELECT e.thread_key, array_agg(DISTINCT n)
FROM person p
JOIN event e ON e.person_id = p.person_id
CROSS JOIN LATERAL unnest(p.aliases || p.display_name) n
WHERE e.kind = 'message'
GROUP BY e.thread_key
"""

# Newest first, no relevance ranking. `direction` says who spoke last.
LAST_SQL = """
SELECT ts, thread_key, left(text, 300), payload->>'direction', event_id
FROM event
WHERE thread_key = ANY(%s) AND kind = 'message' AND text <> ''
ORDER BY ts DESC LIMIT %s
"""
