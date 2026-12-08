"""Agent sessions and the board — what the owner did with his agents, read from wheelhouse.

The hub holds every agent session (`ls`, `read`) and the board (`board_ls`).
Chronicle reads them with the hub's scoped `chronicle` key, which the hub
itself limits to those four reads on non-work data (wheelhouse R-133). This
adapter is the second fence: employer data must never reach the store (spec
LM-6), so an event whose cwd, title or text names the employer's folder is
dropped here too, whatever the hub sent.

Two kinds of event, one SourceEvent each:

  * `turn_summary`: a session's last result (what the agent reported when its
    turn ended). Keyed `<session>:<result seq>`, so a session that finishes
    another turn adds an event and one that did not changes nothing. A session
    still working is held back until it is idle: its last result is stale.
  * `board_state`: one board item moving to a state (its `history` entries).
    Keyed `<item>:<time>:<state>`.

Only the agent's own words and the board's titles are read; what the owner
typed to a session never leaves the hub (`read` returns the transcript, and
this adapter takes `lastResult` only).
"""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

from .base import ApiAdapter, Density, SourceEvent, register

log = logging.getLogger(__name__)

#: How far back each resume re-reads on top of the watermark: a session's
#: `updatedAt` moves while it works, and the upsert is a no-op on a repeat.
# derive: the same re-read the telegram and nytka adapters use (their SYNC_LAG); a repeat is a no-op upsert
SYNC_LAG = timedelta(minutes=10)

#: A path inside the employer's folder: `<workspace>/work/work/...` on the box,
#: `Projects/work/...` on the Mac, a bare `work/<repo>` as a session at the workspace root
#: writes it, and the same path as a Claude project slug. (Mirrors wheelhouse's `namesEmployer`.)
#: The workspace root itself (`/home/node/work/personal/...`) is not employer.
EMPLOYER = re.compile(
    r"(?:^|[\\/])work[\\/]work(?![\w-])|Projects[\\/]work(?![\w-])|(?:^|[\s\"'(`])work[\\/](?!personal(?:[\\/]|$))\S"
    r"|home-node-work-work|-Projects-work-", re.IGNORECASE)


def is_employer(*values: Any) -> bool:
    """True when any string in `values` (or in a list of strings) names the employer's folder."""
    for v in values:
        if isinstance(v, str) and EMPLOYER.search(v):
            return True
        if isinstance(v, (list, tuple)) and any(isinstance(x, str) and EMPLOYER.search(x) for x in v):
            return True
    return False


def stored_employer_keys(conn: Any) -> set[str]:
    """Thread keys of stored `sessions` events that name the employer's folder.

    The fetch-time filter only stops the next ingest; `chronicle.purge` calls this to find what a
    laxer filter already stored. A thread is dropped whole: one tainted report taints its session.
    """
    keys: set[str] = set()
    with conn.cursor() as cur:
        cur.execute("SELECT thread_key, text, payload FROM event WHERE source = 'sessions'")
        for thread_key, text, payload in cur.fetchall():
            p = payload if isinstance(payload, dict) else {}
            if thread_key and is_employer(text, p.get("title"), p.get("cwd")):
                keys.add(thread_key)
    return keys


def _utc(ms: float) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


def hub_call(base: str, key: str, timeout: float = 30.0) -> Callable[[str, dict], Any]:
    """`call(path, body) -> result` over the hub's JSON ops, with the bearer key.

    A failure raises with a fixed sentence and the status or op code only: never
    the key, never the response body (it may hold session text).
    """
    root = base.rstrip("/")

    def call(path: str, body: dict) -> Any:
        req = urllib.request.Request(
            root + path, data=json.dumps(body).encode(), method="POST",
            headers={"content-type": "application/json", "authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out = json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                code = json.loads(e.read()).get("error", {}).get("code", "")
            except Exception:                                 # noqa: BLE001
                code = ""
            raise RuntimeError(f"wheelhouse hub answered HTTP {e.code} {code} to {body.get('op')}") from None
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            raise RuntimeError(f"wheelhouse hub unreachable ({type(e).__name__})") from None
        if not isinstance(out, dict) or not out.get("ok"):
            raise RuntimeError(f"wheelhouse hub refused {body.get('op')}")
        return out["result"]
    return call


@register
class SessionsAdapter(ApiAdapter):
    source = "sessions"
    density = Density.DISCRETE
    #: The agent's report of its own work: not echoed into a terminal by `doctor`.
    show_sample = False

    def __init__(self, fetch_page: Callable[[str, dict], Any], **kw: Any):
        super().__init__(fetch_page, **kw)

    def _call(self, path: str, op: str, **body: Any) -> Any:
        return self.fetch_page(path, {"op": op, **body})

    def fetch(self, since: datetime | None = None,
              until: datetime | None = None) -> Iterator[SourceEvent]:
        floor = (since - SYNC_LAG) if since else None
        if floor is not None and floor.tzinfo is None:
            floor = floor.replace(tzinfo=UTC)
        ceil = until.replace(tzinfo=UTC) if until is not None and until.tzinfo is None else until

        def inside(ts: datetime) -> bool:
            return (floor is None or ts > floor) and (ceil is None or ts <= ceil)

        # (when, tiebreak, kind, payload): ascending by time, sessions read lazily.
        plan: list[tuple[datetime, str, str, dict]] = []
        dropped = 0

        for it in self._call("/api/board/op", "board_ls").get("items", []):
            if is_employer(it.get("title"), it.get("paths"), (it.get("ask") or {}).get("cwd")):
                dropped += 1
                continue
            for h in it.get("history", []):
                ts = _utc(h["at"])
                if inside(ts):
                    plan.append((ts, f"b{it['id']}{h['state']}", "board", {"item": it, "h": h}))

        for s in self._call("/api/sessions/op", "ls", all=True).get("sessions", []):
            # `status` working: its last result is the previous turn's, and the turn
            # in flight is not finished; it comes whole on the run after it idles.
            if s.get("status") == "working":
                continue
            if is_employer(s.get("cwd"), s.get("title")):
                dropped += 1
                continue
            ts = _utc(s["updatedAt"])
            if inside(ts):
                plan.append((ts, f"s{s['id']}", "session", {"s": s}))

        if dropped:
            log.warning("sessions: dropped %d record(s) naming the employer's folder", dropped)

        for ts, _, kind, p in sorted(plan, key=lambda x: (x[0], x[1])):
            ev = self._board_event(ts, p["item"], p["h"]) if kind == "board" else self._session_event(ts, p["s"])
            if ev is not None:
                yield ev

    def _board_event(self, ts: datetime, it: dict, h: dict) -> SourceEvent | None:
        title = (it.get("title") or "").strip()
        return SourceEvent(
            source=self.source, source_id=f"{it['id']}:{h['at']}:{h['state']}", ts=ts,
            text=f"{title}: {h['state']}", actor=h.get("by"), kind="board_state",
            payload={"item_id": it["id"], "item_kind": it.get("kind"), "title": title,
                     "state": h["state"], "by": h.get("by")},
            thread_key=f"board:{it['id']}")

    def _session_event(self, ts: datetime, s: dict) -> SourceEvent | None:
        got = self._call("/api/sessions/op", "read", id=s["id"], last=1)
        result = got.get("lastResult") or {}
        text = (result.get("text") or "").strip()
        if not text or result.get("isError"):
            return None
        if is_employer(text, got.get("title")):
            log.warning("sessions: dropped a summary naming the employer's folder")
            return None
        title = (s.get("title") or "").strip()
        return SourceEvent(
            source=self.source, source_id=f"{s['id']}:{got.get('resultSeq')}", ts=ts,
            text=f"{title}\n{text}" if title else text, actor="agent", kind="turn_summary",
            payload={"session_id": s["id"], "title": title, "cwd": s.get("cwd"),
                     "status": s.get("status"), "result_seq": got.get("resultSeq")},
            thread_key=f"session:{s['id']}")
