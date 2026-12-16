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

The shipped definitions (`chronicle/defaults/sources.d/`, today the mail one) load first; a
file in the sources directory with the same `name` replaces it, and one holding only
`name` and `enabled = false` switches it off. A plugin is a `.py` file that registers an
`Adapter` with `@register` and may set `tier`, `why`, `bank` and `caution` on the class.
"""

from __future__ import annotations

import importlib.util
import logging
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from . import defs, readers
from .adapters.base import ADAPTERS, Adapter, Density, SourceEvent, coerce_ts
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


@dataclass
class Registry:
    sources: dict[str, SourceDef] = field(default_factory=dict)
    plugins: dict[str, str] = field(default_factory=dict)     # source name -> plugin file
    errors: list[DefError] = field(default_factory=list)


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
#  The registry: shipped definitions, the user's, plugins
# ---------------------------------------------------------------------------

_shipped_defs: dict[str, SourceDef] | None = None
_cache: Registry | None = None
#: what this module added to the global tables, so `reset` can put them back exactly
_added_adapters: set[str] = set()
_added_policies: set[str] = set()
_replaced_policies: dict[str, Any] = {}
_permanent: set[str] = set()


def _sources():
    from . import sources
    return sources


def _policy_of(d: SourceDef):
    s = _sources()
    return s.SourcePolicy(d.name, d.density, s.Tier(d.tier), d.bank, d.why, d.caution)


def _put_policy(policy, permanent: bool = False) -> None:
    s = _sources()
    old = s.BY_SOURCE.get(policy.source)
    if old is not None:
        if old == policy:
            return
        i = s.POLICIES.index(old)
        s.POLICIES[i] = policy
        if not permanent and policy.source not in _permanent:
            _replaced_policies.setdefault(policy.source, old)
    else:
        at = max((i + 1 for i, p in enumerate(s.POLICIES) if p.tier <= policy.tier), default=0)
        s.POLICIES.insert(at, policy)
        if not permanent:
            _added_policies.add(policy.source)
    s.BY_SOURCE[policy.source] = policy
    if permanent:
        _permanent.add(policy.source)


def _class_for(d: SourceDef) -> type[Adapter]:
    cls = ADAPTERS.get(d.name)
    if cls is not None:
        return cls
    cls = type(f"Declared_{d.name.replace('-', '_')}", (DeclaredAdapter,),
               {"source": d.name, "density": d.density, "show_sample": d.show_sample,
                "__module__": __name__})
    ADAPTERS[d.name] = cls
    _added_adapters.add(d.name)
    return cls


def shipped_definitions() -> dict[str, SourceDef]:
    global _shipped_defs
    if _shipped_defs is None:
        found = {}
        for f in defs.toml_files(defs.shipped_dir("sources.d")):
            d = parse(f, defs.read_toml(f), shipped=True)
            found[d.name] = d
        _shipped_defs = found
    return _shipped_defs


def install_shipped() -> None:
    """Called once from `chronicle.sources`: the shipped definitions' policies, permanently."""
    for d in shipped_definitions().values():
        _put_policy(_policy_of(d), permanent=True)
        if d.name not in ADAPTERS:
            _class_for(d)
            _added_adapters.discard(d.name)


def reset() -> None:
    """Forget everything `load` added; the shipped definitions stay."""
    global _cache
    s = _sources()
    for name in _added_adapters:
        ADAPTERS.pop(name, None)
    for name in _added_policies:
        p = s.BY_SOURCE.pop(name, None)
        if p in s.POLICIES:
            s.POLICIES.remove(p)
    for name, old in _replaced_policies.items():
        cur = s.BY_SOURCE.get(name)
        if cur in s.POLICIES:
            s.POLICIES[s.POLICIES.index(cur)] = old
        s.BY_SOURCE[name] = old
    _added_adapters.clear()
    _added_policies.clear()
    _replaced_policies.clear()
    _cache = None


def _load_plugins(reg: Registry) -> None:
    pdir = defs.plugins_dir()
    try:
        files = sorted(p for p in pdir.glob("*.py") if p.is_file() and not p.name.startswith("_"))
    except OSError:
        files = []
    for f in files:
        before = set(ADAPTERS)
        mod = f"chronicle_plugin_{f.stem}"
        try:
            spec = importlib.util.spec_from_file_location(mod, f)
            module = importlib.util.module_from_spec(spec)
            sys.modules[mod] = module
            spec.loader.exec_module(module)
        except BaseException as exc:                      # noqa: BLE001 (a plugin must not stop the rest)
            for name in set(ADAPTERS) - before:
                ADAPTERS.pop(name, None)
            sys.modules.pop(mod, None)
            if isinstance(exc, (KeyboardInterrupt, SystemExit)) and not isinstance(exc, SystemExit):
                raise
            reg.errors.append(DefError(f, "(file)", f"{type(exc).__name__}: {exc}"))
            continue
        s = _sources()
        for name in sorted(set(ADAPTERS) - before):
            cls = ADAPTERS[name]
            _added_adapters.add(name)
            reg.plugins[name] = str(f)
            _put_policy(s.SourcePolicy(
                name, cls.density, s.Tier(getattr(cls, "tier", 4)), getattr(cls, "bank", None),
                getattr(cls, "why", f"plugin {f.name}"), getattr(cls, "caution", None)))


def load() -> Registry:
    """Read every definition and plugin afresh. Errors are collected, never raised: one bad
    file must not take the other sources down (rule 2)."""
    global _cache
    reset()
    install_shipped()
    reg = Registry(sources=dict(shipped_definitions()))
    for f in defs.toml_files(defs.sources_dir()):
        try:
            data = defs.read_toml(f)
            if set(data) <= {"name", "enabled"} and "enabled" in data:
                name = defs.expect(f, data, "name", str, default=f.stem)
                if not defs.expect(f, data, "enabled", bool, required=True):
                    reg.sources.pop(name, None)
                elif name not in reg.sources:
                    raise DefError(f, "name", f"there is no source {name!r} to switch on")
                continue
            d = parse(f, data)
            if d.name in reg.sources and not reg.sources[d.name].shipped:
                raise DefError(f, "name", f"{d.name!r} is already defined in {reg.sources[d.name].file}")
            if d.name in ADAPTERS and d.name not in reg.sources:
                raise DefError(f, "name", f"{d.name!r} is a built-in adapter; pick another name")
            if d.name in ADAPTERS and not issubclass(ADAPTERS[d.name], DeclaredAdapter):
                raise DefError(f, "name", f"{d.name!r} is a built-in adapter; pick another name")
            _class_for(d)
            _put_policy(_policy_of(d))
            reg.sources[d.name] = d
        except DefError as exc:
            reg.errors.append(exc)
    _load_plugins(reg)
    _cache = reg
    return reg


def ensure_loaded() -> Registry:
    return _cache if _cache is not None else load()


def is_declared(name: str) -> bool:
    reg = ensure_loaded()
    return name in reg.sources or name in reg.plugins


def build(name: str) -> Adapter | None:
    """The adapter for a declared or plugin source, or None when it is not wired here (a
    connection variable is unset). Raises KeyError for a name that is neither."""
    reg = ensure_loaded()
    d = reg.sources.get(name)
    if d is not None:
        if d.impl.unset_env():
            return None
        return getattr(ADAPTERS[name], "from_definition", DeclaredAdapter.from_definition)(d)
    if name in reg.plugins:
        cls = ADAPTERS[name]
        return cls.from_env() if hasattr(cls, "from_env") else cls()
    raise KeyError(name)


def problems() -> list[DefError]:
    """What is wrong with the definitions as they stand: parse errors, plugins that did not
    load, and for the user's own sources a connection variable that is unset or a path that
    is not there. A shipped definition with its variable unset is simply not wired: no error."""
    reg = ensure_loaded()
    out = list(reg.errors)
    for d in reg.sources.values():
        if d.shipped:
            continue
        for key, var in d.impl.unset_env():
            out.append(DefError(d.file, key, f"environment variable {var} is not set"))
        if not d.impl.unset_env():
            out.extend(d.impl.problems())
    return out
