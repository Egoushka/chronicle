"""Secret redaction — before text reaches the index, the MCP or an LLM.

Every event's text becomes a segment's raw_text, which is embedded, full-text
indexed, returned verbatim by /recall and every MCP tool, and sent to the
enrich model. A credential in one event is therefore in five places and one
of them is a third-party API. Tier 3 made this concrete: a karakeep TEXT
bookmark on the reference deployment holds a plaintext credential. But the
rule is not per source — a token pasted into a chat is the same leak — so
`worker._write_events` applies it to every event of every tier.

Redaction, not rejection: the event keeps its place in the timeline and its
surrounding text ("sent Anna the wifi password") still answers questions.
Only the value is replaced, by `[REDACTED:<kind>]`, so a reader can tell a
redaction from a gap and the kind survives for counting.

Deliberately pattern-based, no entropy heuristic. High-entropy strings in a
7-year chat archive are mostly links, hashes and base64 stickers; flagging
them would redact real content in bulk. Each pattern below is a documented
token format or a secret explicitly labelled as one.

    python -m chronicle.redact                # dry run: counts per kind, no values
    python -m chronicle.redact --apply        # rewrite stored events + their segments

The backfill is the other half, as `purge` is to a tightened filter: ingest
redacts what arrives from now on and does nothing to what is already stored.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from typing import Any

from .scrub import redact, redact_obj
from .worker import _refresh_segments, connect

log = logging.getLogger("chronicle.redact")

# ---------------------------------------------------------------------------
#  backfill
# ---------------------------------------------------------------------------

def scan(conn) -> list[tuple[str, str, Any, str, dict, Counter]]:
    """Stored events that would change, as (source, source_id, ts, text,
    payload, found). A named server-side cursor: the archive is ~700k rows."""
    hits = []
    with conn.cursor(name="redact_scan") as cur:
        cur.itersize = 5_000
        cur.execute("SELECT source, source_id, ts, text, payload FROM event")
        for source, sid, ts, text, payload in cur:
            new_text, found = redact(text)
            new_payload, found = redact_obj(payload, found)
            if found:
                hits.append((source, sid, ts, new_text, new_payload, found))
    return hits


def apply(conn, hits) -> int:
    """Rewrite the events and every segment citing them, in one transaction.

    Segments go through the worker's own in-place refresh, so raw_text and
    embed_text are rebuilt from the redacted events and the embedding and
    enrichment are cleared for the next `embed`/`enrich`. Facts that enrich
    already extracted stay until that segment is enriched again.
    """
    with conn.cursor() as cur:
        cur.executemany(
            "UPDATE event SET text = %s, payload = %s::jsonb"
            " WHERE source = %s AND source_id = %s AND ts = %s",
            [(t, json.dumps(p, default=str), s, i, ts) for s, i, ts, t, p, _ in hits])
    refreshed = _refresh_segments(conn, [f"{s}:{i}" for s, i, *_ in hits])
    kinds = sum((h[5] for h in hits), Counter())
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO erasure_log (scope, scope_ref, completed_at, projections_pruned)
               VALUES ('secret_redaction', %s, now(), %s)""",
            (json.dumps({"events": len(hits), "segments_refreshed": refreshed,
                         "kinds": dict(kinds),
                         "sources": dict(Counter(h[0] for h in hits))}),
             refreshed))
    return refreshed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="chronicle.redact")
    ap.add_argument("--apply", action="store_true",
                    help="rewrite stored events; without it this only counts")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    conn = connect()
    try:
        hits = scan(conn)
        # Counts only. Printing a match would put the secret in a terminal
        # and a log, which is the leak this exists to close.
        by_source = Counter(h[0] for h in hits)
        kinds = sum((h[5] for h in hits), Counter())
        print(f"{len(hits):,} event(s) hold a secret")
        for source, n in sorted(by_source.items()):
            print(f"    {source:<24} {n:>8,}")
        for kind, n in kinds.most_common():
            print(f"    [{kind}]{'':<{22 - len(kind)}} {n:>8,}")

        if not args.apply:
            print("\nDRY RUN — nothing changed. Re-run with --apply to commit.")
            return 0
        if not hits:
            print("\nnothing to redact; already clean.")
            return 0
        refreshed = apply(conn, hits)
        conn.commit()
        print(f"\nredacted {len(hits):,} event(s), refreshed {refreshed:,} segment(s)."
              " erasure_log written; run `embed` next.")
        return 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
