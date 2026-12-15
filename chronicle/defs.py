"""Definition files: how a source or a signal is described in TOML, and what is rejected.

A definition is DATA. Everything a file can say is checked here against a closed
schema, so a typo is an error that names the file and the field, not a source that
silently reads nothing. Three things are refused outright because each one has
bitten a self-hosted tool before:

  * a field the schema does not know (a typo, or a knob that does not exist);
  * a literal secret: credentials are only ever the NAME of an environment variable
    (`dsn_env = "X"`), never a value, and anything that looks like a credential in
    any string of the file is an error (the same patterns `chronicle.redact` uses);
  * in a signal, a number: a cut-off written into a file is a guess frozen at the
    day it was typed. The yardstick is his own history, derived at run time.

Also here, because sources and signals share them: the filter grammar (one clause is
`FIELD OP VALUE`, evaluated in Python over a record or turned into SQL over the
`event` table) and the small template language for `[map]` (`{a|b}` first non-empty,
`[[ - {snippet}]]` dropped when a field in it is empty, `{x:trunc=160}` filters).
"""

from __future__ import annotations

import ast
import os
import re
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_SOURCES_DIR = "/etc/chronicle/sources.d"
DEFAULT_SIGNALS_DIR = "/etc/chronicle/signals.d"
DEFAULT_PLUGINS_DIR = "/etc/chronicle/plugins"


class DefError(ValueError):
    """A definition problem; always carries the file and the field it is about."""

    def __init__(self, file: Path | str, field: str, message: str):
        self.file, self.field, self.message = str(file), field, message
        super().__init__(f"{self.file}: {field}: {message}")


def sources_dir() -> Path:
    return Path(os.environ.get("CHRONICLE_SOURCES_DIR") or DEFAULT_SOURCES_DIR)


def signals_dir() -> Path:
    return Path(os.environ.get("CHRONICLE_SIGNALS_DIR") or DEFAULT_SIGNALS_DIR)


def plugins_dir() -> Path:
    return Path(os.environ.get("CHRONICLE_PLUGINS_DIR") or DEFAULT_PLUGINS_DIR)


def shipped_dir(kind: str) -> Path:
    """`sources.d` or `signals.d` inside the package: the definitions that ship."""
    return Path(__file__).parent / "defaults" / kind


def read_toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise DefError(path, "(file)", f"not valid TOML: {exc}") from None
    except OSError as exc:
        raise DefError(path, "(file)", f"unreadable: {exc.strerror or exc}") from None


def toml_files(directory: Path) -> list[Path]:
    try:
        return sorted(p for p in directory.glob("*.toml") if p.is_file())
    except OSError:
        return []


# ---------------------------------------------------------------------------
#  Schema checks shared by sources and signals
# ---------------------------------------------------------------------------

#: A key that names a credential and does not end in `_env` is a literal secret by
#: construction. Schemas would reject it as unknown anyway; this says why.
_SECRET_KEY = re.compile(r"(?i)(^|_)(token|password|passwd|passphrase|secret|api_?key|apikey|dsn|"
                         r"credential|auth|bearer|key)$")


#: keys that end in a credential word but name data, not a credential
_NOT_SECRET = {"thread_key", "sort_key", "group_key", "dedupe_key"}


def walk_strings(node: Any, path: str = "") -> Iterable[tuple[str, str, str]]:
    """(dotted path, last key, string value) for every string in a parsed file."""
    if isinstance(node, dict):
        for k, v in node.items():
            yield from walk_strings(v, f"{path}.{k}" if path else str(k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from walk_strings(v, f"{path}[{i}]")
    elif isinstance(node, str):
        yield path, re.split(r"[.\[]", path)[-1] if path else "", node


def check_no_literal_secrets(file: Path, data: dict) -> None:
    from .redact import redact
    for path, key, value in walk_strings(data):
        last = path.split(".")[-1].split("[")[0]
        if _SECRET_KEY.search(last) and last not in _NOT_SECRET and not last.endswith("_env") and value.strip():
            raise DefError(file, path, "looks like a literal secret; give the NAME of an environment "
                                       f"variable instead (`{last}_env = \"NAME\"`)")
        _, found = redact(value)
        if found:
            raise DefError(file, path, f"contains what looks like a secret ({', '.join(sorted(found))}); "
                                       "reference an environment variable by name instead")


def check_keys(file: Path, table: dict, allowed: Iterable[str], where: str = "") -> None:
    allowed = set(allowed)
    for k in table:
        if k not in allowed:
            hint = ""
            close = [a for a in sorted(allowed) if a.startswith(k[:3])] if len(k) >= 3 else []
            if close:
                hint = f" (did you mean {', '.join(repr(c) for c in close[:3])}?)"
            raise DefError(file, f"{where}{k}", f"unknown field{hint}")


def expect(file: Path, table: dict, key: str, kinds: type | tuple, where: str = "",
           required: bool = False, default: Any = None) -> Any:
    if key not in table:
        if required:
            raise DefError(file, f"{where}{key}", "required")
        return default
    v = table[key]
    if isinstance(v, bool) and bool not in (kinds if isinstance(kinds, tuple) else (kinds,)):
        raise DefError(file, f"{where}{key}", f"must be {_names(kinds)}")
    if not isinstance(v, kinds):
        raise DefError(file, f"{where}{key}", f"must be {_names(kinds)}")
    return v


def _names(kinds) -> str:
    ks = kinds if isinstance(kinds, tuple) else (kinds,)
    return " or ".join({str: "a string", int: "an integer", bool: "true or false", list: "a list",
                        dict: "a table", float: "a number"}.get(k, k.__name__) for k in ks)


def str_list(file: Path, table: dict, key: str, where: str = "") -> list[str] | None:
    v = expect(file, table, key, list, where)
    if v is None:
        return None
    for i, x in enumerate(v):
        if not isinstance(x, str):
            raise DefError(file, f"{where}{key}[{i}]", "must be a string")
    return list(v)


# ---------------------------------------------------------------------------
#  Filter grammar:  FIELD OP VALUE
# ---------------------------------------------------------------------------

_FIELD = r"[A-Za-z_][\w-]*(?:\.[\w-]+)*"
_CLAUSE = re.compile(rf"^\s*(?P<field>{_FIELD})\s+(?P<op>not in|in|contains|exists|missing|!=|=|!~|~|>=|<=|>|<)"
                     r"(?:\s+(?P<value>.+?))?\s*$", re.DOTALL)
_UNARY = {"exists", "missing"}
_NUMERIC = {">", "<", ">=", "<="}


@dataclass(frozen=True)
class Clause:
    field: str
    op: str
    value: Any = None
    text: str = ""

    def has_number(self) -> bool:
        vals = self.value if isinstance(self.value, (list, tuple)) else [self.value]
        return self.op in _NUMERIC or any(isinstance(v, (int, float)) and not isinstance(v, bool)
                                          for v in vals)


_WORDS = {"true": True, "false": False, "null": None}


def parse_clause(text: str, file: Path | str = "", field: str = "") -> Clause:
    m = _CLAUSE.match(text) if isinstance(text, str) else None
    if not m:
        raise DefError(file, field, f"not a filter clause {text!r}; write `FIELD OP VALUE`, "
                                    "e.g. `h.precedence in ['bulk', 'list']`")
    op, raw = m["op"], m["value"]
    if op in _UNARY:
        if raw:
            raise DefError(file, field, f"`{op}` takes no value")
        return Clause(m["field"], op, None, text)
    if raw is None:
        raise DefError(file, field, f"`{op}` needs a value")
    try:
        value = _WORDS[raw] if raw in _WORDS else ast.literal_eval(raw)
    except (ValueError, SyntaxError):
        raise DefError(file, field, f"value {raw!r} is not a quoted string, number, true/false or list") from None
    if op in ("in", "not in") and not isinstance(value, (list, tuple)):
        raise DefError(file, field, f"`{op}` needs a list, e.g. ['a', 'b']")
    if op in ("~", "!~"):
        try:
            re.compile(value)
        except (re.error, TypeError):
            raise DefError(file, field, f"{raw} is not a valid regular expression") from None
    if op in _NUMERIC and (isinstance(value, bool) or not isinstance(value, (int, float))):
        raise DefError(file, field, f"`{op}` needs a number")
    return Clause(m["field"], op, value, text)


def _lookup(rec: Any, path: str) -> Any:
    cur = rec
    for part in path.split("."):
        if isinstance(cur, dict):
            if part in cur:
                cur = cur[part]
            else:
                # header names are matched case-insensitively and `_` for `-`
                norm = part.lower().replace("-", "_")
                hit = next((v for k, v in cur.items()
                            if str(k).lower().replace("-", "_") == norm), None)
                if hit is None:
                    return None
                cur = hit
        else:
            return None
    return cur


def lookup(rec: dict, path: str) -> Any:
    return _lookup(rec, path)


def _s(v: Any) -> str:
    return "" if v is None else str(v).strip().lower()


def eval_clause(c: Clause, rec: dict) -> bool:
    """Python evaluation over a reader record. Strings compare case-insensitively; a
    missing field is the empty string, so `h.auto_submitted not in ['', 'no']` is
    false for a message that never set it."""
    v = _lookup(rec, c.field)
    if c.op == "exists":
        return v not in (None, "", [])
    if c.op == "missing":
        return v in (None, "", [])
    if c.op in _NUMERIC:
        try:
            x = float(v)
        except (TypeError, ValueError):
            return False
        return {">": x > c.value, "<": x < c.value, ">=": x >= c.value, "<=": x <= c.value}[c.op]
    if c.op in ("=", "!="):
        eq = _s(v) == _s(c.value)
        return eq if c.op == "=" else not eq
    if c.op in ("in", "not in"):
        hit = _s(v) in {_s(x) for x in c.value}
        return hit if c.op == "in" else not hit
    if c.op == "contains":
        needle = _s(c.value)
        if isinstance(v, (list, tuple, set)):
            return any(needle in _s(x) for x in v)
        return needle in _s(v)
    if c.op in ("~", "!~"):
        hit = re.search(c.value, "" if v is None else str(v), re.IGNORECASE) is not None
        return hit if c.op == "~" else not hit
    raise AssertionError(c.op)


_EVENT_COLUMNS = {"kind", "actor", "text", "thread_key", "source_id", "ts"}


def sql_literal(v: Any) -> str:
    if isinstance(v, bool):
        return "'true'" if v else "'false'"
    if isinstance(v, (int, float)):
        return repr(v)
    s = str(v)
    if "\x00" in s:
        raise ValueError("NUL in literal")
    return "'" + s.replace("'", "''") + "'"


def sql_field(path: str) -> str:
    """`payload.chat_type` -> `payload->>'chat_type'`; `payload.a.b` -> `payload->'a'->>'b'`;
    a bare event column stays itself. Anything else is not an event field."""
    head, *rest = path.split(".")
    if head in _EVENT_COLUMNS and not rest:
        return head
    if head != "payload" or not rest:
        raise ValueError(f"{path!r} is not an event field (kind, actor, text, thread_key, source_id, ts, payload.*)")
    for part in rest:
        if not re.fullmatch(r"[\w-]+", part):
            raise ValueError(f"bad payload key {part!r}")
    return "payload" + "".join(f"->'{p}'" for p in rest[:-1]) + f"->>'{rest[-1]}'"


def clause_sql(c: Clause) -> str:
    f = sql_field(c.field)
    if c.op == "exists":
        return f"{f} IS NOT NULL"
    if c.op == "missing":
        return f"{f} IS NULL"
    if c.op in ("=", "!="):
        return f"{f} {'=' if c.op == '=' else '<>'} {sql_literal(c.value)}"
    if c.op in ("in", "not in"):
        return f"{f} {'IN' if c.op == 'in' else 'NOT IN'} ({', '.join(sql_literal(x) for x in c.value)})"
    if c.op in ("~", "!~"):
        return f"{f} {'~*' if c.op == '~' else '!~*'} {sql_literal(c.value)}"
    if c.op == "contains":
        like = str(c.value).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f"{f} ILIKE {sql_literal('%' + like + '%')}"
    raise ValueError(f"`{c.op}` is not available over events")


# ---------------------------------------------------------------------------
#  Templates for [map]
# ---------------------------------------------------------------------------

_PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
_OPTIONAL = re.compile(r"\[\[(.*?)\]\]", re.DOTALL)


def _squash(s: str) -> str:
    return " ".join(s.split())


FILTERS: dict[str, Callable[[str, str | None], str]] = {
    "lower": lambda s, a: s.lower(),
    "upper": lambda s, a: s.upper(),
    "trim": lambda s, a: s.strip(),
    "squash": lambda s, a: _squash(s),
    "first_line": lambda s, a: (s.strip().splitlines() or [""])[0],
    "trunc": lambda s, a: s[: int(a)] if a else s,
    "date": lambda s, a: s[:10],
    "fixed": lambda s, a: f"{float(s):.{int(a or 0)}f}" if s else s,
}


def _parse_expr(expr: str) -> tuple[list[str], list[tuple[str, str | None]]]:
    head, *fl = expr.split(":")
    names = [n.strip() for n in head.split("|")]
    filters = []
    for f in fl:
        name, _, arg = f.partition("=")
        filters.append((name.strip(), arg.strip() or None))
    return names, filters


def check_template(tpl: str, file: Path | str, field: str, known: set[str] | None = None) -> None:
    """Static check: balanced, known filters, and (given the reader's field names) known fields."""
    if tpl.count("[[") != tpl.count("]]"):
        raise DefError(file, field, "unbalanced [[ ]]")
    for m in _PLACEHOLDER.finditer(tpl):
        names, filters = _parse_expr(m[1])
        for n in names:
            if not n:
                raise DefError(file, field, f"empty name in {{{m[1]}}}")
            if n.startswith(("'", '"')):
                continue
            if known is not None and n.split(".")[0] not in known:
                raise DefError(file, field, f"unknown field {n.split('.')[0]!r} in {{{m[1]}}}; "
                                            f"this reader gives: {', '.join(sorted(known))}")
        for f, arg in filters:
            if f not in FILTERS:
                raise DefError(file, field, f"unknown filter {f!r}; known: {', '.join(sorted(FILTERS))}")
            if f in ("trunc", "fixed") and not (arg or "").isdigit():
                raise DefError(file, field, f"{f} needs a number, e.g. {{subject:{f}=1}}")


def _value(names: list[str], rec: dict) -> Any:
    for n in names:
        if n[:1] in "'\"" and n[-1:] == n[:1] and len(n) >= 2:
            return n[1:-1]
        v = _lookup(rec, n)
        if v not in (None, "", [], ()):
            return v
    return None


def _text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return ", ".join(_text(x) for x in v)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def render(tpl: str, rec: dict) -> str:
    """Fill a template. Optional `[[...]]` segments vanish when any field in them is empty.

    One pass over the template: a value that itself holds `{x}` or `[[` (a mail snippet,
    a JSON body) is data and is never expanded again."""
    def fill(part: str) -> tuple[str, bool]:
        empty = False

        def sub(m: re.Match) -> str:
            nonlocal empty
            names, filters = _parse_expr(m[1])
            s = _text(_value(names, rec))
            if not s:
                empty = True
            for f, arg in filters:
                s = FILTERS[f](s, arg)
            return s
        return _PLACEHOLDER.sub(sub, part), empty

    out, pos = [], 0
    for m in _OPTIONAL.finditer(tpl):
        out.append(fill(tpl[pos:m.start()])[0])
        text, empty = fill(m[1])
        out.append("" if empty else text)
        pos = m.end()
    out.append(fill(tpl[pos:])[0])
    return "".join(out)


def render_value(tpl: Any, rec: dict) -> Any:
    """A template that is exactly one `{field}` keeps its type (a list stays a list,
    a datetime a datetime); anything else renders to text."""
    if not isinstance(tpl, str):
        return tpl
    m = re.fullmatch(r"\{([^{}:|]+)\}", tpl)
    if m:
        v = _lookup(rec, m[1].strip())
        return v
    return render(tpl, rec)


def template_fields(tpl: str) -> set[str]:
    out = set()
    for m in _PLACEHOLDER.finditer(tpl):
        for n in _parse_expr(m[1])[0]:
            if n and n[0] not in "'\"":
                out.add(n.split(".")[0])
    return out
