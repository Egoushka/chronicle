"""The secret patterns and the two functions that apply them: text and JSON payloads.

Pure, so that everything below the backfill can use it: ingest (`worker`), definition
files (`defs`) and the backfill itself (`redact`, whose docstring says why this exists).
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

#: (kind, pattern). A pattern with a group named `v` redacts only that group,
#: keeping the label around it; otherwise the whole match goes.
PATTERNS: list[tuple[str, re.Pattern[str]]] = [(k, re.compile(p)) for k, p in [
    ("private_key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    ("aws_key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("github_token", r"\b(?:gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{22,255})"),
    ("gitlab_token", r"\bglpat-[A-Za-z0-9_-]{20,}"),
    # OpenAI, Anthropic and LiteLLM virtual keys all start `sk-`.
    ("api_key", r"\bsk-[A-Za-z0-9_-]{20,}"),
    ("slack_token", r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    ("google_api_key", r"\bAIza[0-9A-Za-z_-]{35}"),
    ("stripe_key", r"\b[rs]k_(?:live|test)_[0-9A-Za-z]{16,}"),
    # A bot token is a bot id, a colon, and 35 characters starting `AA`.
    ("telegram_bot_token", r"\b\d{8,10}:AA[0-9A-Za-z_-]{33}\b"),
    ("jwt", r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    # user:password@host inside a URL. The host stays: it is the useful half.
    # `[REDACTED:url_password]` has the same user:pass shape, so without the
    # guard a second pass re-redacts it and every re-read churns the segment.
    ("url_password", r"(?<=://)(?!\[REDACTED)(?P<v>[^\s/:@]+:[^\s/@]+)(?=@)"),
    # A value explicitly labelled as a secret, in the languages of the
    # reference archive. Only `:` or `=` after the label — a dash would take
    # "token-based" — and one whitespace-free value of 4+ characters, so
    # "пароль: скину пізніше" loses one word, not the sentence. Never a value
    # an earlier pattern already replaced.
    # `(?<![^\W_])`: a word start, or after `_`, so `DB_PASSWORD=` counts.
    ("labelled", r"(?i)(?<![^\W_])(?:password|passwd|pwd|passphrase|пароль|пасс|"
                 r"secret|api[ _-]?key|token|токен)\s*[:=]\s*"
                 r"(?!\[REDACTED)(?P<v>[^\s,;]{4,})"),
]]

# The shape the reference deployment's karakeep actually held, five times:
# a bare secret alone on one line and its label on ANOTHER, after it —
# "<64 chars>\n\n<service> api token". No token format matches and nothing
# precedes the value, so no pattern above can see it. The rule is contextual:
# once a text names a secret anywhere, every long whitespace-free token in it
# that mixes letters and digits and is not a URL is taken to be one — 20+
# characters: the five real values were 23-64, and at 12 "Claude35Sonnet"
# next to the words "api key" was redacted — and ALONE ON ITS LINE: anywhere
# in a line, a live-archive audit hit MusicBrainz ids in lastfm's one-line
# JSON and long identifiers in pasted C# near "foreign key". Never a URL
# (XAML's `xmlns:x="http://…"` lines) and never code shape (`_CODE`). Without
# the label, the same token is a hash or an id and stays — which is what keeps
# a chat archive full of links and commit SHAs from being redacted in bulk.
# `\r` in the trailing run: under (?m) `$` matches before `\n` only, so a
# CRLF line — pasted from a Windows tool or fetched over HTTP — never ended
# the match and its secret stayed (#47). `\S` already stops before `\r`.
_LABEL = re.compile(r"(?i)(?:key|token|pass|passwd|password|passphrase|pwd|secret|"
                    r"парол\w*|ключ\w*|токен\w*)\b")
_BARE = re.compile(r"(?m)^[ \t]*(?!\[REDACTED)(?!\S*://)(?!www\.)"
                   r"(?=\S*\d)(?=\S*[A-Za-z])(?P<v>\S{20,})[ \t\r]*$")
# Code, not a credential: a call, a statement end, a block, an attribute.
# Characters alone cannot tell them apart — two of the five real passwords
# hold punctuation that a character blocklist dropped.
_CODE = re.compile(r"\(.*\)|[;{}]$|=[\"']")


def redact(text: str | None) -> tuple[str | None, Counter]:
    """`text` with every secret replaced, and what was found, by kind.

    Idempotent: redacting redacted text finds nothing. Ingest depends on it —
    the overlap window re-reads rows, and a second redaction that differed
    from the stored text would rewrite the event and clear its segment's
    embedding on every run.
    """
    found: Counter = Counter()
    if not text:
        return text, found
    for kind, pat in PATTERNS:
        def sub(m: re.Match, kind: str = kind) -> str:
            found[kind] += 1
            if "v" in pat.groupindex:
                s, e = m.span("v")
                return (m.string[m.start():s] + f"[REDACTED:{kind}]"
                        + m.string[e:m.end()])
            return f"[REDACTED:{kind}]"
        text = pat.sub(sub, text)
    if _LABEL.search(text):
        def bare(m: re.Match) -> str:
            if _CODE.search(m.group("v")):
                return m.group(0)
            found["bare_secret"] += 1
            s, e = m.span("v")
            return m.string[m.start():s] + "[REDACTED:bare_secret]" + m.string[e:m.end()]
        text = _BARE.sub(bare, text)
    return text, found


def redact_obj(value: Any, found: Counter | None = None) -> tuple[Any, Counter]:
    """`redact` over every string in a JSON-shaped payload, recursively."""
    found = Counter() if found is None else found
    if isinstance(value, str):
        out, f = redact(value)
        found.update(f)
        return out, found
    if isinstance(value, dict):
        return {k: redact_obj(v, found)[0] for k, v in value.items()}, found
    if isinstance(value, list):
        return [redact_obj(v, found)[0] for v in value], found
    return value, found
