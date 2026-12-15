"""Signal definitions: `signals.d/*.toml`, one file one signal.

A definition picks one of four generic rules and binds it to a source and an event
kind; `chronicle.signals.collect` runs them. The rules carry the statistics (every
cut-off is derived at run time from the history the query returns), so a file holds
only what to look at and how to word it:

    gap       a series that normally recurs went quiet (contact gap, coding gap, agent gap)
    outlier   the newest value against its own history (spend, sleep)
    awaiting  an inbound item in a thread with no outbound since, past his own usual wait
    latest    the events of the newest day that has any (board items reaching done)

A numeric value anywhere in a file is rejected: a threshold, window or cap would be a
constant, and the point of these rules is that there is none. Titles and details are
templates over names and counts only (the rule's own variables, never event text).

Shipped definitions live in `chronicle/defaults/signals.d/`. A file in
`CHRONICLE_SIGNALS_DIR` with the same `name` replaces one; a file holding only
`name` and `enabled = false` switches one off.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import defs
from .defs import DefError

RULES = ("gap", "outlier", "awaiting", "latest")

#: the order the shipped signals run in, which is the order `/signals` has always listed
#: them in; a shipped file not named here runs after these, then user files by name
SHIPPED_ORDER = ("contact-gap", "spend", "sleep", "coding-gap", "agent-gap", "board-done",
                 "awaiting-reply")

_COMMON = {"name", "rule", "enabled", "source", "kind", "where", "title", "detail", "subject"}
_PER_RULE = {
    "gap": {"group", "label", "evidence"},
    "outlier": {"period", "field", "aggregate", "direction", "day_from", "extract"},
    "awaiting": {"mine", "thread", "refs", "who"},
    "latest": {"subject_from"},
}
#: what a title or detail may mention: counts, durations and names, never text
_VARS = {
    "gap": {"subject", "quiet", "longest", "usual", "name"},
    "outlier": {"subject", "value", "baseline", "name"},
    "awaiting": {"subject", "who", "ago", "usual", "whose", "wait", "name"},
    "latest": {"subject", "name"},
}
_DEFAULT_TITLE = {"gap": "{subject}", "outlier": "{subject}", "awaiting": "{subject} is waiting for your reply",
                  "latest": "{subject}"}
_DEFAULT_DETAIL = {
    "gap": "no activity for {quiet} days; the longest earlier break was {longest}",
    "outlier": "{value:fixed=1} against a median of {baseline:fixed=1}",
    "awaiting": "{who} wrote {ago} ago and has had no reply from you; you usually answer {whose} within {usual}",
    "latest": "{name}",
}
_ARITH = re.compile(r"^[\d\s.+\-*/()]*(\{\d+\}[\d\s.+\-*/()]*)+$")


@dataclass
class SignalDef:
    name: str
    rule: str = ""
    enabled: bool = True
    source: str = ""
    kind: list[str] = field(default_factory=list)
    where: list[defs.Clause] = field(default_factory=list)
    title: str = ""
    detail: str = ""
    subject: str = ""
    file: str = ""
    shipped: bool = False
    # gap
    group: str = ""
    label: str = ""
    evidence: bool = False
    # outlier
    period: str = "month"
    value_field: str = ""
    aggregate: str = ""
    direction: str = "high"
    day_from: str = ""
    extract: dict = field(default_factory=dict)
    # awaiting
    mine: defs.Clause | None = None
    thread: str = ""
    refs: str = ""
    who: str = ""
    # latest
    subject_from: str = ""

    @property
    def extract_pattern(self) -> str:
        return self.extract.get("pattern", "")


@dataclass
class Loaded:
    defs: dict[str, SignalDef] = field(default_factory=dict)   # in run order, disabled ones included
    errors: list[DefError] = field(default_factory=list)

    def active(self) -> list[SignalDef]:
        return [d for d in self.defs.values() if d.enabled]


def _reject_numbers(file: Path, node: Any, path: str = "") -> None:
    if isinstance(node, bool):
        return
    if isinstance(node, (int, float)):
        raise DefError(file, path, "a number is a threshold, window or cap; none is allowed in a signal "
                                   "definition, every cut-off is derived from the history at run time")
    if isinstance(node, dict):
        for k, v in node.items():
            _reject_numbers(file, v, f"{path}.{k}" if path else str(k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _reject_numbers(file, v, f"{path}[{i}]")


def _event_field(file: Path, text: str, key: str) -> str:
    try:
        defs.sql_field(text)
    except ValueError as exc:
        raise DefError(file, key, str(exc)) from None
    return text


def _clauses(file: Path, table: dict, key: str) -> list[defs.Clause]:
    out = []
    for i, text in enumerate(defs.str_list(file, table, key) or []):
        where = f"{key}[{i}]"
        c = defs.parse_clause(text, file, where)
        if c.has_number():
            raise DefError(file, where, "compares against a number; a threshold is derived at run time, "
                                        "not written in a file")
        try:
            defs.clause_sql(c)
        except ValueError as exc:
            raise DefError(file, where, str(exc)) from None
        out.append(c)
    return out


def parse(file: Path, data: dict, shipped: bool = False) -> SignalDef:
    """One definition, strictly: any unknown field, number, secret or bad template raises DefError."""
    defs.check_no_literal_secrets(file, data)
    _reject_numbers(file, data)
    name = defs.expect(file, data, "name", str, default=file.stem)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name):
        raise DefError(file, "name", "use lowercase letters, digits, - and _ (it becomes the signal kind)")
    rule = defs.expect(file, data, "rule", str, required=True)
    if rule not in RULES:
        raise DefError(file, "rule", f"must be one of {', '.join(RULES)}")
    defs.check_keys(file, data, _COMMON | _PER_RULE[rule])
    d = SignalDef(name=name, rule=rule, file=str(file), shipped=shipped)
    d.enabled = defs.expect(file, data, "enabled", bool, default=True)
    d.source = defs.expect(file, data, "source", str, required=True)
    if not re.fullmatch(r"[\w.-]+", d.source):
        raise DefError(file, "source", "a source name")
    d.kind = defs.str_list(file, data, "kind") or []
    d.where = _clauses(file, data, "where")
    d.subject = defs.expect(file, data, "subject", str, default="")
    d.title = defs.expect(file, data, "title", str, default=_DEFAULT_TITLE[rule])
    d.detail = defs.expect(file, data, "detail", str, default=_DEFAULT_DETAIL[rule])
    for key in ("title", "detail"):
        defs.check_template(getattr(d, key), file, key, _VARS[rule])

    def path(key: str, default: str = "") -> str:
        v = defs.expect(file, data, key, str, default=default)
        return _event_field(file, v, key) if v else v

    if rule == "gap":
        d.group, d.label = path("group"), path("label")
        d.evidence = defs.expect(file, data, "evidence", bool, default=False)
        if d.label and not d.group:
            raise DefError(file, "label", "needs `group`: a label names one group")
    elif rule == "outlier":
        d.period = defs.expect(file, data, "period", str, default="month")
        if d.period not in ("month", "day"):
            raise DefError(file, "period", "must be 'month' or 'day'")
        d.direction = defs.expect(file, data, "direction", str, default="high")
        if d.direction not in ("high", "low"):
            raise DefError(file, "direction", "must be 'high' or 'low'")
        d.value_field = path("field")
        d.aggregate = defs.expect(file, data, "aggregate", str, default="sum" if d.value_field else "")
        if d.aggregate not in ("", "sum"):
            raise DefError(file, "aggregate", "only 'sum' (of absolute values per period)")
        d.day_from = path("day_from")
        ex = defs.expect(file, data, "extract", dict, default={})
        if ex:
            defs.check_keys(file, ex, {"pattern", "value"}, "extract.")
            pat = defs.expect(file, ex, "pattern", str, "extract.", required=True)
            val = defs.expect(file, ex, "value", str, "extract.", required=True)
            try:
                groups = re.compile(pat).groups
            except re.error as exc:
                raise DefError(file, "extract.pattern", f"not a regular expression: {exc}") from None
            used = [int(n) for n in re.findall(r"\{(\d+)\}", val)]
            if not _ARITH.match(val) or any(n < 1 or n > groups for n in used):
                raise DefError(file, "extract.value", f"arithmetic over the pattern's groups, e.g. "
                                                      f"'{{1}} + {{2}} / 60.0' (the pattern has {groups})")
            d.extract = {"pattern": pat, "value": val}
        if bool(d.value_field) == bool(d.extract):
            raise DefError(file, "field", "give exactly one of `field` (summed per period) or `extract`")
        if d.extract and d.period != "day":
            raise DefError(file, "extract", "needs period = 'day'")
        if d.day_from and d.period != "day":
            raise DefError(file, "day_from", "needs period = 'day'")
    elif rule == "awaiting":
        text = defs.expect(file, data, "mine", str, required=True)
        d.mine = defs.parse_clause(text, file, "mine")
        _clauses(file, {"mine": [text]}, "mine")
        _event_field(file, d.mine.field, "mine")
        d.thread, d.refs, d.who = path("thread"), path("refs"), path("who")
        if bool(d.thread) == bool(d.refs):
            raise DefError(file, "thread", "give exactly one of `thread` (events of one thread share this field) "
                                           "or `refs` (a list of the ids an event answers)")
    else:
        d.subject_from = path("subject_from")
    return d


def _read(file: Path) -> dict:
    return defs.read_toml(file)


def _is_switch(data: dict) -> bool:
    return set(data) <= {"name", "enabled"} and "enabled" in data


@lru_cache(maxsize=1)
def _shipped_cached() -> tuple[tuple[str, SignalDef], ...]:
    found: dict[str, SignalDef] = {}
    for f in defs.toml_files(defs.shipped_dir("signals.d")):
        d = parse(f, _read(f), shipped=True)
        found[d.name] = d
    order = [n for n in SHIPPED_ORDER if n in found] + sorted(n for n in found if n not in SHIPPED_ORDER)
    return tuple((n, found[n]) for n in order)


def shipped() -> dict[str, SignalDef]:
    return dict(_shipped_cached())


def load(directory: Path | None = None) -> Loaded:
    """Shipped definitions, then the user's: same name replaces or (enabled = false) disables."""
    out = Loaded(defs=shipped())
    for f in defs.toml_files(directory or defs.signals_dir()):
        try:
            data = _read(f)
            if _is_switch(data):
                name = defs.expect(f, data, "name", str, default=f.stem)
                enabled = defs.expect(f, data, "enabled", bool, required=True)
                if name in out.defs:
                    # a copy: the shipped objects are cached and shared
                    out.defs[name] = replace(out.defs[name], enabled=enabled)
                elif enabled:
                    raise DefError(f, "name", f"there is no signal {name!r} to switch on")
                continue
            d = parse(f, data)
            if d.name in out.defs and not out.defs[d.name].shipped:
                raise DefError(f, "name", f"{d.name!r} is already defined in {out.defs[d.name].file}")
            out.defs[d.name] = d
        except DefError as exc:
            out.errors.append(exc)
    return out


def active(directory: Path | None = None) -> list[SignalDef]:
    return load(directory).active()
