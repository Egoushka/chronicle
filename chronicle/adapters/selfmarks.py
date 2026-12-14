"""Selfmarks adapter — felt-change marks (better / same / worse) from approvals.

Slice 1 of the self-knowledge app. The phone writes marks to the approvals
server; chronicle has no push ingest, so it pulls the server's feed:

    GET <approvals>/selfmarks/events?after=<seq>&limit=<n>
    Authorization: Bearer <the `chronicle` source token>
    -> {"events": [{key, seq, delta, size, late, occurred_at, captured_at,
                    undone, has_word}], "cursor": <last seq, or `after`>}

Times are epoch milliseconds. The feed holds ONE entry per mark in its current
state, ordered by the last event that touched it, so an undo or a redo
re-delivers the same `key` with a larger `seq` and a flipped `undone`.

Rules this adapter keeps, each with the reason:

* **One event per `key`.** `source_id` is the key and `ts` is `occurred_at`,
  which never changes for a mark, so the event primary key
  `(source, source_id, ts)` is stable and a re-read is an upsert.
* **The worker only rewrites a row when its TEXT changed** (`_write_events`),
  so the undone state is part of the text. Without that, an undo would update
  nothing and a redo would look unchanged.
* **`occurred_at` is when it was felt, `late` is a fact** (entered after that
  moment). Neither is a threshold or a judgement; both are copied through.
* **The word never leaves approvals.** The feed carries `has_word` only and
  this adapter has nowhere to ask for more.
* **No score, no threshold, no medical wording** in what is written (spec
  guardrails): the text says what was tapped and nothing about what it means.
* **Every run reads from `after=0`.** The feed's cursor is a sequence number,
  while the worker's resume point is a timestamp, and a late mark has an old
  `occurred_at`, so a timestamp could never stand in for the cursor. Marks are
  a few a day; re-reading all of them is a few hundred bytes each and the
  upsert is a no-op on unchanged text.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

from .base import ApiAdapter, Density, SourceEvent, register

log = logging.getLogger(__name__)

#: Marks per request. Only the size of one answer; the loop reads to the end.
PAGE = 500

#: What the phone offers, and how the text says it; anything else is a feed we
#: do not understand.
DELTAS = {"better": "better", "same": "about the same", "worse": "worse"}


def _utc(ms: float) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


def feed_call(base: str, token: str, timeout: float = 30.0) -> Callable[[int, int], Any]:
    """`call(after, limit) -> {events, cursor}` over approvals' selfmarks feed.

    A failure raises with a fixed sentence and the status only: never the
    token, never the response body.
    """
    root = base.rstrip("/")

    def call(after: int, limit: int) -> Any:
        query = urllib.parse.urlencode({"after": after, "limit": limit})
        req = urllib.request.Request(f"{root}/selfmarks/events?{query}", method="GET",
                                     headers={"authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"approvals answered HTTP {e.code} to the selfmarks feed") from None
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            raise RuntimeError(f"approvals unreachable ({type(e).__name__})") from None
    return call


@register
class SelfmarksAdapter(ApiAdapter):
    source = "selfmarks"
    density = Density.DISCRETE

    def __init__(self, fetch_page: Callable[[int, int], Any], **kw: Any):
        super().__init__(fetch_page, **kw)

    def fetch(self, since: datetime | None = None,
              until: datetime | None = None) -> Iterator[SourceEvent]:
        # `since` is deliberately unused: see the module docstring.
        after = 0
        while True:
            page = self.fetch_page(after, PAGE)
            if not isinstance(page, dict) or not isinstance(page.get("events"), list):
                raise RuntimeError("the selfmarks feed answered in a shape this adapter does not know")
            for raw in page["events"]:
                ev = self._event(raw)
                if ev is not None and (until is None or ev.ts <= until):
                    yield ev
            cursor = page.get("cursor")
            # An empty page, or a cursor that did not move, is the end. The
            # second guard keeps a misbehaving feed from looping forever.
            if not page["events"] or not isinstance(cursor, int) or cursor <= after:
                return
            after = cursor

    def _event(self, m: dict) -> SourceEvent | None:
        try:
            key, delta = str(m["key"]), m["delta"]
            seq = int(m["seq"])
            captured = _utc(m["captured_at"])
            felt = _utc(m["occurred_at"]) if m.get("occurred_at") is not None else captured
        except (KeyError, TypeError, ValueError, AttributeError):
            log.warning("selfmarks: skipped an entry without a key, seq, delta or time")
            return None
        if delta not in DELTAS:
            log.warning("selfmarks: skipped a mark with an unknown delta")
            return None
        size = m.get("size")
        late, undone, has_word = bool(m.get("late")), bool(m.get("undone")), bool(m.get("has_word"))

        parts = [f"Felt {DELTAS[delta]}" + (f", size {size} of 3" if size else "")]
        if late:
            parts.append("entered after the moment")
        if has_word:
            parts.append("has a word")
        if undone:
            parts.append("undone")
        return SourceEvent(
            source=self.source, source_id=key, ts=felt, text=", ".join(parts) + ".",
            actor="me", kind="mark",
            payload={"key": key, "seq": seq, "delta": delta, "size": size, "late": late,
                     "undone": undone, "has_word": has_word,
                     "occurred_at": m.get("occurred_at"), "captured_at": m["captured_at"]},
            thread_key="selfmarks")
