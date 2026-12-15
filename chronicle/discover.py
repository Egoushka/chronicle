"""`python -m chronicle.doctor --discover`: write a starter definition for what is on disk.

Walks a directory tree (read-only) and, for each thing it recognises, writes one TOML file
into the sources directory that the user then edits:

    a Maildir tree        <root>/<account>/<folder>/{cur,new}      -> a `maildir` definition
    a SQLite database     a file starting `SQLite format 3\\0`      -> one `sqlite` definition per
                          table that has a time column and an id

It never overwrites a file, never defines a path twice (a second run changes nothing), and
writes only what `declared.parse` accepts: `doctor` is run over the result by the caller.
A starter is a guess at the shape, not a promise about the meaning: the file says so, and the
`why` line is the one the owner is expected to rewrite.
"""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import defs

_SQLITE_MAGIC = b"SQLite format 3\x00"
_SQLITE_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".db3"}
#: column names that hold a record's time, best first
_TIME_NAMES = ("created_at", "created", "timestamp", "ts", "time", "date", "datetime", "at",
               "updated_at", "updated")
_TEXT_NAMES = ("body", "text", "content", "message", "note", "title", "subject", "name",
               "description", "summary")
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv"}


@dataclass
class Starter:
    name: str
    text: str


def _slug(*parts: str) -> str:
    s = "-".join(re.sub(r"[^a-z0-9]+", "-", p.lower()).strip("-") for p in parts if p)
    return re.sub(r"-+", "-", s) or "source"


def _walk(root: Path):
    for dirpath, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
        yield Path(dirpath), dirs, sorted(files)


# ---------------------------------------------------------------------------
#  maildir
# ---------------------------------------------------------------------------

def find_maildirs(root: Path) -> list[Path]:
    """Roots of `<root>/<account>/<folder>/{cur,new}`. A folder under a `[Gmail]`-style
    namespace sits one level deeper, so a parent whose name starts with `[` is stepped over."""
    found: dict[Path, None] = {}
    for here, dirs, _ in _walk(root):
        if here.name in ("cur", "new") and here.parent != here:
            folder = here.parent
            up = folder.parent
            if up.name.startswith("["):
                up = up.parent
            if up == folder.parent and up == root:
                continue                       # `<root>/<folder>/cur`: no account level
            found[up.parent] = None
        # a maildir's messages are not walked: they can be tens of thousands
        if here.name in ("cur", "new"):
            dirs[:] = []
    return sorted(found)


def maildir_starter(path: Path) -> Starter:
    name = _slug("maildir", path.name)
    return Starter(name, f"""\
# Starter written by `python -m chronicle.doctor --discover` for the Maildir at {path}.
# The filters and the event shape are the maildir defaults (chronicle/defaults/readers/maildir.toml).
# Edit `why`, `tier` and `folders`; see docs/sources.md.
name = "{name}"
reader = "maildir"
density = "discrete"
tier = 3
show_sample = false          # other people's mail: a preflight check must not echo it
why = "Mail from the Maildir at {path.name}: sender, subject and a two-line snippet."
path = {_q(str(path))}
# folders = ["INBOX"]
# sent_folders = ["Sent"]
# exclude_senders = ["noreply@"]
""")


# ---------------------------------------------------------------------------
#  sqlite
# ---------------------------------------------------------------------------

def is_sqlite(path: Path) -> bool:
    if path.suffix.lower() not in _SQLITE_SUFFIXES:
        return False
    try:
        with path.open("rb") as fh:
            return fh.read(16) == _SQLITE_MAGIC
    except OSError:
        return False


def _ident_ok(name: str) -> bool:
    return bool(name) and '"' not in name and "'" not in name and "\\" not in name and "\n" not in name


def _storage_of(sample) -> str | None:
    if isinstance(sample, bool):
        return None
    if isinstance(sample, (int, float)):
        return "epoch_ms" if abs(sample) > 1e11 else "epoch"
    if isinstance(sample, str) and re.match(r"\d{4}-\d{2}-\d{2}", sample):
        return "space" if re.match(r"\d{4}-\d{2}-\d{2} ", sample) else "iso"
    return None


def sqlite_starters(path: Path) -> list[Starter]:
    out: list[Starter] = []
    try:
        con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error:
        return out
    try:
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for t in tables:
            if not _ident_ok(t):
                continue
            cols = con.execute(f'PRAGMA table_info("{t}")').fetchall()    # cid, name, type, notnull, dflt, pk
            names = [c[1] for c in cols if _ident_ok(c[1])]
            low = {n.lower(): n for n in names}
            ts = next((low[n] for n in _TIME_NAMES if n in low), None)
            if ts is None:
                continue
            pk = next((c[1] for c in cols if c[5] == 1 and _ident_ok(c[1])), None) or low.get("id")
            if pk is None:
                continue
            row = con.execute(f'SELECT "{ts}" FROM "{t}" WHERE "{ts}" IS NOT NULL LIMIT 1').fetchone()
            storage = _storage_of(row[0]) if row else None
            if storage is None:
                continue
            text = next((low[n] for n in _TEXT_NAMES if n in low and low[n] not in (ts, pk)), None)
            if text is None:
                text = next((c[1] for c in cols if _ident_ok(c[1]) and c[1] not in (ts, pk)
                             and any(k in (c[2] or "").upper() for k in ("TEXT", "CHAR", "CLOB"))), None)
            name = _slug("sqlite", path.stem, t)
            sel = f'"{pk}" AS id, "{ts}" AS ts' + (f', "{text}" AS text' if text else "")
            tmpl = "{text}" if text else f"{t} {{id}}"
            out.append(Starter(name, f"""\
# Starter written by `python -m chronicle.doctor --discover` for table "{t}" of {path.name}.
# `ts_storage` was read off the first row ({storage}); the query must stay read-only and may
# use :since and :until, which the reader fills in that format. See docs/sources.md.
name = "{name}"
reader = "sqlite"
density = "discrete"
tier = 4
why = "Rows of {t} in {path.name}, by {ts}."
path = {_q(str(path))}
ts_storage = "{storage}"
query = '''
SELECT {sel}
FROM "{t}"
WHERE "{ts}" > :since AND "{ts}" <= :until
ORDER BY "{ts}", "{pk}"
'''

[map]
ts = "{{ts}}"
source_id = "{{id}}"
text = "{tmpl}"
kind = "{_slug(t)}"
thread_key = "{name}"
"""))
    except sqlite3.Error:
        pass
    finally:
        con.close()
    return out


def _q(s: str) -> str:
    """A TOML literal string, or an escaped basic one when the text holds a quote."""
    return f"'{s}'" if "'" not in s and "\n" not in s else '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


# ---------------------------------------------------------------------------
#  the walk
# ---------------------------------------------------------------------------

def _defined_paths() -> set[str]:
    """Every path an existing definition (shipped or the user's) already reads, resolved."""
    from . import declared
    out: set[str] = set()
    for d in declared.ensure_loaded().sources.values():
        for key in ("path",):
            v = d.table.get(key)
            if v:
                out.add(str(Path(v).expanduser().resolve()))
        env = d.table.get("path_env")
        if env and os.environ.get(env):
            out.add(str(Path(os.environ[env]).expanduser().resolve()))
    return out


def discover(root: Path, into: Path | None = None) -> tuple[list[Path], list[str]]:
    """Returns (files written, notes). Never overwrites; skips what is already defined."""
    from . import declared
    into = into or defs.sources_dir()
    notes: list[str] = []
    if not root.is_dir():
        return [], [f"{root} is not a directory"]
    declared.load()
    known = _defined_paths()
    names = set(declared.ensure_loaded().sources)
    found: list[tuple[Starter, str]] = []
    for md in find_maildirs(root):
        found.append((maildir_starter(md), str(md.resolve())))
    for here, _, files in _walk(root):
        for f in files:
            p = here / f
            if is_sqlite(p):
                for st in sqlite_starters(p):
                    found.append((st, str(p.resolve())))
    written: list[Path] = []
    for starter, path in found:
        target = into / f"{starter.name}.toml"
        key = f"{path}"
        if starter.name.startswith("maildir-") and key in known:
            notes.append(f"{path}: already defined")
            continue
        if target.exists() or starter.name in names:
            notes.append(f"{target.name}: exists, left alone")
            continue
        into.mkdir(parents=True, exist_ok=True)
        with target.open("x", encoding="utf-8") as fh:      # "x": a race cannot overwrite either
            fh.write(starter.text)
        written.append(target)
        names.add(starter.name)
    return written, notes
