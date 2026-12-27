"""Declared sources: a source is a TOML file, not a code change and a release.

    /etc/chronicle/sources.d/notes.toml     (CHRONICLE_SOURCES_DIR)
    /etc/chronicle/plugins/weather.py       (CHRONICLE_PLUGINS_DIR, for what no reader covers)

A definition names a reader (`chronicle.readers`) and says, in four optional tables, how
its rows become events:

    [filter]   include / exclude: clauses over the record (`h.precedence in ['bulk']`)
    [map]      ts, source_id, text, actor, kind, thread_key, payload, [[map.case]] ...
    [redact]   patterns, drop: scrub before the worker ever sees it
    rollup     { gap = "derived", by = "{project}" } for TELEMETRY (see chronicle.rollup)

Everything is validated up front against a closed schema: a typo, a literal secret or a
template over a field the reader does not give is a `DefError` naming the file and the
field, which `python -m chronicle.doctor` prints and exits non-zero on. Connection values
are only ever the NAME of an environment variable (`dsn_env`, `token_env`, `path_env`).

This module parses a definition and builds its adapter; the registry that finds and loads them
is in `chronicle.sources`.

The shipped definitions (`chronicle/defaults/sources.d/`, today the mail one) load first; a
file in the sources directory with the same `name` replaces it, and one holding only
`name` and `enabled = false` switches it off. A plugin is a `.py` file that registers an
`Adapter` with `@register` and may set `tier`, `why`, `bank` and `caution` on the class.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from . import defs, readers
from .adapters.base import Adapter, Density, SourceEvent, coerce_ts
from .defs import DefError
from .rollup import rollup as run_rollup
from .rollup import span_record

log = logging.getLogger(__name__)

_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
_COMMON = {"name", "reader", "enabled", "density", "tier", "bank", "why", "caution", "show_sample",
           "filter", "map", "redact", "rollup"}
_MAP_KEYS = {"ts", "watermark", "source_id", "text", "actor", "kind", "thread_key", "reply_to"}
_ROLLUP_FIELDS = {"start", "end", "count", "group", "minutes"}
#: which defaults file a reader starts from
_READER_DEFAULTS = {"maildir": "maildir", "mbox": "maildir"}


@dataclass
class Map:
    values: dict[str, str] = field(default_factory=dict)
    payload: dict[str, Any] | None = None
    cases: list[tuple[defs.Clause, dict[str, str], dict | None]] = field(default_factory=list)


@dataclass
class SourceDef:
    name: str
    file: str
    reader: str                    # the reader's name: "maildir", "sqlite" ...
    impl: readers.Reader
    table: dict
    density: Density = Density.DISCRETE
    tier: int = 4
    bank: str | None = None
    why: str = ""
    caution: str | None = None
    show_sample: bool = True
    include: list[defs.Clause] = field(default_factory=list)
    exclude: list[defs.Clause] = field(default_factory=list)
    map: Map = field(default_factory=Map)
    patterns: list[re.Pattern] = field(default_factory=list)
    replacement: str = "[redacted]"
    drop: list[str] = field(default_factory=list)
    rollup: dict | None = None
    shipped: bool = False


# ---------------------------------------------------------------------------
#  Parsing one definition
# ---------------------------------------------------------------------------

def _reader_defaults(kind: str) -> dict:
    stem = _READER_DEFAULTS.get(kind)
    if not stem:
        return {}
    return defs.read_toml(defs.shipped_dir("readers") / f"{stem}.toml")


def _template_ok(file, key: str, tpl: Any, known: set[str] | None) -> None:
    if not isinstance(tpl, str):
        raise DefError(file, key, "must be a string template, e.g. \"{column}\"")
    defs.check_template(tpl, file, key, known)


def _check_clause(file, key: str, text: str, rd: readers.Reader, rolled: bool) -> defs.Clause:
    c = defs.parse_clause(text, file, key)
    root = c.field.split(".")[0]
    if root in rd.LATE:
        raise DefError(file, key, f"`{root}` only exists after the filters have run; filter on another field")
    if rd.FIELDS is not None and not rolled and root not in rd.FIELDS:
        raise DefError(file, key, f"unknown field {root!r}; this reader gives: {', '.join(sorted(rd.FIELDS))}")
    return c


def _parse_map(file, raw: dict, rd: readers.Reader, known: set[str] | None) -> Map:
    defs.check_keys(file, raw, _MAP_KEYS | {"payload", "case"}, "map.")
    m = Map()
    for k in _MAP_KEYS & set(raw):
        _template_ok(file, f"map.{k}", raw[k], known)
        m.values[k] = raw[k]
    if "payload" in raw:
        pl = defs.expect(file, raw, "payload", dict, "map.")
        for k, v in pl.items():
            _template_ok(file, f"map.payload.{k}", v, known)
        m.payload = dict(pl)
    for i, case in enumerate(defs.expect(file, raw, "case", list, "map.", default=[])):
        where = f"map.case[{i}]"
        if not isinstance(case, dict):
            raise DefError(file, where, "must be a table")
        defs.check_keys(file, case, _MAP_KEYS | {"payload", "when"}, f"{where}.")
        when = defs.parse_clause(defs.expect(file, case, "when", str, f"{where}.", required=True),
                                 file, f"{where}.when")
        vals = {}
        for k in _MAP_KEYS & set(case):
            _template_ok(file, f"{where}.{k}", case[k], known)
            vals[k] = case[k]
        pl = None
        if "payload" in case:
            pl = dict(defs.expect(file, case, "payload", dict, f"{where}."))
            for k, v in pl.items():
                _template_ok(file, f"{where}.payload.{k}", v, known)
        m.cases.append((when, vals, pl))
    return m


def parse(file: Path | str, data: dict, shipped: bool = False) -> SourceDef:
    """One definition, strictly: an unknown field, a literal secret, a bad template or a
    missing required value raises DefError naming the file and the field."""
    file = Path(file)
    defs.check_no_literal_secrets(file, data)
    name = defs.expect(file, data, "name", str, default=file.stem)
    if not _NAME.fullmatch(name):
        raise DefError(file, "name", "use lowercase letters, digits, - and _ (it becomes the source name)")
    kind = defs.expect(file, data, "reader", str, required=True)
    if kind not in readers.READERS:
        raise DefError(file, "reader", f"one of {', '.join(sorted(readers.READERS))}")
    cls = readers.READERS[kind]
    defs.check_keys(file, data, _COMMON | cls.OPTIONS)
    base = _reader_defaults(kind)
    merged = {**data}
    for tbl in ("filter", "map"):
        if tbl in base or tbl in data:
            user = defs.expect(file, data, tbl, dict, default={})
            merged[tbl] = {**base.get(tbl, {}), **user}
    rd = cls(file, data)
    d = SourceDef(name=name, file=str(file), reader=kind, impl=rd, table=data, shipped=shipped)
    dens = defs.expect(file, data, "density", str, default="discrete")
    try:
        d.density = Density(dens)
    except ValueError:
        raise DefError(file, "density", f"one of {', '.join(x.value for x in Density)}") from None
    d.tier = defs.expect(file, data, "tier", int, default=4)
    if not 1 <= d.tier <= 4:
        raise DefError(file, "tier", "1 (core), 2 (behaviour), 3 (artifact) or 4 (ambient)")
    d.bank = defs.expect(file, data, "bank", str)
    d.why = defs.expect(file, data, "why", str, default=f"declared source {name} ({file.name})")
    d.caution = defs.expect(file, data, "caution", str)
    d.show_sample = defs.expect(file, data, "show_sample", bool, default=True)

    ru = defs.expect(file, data, "rollup", dict)
    if ru is not None:
        defs.check_keys(file, ru, {"gap", "by", "at", "collect"}, "rollup.")
        if defs.expect(file, ru, "gap", str, "rollup.", required=True) != "derived":
            raise DefError(file, "rollup.gap", "only \"derived\": a gap written into a file is a guess "
                                               "frozen on the day it was typed; it is read off the data")
        if "by" in ru:
            _template_ok(file, "rollup.by", ru["by"], rd.FIELDS)
        defs.expect(file, ru, "at", str, "rollup.")
        defs.str_list(file, ru, "collect", "rollup.")
        d.rollup = {"by": ru.get("by", ""), "at": ru.get("at", ""), "collect": tuple(ru.get("collect", ()))}
    rolled = d.rollup is not None
    known = None if rolled or rd.FIELDS is None else rd.FIELDS

    flt = merged.get("filter", {})
    defs.check_keys(file, flt, {"include", "exclude"}, "filter.")
    for key, into in (("include", d.include), ("exclude", d.exclude)):
        for i, text in enumerate(defs.str_list(file, flt, key, "filter.") or []):
            into.append(_check_clause(file, f"filter.{key}[{i}]", text, rd, rolled))

    d.map = _parse_map(file, merged.get("map", {}), rd, known)
    for key in ("ts", "source_id"):
        if key not in d.map.values:
            raise DefError(file, f"map.{key}", "required: it is how an event gets its time and its identity "
                                               "(`ts = \"{column}\"`)")

    red = defs.expect(file, data, "redact", dict, default={})
    defs.check_keys(file, red, {"patterns", "replacement", "drop"}, "redact.")
    for i, pat in enumerate(defs.str_list(file, red, "patterns", "redact.") or []):
        try:
            d.patterns.append(re.compile(pat))
        except re.error as exc:
            raise DefError(file, f"redact.patterns[{i}]", f"not a regular expression: {exc}") from None
    d.replacement = defs.expect(file, red, "replacement", str, "redact.", default="[redacted]")
    d.drop = defs.str_list(file, red, "drop", "redact.") or []
    return d


# ---------------------------------------------------------------------------
#  The adapter a definition becomes
# ---------------------------------------------------------------------------

def _jsonable(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, bytes):
        return v.decode("utf-8", errors="replace")
    if isinstance(v, (list, tuple, set)):
        return [_jsonable(x) for x in (sorted(v, key=str) if isinstance(v, set) else v)]
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    return v


class DeclaredAdapter(Adapter):
    """An adapter whose behaviour is a `SourceDef`. `definition` is a class attribute on the
    generated subclass; an instance may carry its own (the mail facade does)."""

    definition: SourceDef

    def __init__(self, definition: SourceDef | None = None):
        if definition is not None:
            self.definition = definition
            self.source = definition.name
            self.density = definition.density
            self.show_sample = definition.show_sample

    @classmethod
    def from_definition(cls, d: SourceDef) -> "DeclaredAdapter":
        return cls(d)

    # -- pipeline: filter -> enrich -> map -> redact
    def _passes(self, rec: dict) -> bool:
        d = self.definition
        if any(not defs.eval_clause(c, rec) for c in d.include):
            return False
        return not any(defs.eval_clause(c, rec) for c in d.exclude)

    def _scrub(self, text: str) -> str:
        for p in self.definition.patterns:
            text = p.sub(self.definition.replacement, text)
        return text

    def _scrub_value(self, v: Any) -> Any:
        if isinstance(v, str):
            return self._scrub(v)
        if isinstance(v, list):
            return [self._scrub_value(x) for x in v]
        if isinstance(v, dict):
            return {k: self._scrub_value(x) for k, x in v.items()}
        return v

    def _event(self, rec: dict) -> SourceEvent:
        d = self.definition
        vals, payload = dict(d.map.values), d.map.payload
        for when, over, pl in d.map.cases:
            if defs.eval_clause(when, rec):
                vals.update(over)
                if pl is not None:
                    payload = pl
        ts = coerce_ts(defs.render_value(vals["ts"], rec))
        if ts is None:
            raise ValueError("no usable timestamp")
        ts = readers.utc(ts)
        sid = defs.render_value(vals["source_id"], rec)
        if sid in (None, ""):
            raise ValueError("empty source_id")
        wm = coerce_ts(defs.render_value(vals["watermark"], rec)) if "watermark" in vals else None

        def one(key: str) -> str | None:
            v = defs.render_value(vals[key], rec) if key in vals else None
            return None if v in (None, "") else str(v)

        if payload is None:
            body = {k: v for k, v in rec.items() if not k.startswith("_")}
        else:
            body = {k: defs.render_value(t, rec) for k, t in payload.items()}
        body = _jsonable(body)
        for k in d.drop:
            body.pop(k, None)
        text = self._scrub(defs.render(vals["text"], rec)) if "text" in vals else ""
        return SourceEvent(
            source=self.source, source_id=str(sid), ts=ts, text=text, actor=one("actor"),
            kind=one("kind"), payload=self._scrub_value(body), reply_to=one("reply_to"),
            thread_key=one("thread_key") or self.source,
            watermark_ts=readers.utc(wm) if wm else None)

    def _events(self, rows: Iterator[dict]) -> Iterator[SourceEvent]:
        skipped, why = 0, ""
        rd = self.definition.impl
        for rec in rows:
            try:
                if not self._passes(rec):
                    continue
                rd.enrich(rec)
                yield self._event(rec)
            except Exception as exc:                      # noqa: BLE001
                skipped, why = skipped + 1, why or f"{type(exc).__name__}: {exc}"
        if skipped:
            log.warning("%s: skipped %d record(s): %s", self.source, skipped, why)

    def _rolled(self, rows: Iterator[dict], since, until) -> Iterator[SourceEvent]:
        ru = self.definition.rollup
        timed = []
        skipped = 0
        for rec in rows:
            try:
                if not self._passes(rec):
                    continue
                at = ru["at"] and defs.lookup(rec, ru["at"]) or next(iter(rec.values()), None)
                t = coerce_ts(at)
                if t is None:
                    raise ValueError("no usable time")
                timed.append((readers.utc(t), defs.render(ru["by"], rec) if ru["by"] else "", rec))
            except Exception:                              # noqa: BLE001
                skipped += 1
        if skipped:
            log.warning("%s: %d row(s) without a usable time were left out of the rollup", self.source, skipped)
        spans = run_rollup(timed, until, datetime.now(timezone.utc), ru["collect"], defs.lookup)
        evs = list(self._events(iter([span_record(s, ru["collect"]) for s in spans])))
        if not self.definition.impl.PREFILTERED:
            # a reader that hands over every row cannot have cut at `since`; the span END is the
            # watermark (fact 5), so spans already ingested drop out here instead of duplicating
            evs = [e for e in evs
                   if (since is None or e.watermark_ts > since) and (until is None or e.watermark_ts <= until)]
        evs.sort(key=lambda e: (e.watermark_ts, e.source_id))
        yield from evs

    @property
    def part_key(self) -> str | None:
        """The payload key a reader keeps a separate resume point for (a mail folder), or None."""
        return self.definition.impl.PART

    def fetch(self, since: datetime | None = None, until: datetime | None = None,
              known: dict[str, datetime | None] | None = None) -> Iterator[SourceEvent]:
        since = readers.utc(since) if since else None
        until = readers.utc(until) if until else None
        rd = self.definition.impl
        rows = rd.records(since, until, known) if rd.PART else rd.records(since, until)
        if self.definition.rollup is not None:
            yield from self._rolled(rows, since, until)
        elif rd.PREFILTERED or rd.ORDERED:
            yield from self._events(rows)
        else:
            evs = [e for e in self._events(rows)
                   if (since is None or e.watermark_ts > since) and (until is None or e.watermark_ts <= until)]
            evs.sort(key=lambda e: (e.watermark_ts, e.source_id))
            yield from evs


def with_options(d: SourceDef, **options: Any) -> SourceDef:
    """The same definition with reader options replaced (an explicit value beats the
    `*_env` variable that would otherwise supply it). Used by the mail facade."""
    table = {k: v for k, v in d.table.items()}
    for k, v in options.items():
        table[k] = v
        table.pop(f"{k}_env", None)
    if "path" in options:
        table.pop("path_env", None)
    return parse(d.file, table, shipped=d.shipped)


# ---------------------------------------------------------------------------
#  Shipped definitions
# ---------------------------------------------------------------------------

_shipped_defs: dict[str, SourceDef] | None = None


def shipped_definitions() -> dict[str, SourceDef]:
    global _shipped_defs
    if _shipped_defs is None:
        found = {}
        for f in defs.toml_files(defs.shipped_dir("sources.d")):
            d = parse(f, defs.read_toml(f), shipped=True)
            found[d.name] = d
        _shipped_defs = found
    return _shipped_defs
