#!/usr/bin/env python3
"""Score a candidate enrich model against stored enrich results, before ENRICH_MODEL switches to it.

Input: a JSON file (mode 0600) with the predicate vocabulary and up to MAX_CALLS stored segments. Each item is the
segment as the worker sends it (chat, started_at, text) and what the worker stored for it (importance and the
(subject, predicate) pairs of its facts). Every segment goes through the worker's own prompt and parser:
chronicle.enrich.Client.extract and enrich.clean. Output: counts and rates only.

Segment text is personal. Nothing from a segment reaches stdout or stderr; a refused call prints its HTTP status.
The inputs file is refused unless it is 0600. --consume deletes it once the run has an outcome; an unreachable
endpoint keeps it, so the run can be repeated.

Only a certified t2 route may receive segment text (context/ai-setup/privacy-routes.toml): --model must be a
PRIVATE_PROVIDERS route and --key-env must name a PRIVATE_KEY_ENVS key (the chronicle virtual key, which lists
only private providers). Anything else exits 4 before a request is sent.

The thresholds are fixed here, before any run, and a run does not change them. PASS needs all four.
Exit codes: 0 PASS, 1 FAIL (also when the sample is cut short at MAX_CALLS requests), 2 aborted (the endpoint
refused the key or the allowance: 401, 402, 403 or 429), 3 unreachable (no endpoint answered), 4 refused before
any request (bad inputs file, missing env, or a route that is not certified t2).
"""
import argparse
import json
import os
import stat
import sys
from datetime import datetime

from chronicle import enrich

# derive: judgment, a small sample that still gives a rate
MAX_CALLS = 20  # HTTP requests per run with retries; also the largest sample
# derive: judgment, one miss in MAX_CALLS
PARSE_MIN = 0.95  # replies that parse as the JSON object the worker reads
# derive: judgment, one miss in MAX_CALLS
REQUIRED_MIN = 0.95  # parsed replies that carry every key the worker reads
# derive: judgment, a fifth of the 0..1 scale
IMPORTANCE_NEAR = 0.2  # a reply's importance within this of the stored one agrees
# derive: judgment, 14 of MAX_CALLS
IMPORTANCE_MIN = 0.7  # share of segments whose importance agrees
# derive: judgment, half, as two models word facts differently
FACT_MIN = 0.5  # stored (subject, predicate) pairs the reply also has
REQUIRED_KEYS = ("summary", "topics", "importance", "facts", "commitments")
ABORT_STATUS = (401, 402, 403, 429)
DEFAULT_MODEL = "ovh/Mistral-Small-3.2-24B-Instruct-2506"
# t2 providers from context/ai-setup/privacy-routes.toml (direct/ovh, direct/groq, direct/cf) and the
# private local routes; the same five names the homelab bifrost test uses for personal-content keys.
PRIVATE_PROVIDERS = ("mac", "local", "cloudflare", "ovh", "groq")
PRIVATE_KEY_ENVS = ("LITELLM_API_KEY",)  # the chronicle virtual key; its providers are checked in homelab

EXIT_PASS, EXIT_FAIL, EXIT_ABORT, EXIT_UNREACHABLE, EXIT_REFUSED = 0, 1, 2, 3, 4


class Refused(Exception):
    """A check before any request: the run never starts."""


class Unreachable(Exception):
    """No answer from the endpoint at all (connect, timeout or transport error)."""


class Aborted(Exception):
    def __init__(self, status):
        super().__init__(status)
        self.status = status


class CallLimit(Exception):
    """The MAX_CALLS request budget is spent."""


class Budget:
    """Stands in for enrich.Client's RateLimiter. Client.extract calls wait() once before every POST, the
    retry included, so this counts real requests and stops the run at MAX_CALLS."""
    def __init__(self, limit):
        self.limit, self.sent = limit, 0

    def wait(self):
        if self.sent >= self.limit:
            raise CallLimit()
        self.sent += 1


def load_inputs(path):
    if stat.S_IMODE(os.stat(path).st_mode) & 0o077:
        raise Refused("inputs file must be mode 0600: it holds personal segment text")
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    items = doc["items"]
    if len(items) > MAX_CALLS:
        raise Refused("%d items, the sample is at most %d" % (len(items), MAX_CALLS))
    return doc["predicates"], items


def route_refusal(model, key_env):
    provider, _, name = model.partition("/")
    if not name or provider not in PRIVATE_PROVIDERS:
        return f"refused: model {model!r} is not a certified t2 route (provider must be one of {', '.join(PRIVATE_PROVIDERS)})"
    if key_env not in PRIVATE_KEY_ENVS:
        return f"refused: key env {key_env!r} is not a certified t2 key (allowed: {', '.join(PRIVATE_KEY_ENVS)})"
    return None


def pair(subject, predicate):
    return (enrich.owner_or(subject).lower(), predicate)


def run(client, predicates, items):
    import httpx
    stats = {"calls": 0, "parsed": 0, "required": 0, "importance": 0, "fact_hit": 0, "fact_total": 0,
             "limit_hit": False}
    for item in items:
        stats["calls"] += 1
        try:
            reply = client.extract(item["chat"], datetime.fromisoformat(item["started_at"]), item["text"], predicates)
        except CallLimit:
            stats["calls"] -= 1
            stats["limit_hit"] = True
            break
        except httpx.HTTPStatusError as err:
            if err.response.status_code in ABORT_STATUS:
                raise Aborted(err.response.status_code)
            continue
        except httpx.TransportError:
            raise Unreachable()
        except (ValueError, KeyError, IndexError, TypeError):
            continue
        if not isinstance(reply, dict):
            continue
        try:
            got = enrich.clean(reply, set(predicates))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        stats["parsed"] += 1
        if all(k in reply for k in REQUIRED_KEYS):
            stats["required"] += 1
        stored = item["stored"]
        if abs(got["importance"] - float(stored["importance"])) <= IMPORTANCE_NEAR:
            stats["importance"] += 1
        produced = {(f["subject"].lower(), f["predicate"]) for f in got["facts"]}
        for f in stored["facts"]:
            stats["fact_total"] += 1
            stats["fact_hit"] += pair(f["subject"], f["predicate"]) in produced
    return stats


def verdict(s):
    n = s["calls"] or 1
    parse = s["parsed"] / n
    required = s["required"] / max(s["parsed"], 1)
    importance = s["importance"] / n
    facts = s["fact_hit"] / max(s["fact_total"], 1)
    checks = [("parse", parse, PARSE_MIN), ("required", required, REQUIRED_MIN),
              ("importance", importance, IMPORTANCE_MIN), ("facts", facts, FACT_MIN)]
    for name, rate, floor in checks:
        print("%-10s %5.1f%%  (floor %.0f%%)  %s" % (name, rate * 100, floor * 100, "ok" if rate >= floor else "MISS"))
    return all(rate >= floor for _, rate, floor in checks)


def consume(path):
    if os.path.exists(path):
        os.unlink(path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--inputs", required=True, help="JSON inputs file, mode 0600")
    ap.add_argument("--consume", action="store_true", help="delete the inputs file once the run has an outcome")
    ap.add_argument("--model", default=DEFAULT_MODEL, help="provider/model route; must be a certified t2 route")
    ap.add_argument("--key-env", default="LITELLM_API_KEY", help="name of the env var holding the virtual key")
    args = ap.parse_args(argv)
    try:
        why = route_refusal(args.model, args.key_env)
        if why:
            raise Refused(why)
        predicates, items = load_inputs(args.inputs)
        url = os.environ.get("ENRICH_URL", "")
        key = os.environ.get(args.key_env, "")
        if not (url and key):
            raise Refused("set ENRICH_URL and the env var named by --key-env")
    except Refused as why:
        print(why, file=sys.stderr)
        return EXIT_REFUSED
    client = enrich.Client(url, key, args.model, rpm=0)
    client.limiter = Budget(MAX_CALLS)
    try:
        stats = run(client, predicates, items)
    except Unreachable:
        print("unreachable: no endpoint answered; the inputs file is kept", file=sys.stderr)
        return EXIT_UNREACHABLE
    except Aborted as stop:
        print(f"aborted: endpoint answered {stop.status}; no more calls", file=sys.stderr)
        if args.consume:
            consume(args.inputs)
        return EXIT_ABORT
    if args.consume:
        consume(args.inputs)
    print("calls %d, parsed %d, facts stored %d, facts produced again %d" % (
        stats["calls"], stats["parsed"], stats["fact_total"], stats["fact_hit"]))
    if stats["limit_hit"]:
        print(f"stopped at the call limit of {MAX_CALLS} requests; the sample is incomplete")
    ok = verdict(stats) and not stats["limit_hit"]
    print("PASS" if ok else "FAIL")
    return EXIT_PASS if ok else EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
