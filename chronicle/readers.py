"""Readers: how a declared source gets its rows.

A definition file names one reader (`reader = "sqlite"`) and the reader's own options;
the generic half (filter, map, redact, rollup) lives in `chronicle.declared`. A reader
does three things and nothing else:

    records(since, until)   yield dict records, oldest first, read-only against the source
    enrich(rec)             (optional) the expensive part of a record, run only for a record
                            that passed the filters (a mail body is parsed here, not for
                            the 90% of a mailbox that a filter drops)
    problems()              what is wrong with the configuration right now (an unset
                            environment variable, a missing path), as DefError

Connection values are never in the file: `dsn_env`, `token_env`, `path_env` hold the
NAME of an environment variable and are read when the source runs. Readers ship for
maildir, mbox, sqlite, postgres, mysql, jsonl and http-json.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesHeaderParser, BytesParser
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from pathlib import Path
from typing import Any

from . import defs
from .adapters.base import SqlAdapter, coerce_ts
from .defs import DefError

log = logging.getLogger(__name__)

READERS: dict[str, type["Reader"]] = {}

#: A first mail ingest reaches back this far; a mailbox is years deep and most of it is
#: not life signal. A deliberate backfill passes `since`.
BACKFILL = timedelta(days=365)
SNIPPET_CHARS = 240
#: Where mbsync/Gmail keep what the owner sent; a name not on disk is skipped, so one list
#: covers a Gmail mirror and a plain IMAP one.
SENT_FOLDERS = ("[Gmail]/Sent Mail", "Sent", "Sent Items", "Sent Messages")
#: a network read that has not answered in this long is a dead service, not a slow one
HTTP_TIMEOUT_S = 60

_QUOTE = re.compile(r"^\s*(>|On .+ wrote:|Le .+ a écrit|-----Original Message)", re.I)
_EPOCH = re.compile(r"^(\d{9,11})\.")
_MSGID = re.compile(r"<[^<>\s]+>")


def reader(cls):
    READERS[cls.name] = cls
    return cls


def env_value(name: str | None) -> str | None:
    v = os.environ.get(name or "")
    return v if v else None


def parse_folders(text: str | None, default: tuple[str, ...]) -> tuple[str, ...]:
    """`MAIL_FOLDERS`-style list. Comma or newline separated: a folder name may hold a
    space (`[Gmail]/Sent Mail`). `none` means no folder at all."""
    if text is None or not text.strip():
        return default
    if text.strip().lower() == "none":
        return ()
    return tuple(f.strip() for f in re.split(r"[,\n]", text) if f.strip())


def node_id(account: str, message_id: str) -> str:
    """The id `source_id` carries for a message: what a reply's refs hash to."""
    return hashlib.sha1(f"{account}/{message_id}".encode()).hexdigest()[:20]


# ---------------------------------------------------------------------------
#  Base
# ---------------------------------------------------------------------------


def _maildir_folders(account: Path) -> list[str]:
    """Every folder under an account that holds a Maildir (has `cur`), as the relative path."""
    return sorted(str(p.parent.relative_to(account)) for p in account.rglob("cur") if p.is_dir())


def _report_folders(account: Path, folders, sent_folders) -> None:
    """Say which wanted folders exist. A wanted folder that is absent is skipped silently otherwise,
    which looks the same as an empty one; names only, never message content."""
    have = set(_maildir_folders(account))
    missing = [f for f in (*folders, *sent_folders) if f not in have]
    if missing:
        log.info("maildir %s: wanted folders not found: %s; folders present: %s",
                 account.name, ", ".join(missing), ", ".join(sorted(have)) or "none")

class Reader:
    name = ""
    #: reader-specific keys a definition may use (the generic ones are in declared.py)
    OPTIONS: set[str] = set()
    #: names a template or filter may use; None when the rows decide (a query's columns)
    FIELDS: set[str] | None = None
    #: fields that exist only after `enrich`; a filter may not use them
    LATE: set[str] = set()
    #: True when `records` already applies `since` and `until`; False and the generic half
    #: drops events at or before `since` on their watermark and sorts them
    PREFILTERED = False
    #: true when rows arrive in the order the query gives and no sorting is wanted
    ORDERED = False
    #: the payload key naming the part of a source that has its own place (a mail folder), or None.
    #: The worker reads the newest stored `arrived` per part and hands it to `records` as `known`.
    PART: str | None = None

    def __init__(self, file: Path | str, table: dict):
        self.file, self.table = file, table

    # -- option helpers (each raises DefError naming the field)
    def opt(self, key: str, kinds: type | tuple, default: Any = None, required: bool = False) -> Any:
        return defs.expect(self.file, self.table, key, kinds, required=required, default=default)

    def env_name(self, key: str, required: bool = False) -> str | None:
        v = self.opt(key, str, required=required)
        if v is not None and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", v):
            raise DefError(self.file, key, "the NAME of an environment variable, e.g. MAIL_MAILDIR "
                                           "(a value goes in the environment, never in this file)")
        return v

    def path_or_env(self, required: bool = True) -> tuple[str | None, str | None]:
        path, env = self.opt("path", str), self.env_name("path_env")
        if required and not path and not env:
            raise DefError(self.file, "path", "give `path` or `path_env` (the name of the variable holding it)")
        if path and env:
            raise DefError(self.file, "path_env", "give `path` or `path_env`, not both")
        return path, env

    # -- runtime
    def records(self, since: datetime | None, until: datetime | None) -> Iterator[dict]:
        """A reader with a PART also takes `known=None` (see PART)."""
        raise NotImplementedError

    def enrich(self, rec: dict) -> None:
        return None

    def problems(self) -> list[DefError]:
        """Configuration that cannot work right now. Empty means it can be tried."""
        return []

    def configured(self) -> bool:
        """False when a connection variable is unset: the source is simply not wired here."""
        return not self.unset_env()

    def unset_env(self) -> list[tuple[str, str]]:
        return []

    def describe(self) -> str:
        return self.name


def _unset(reader: Reader, *keys: str) -> list[tuple[str, str]]:
    out = []
    for k in keys:
        name = reader.table.get(k)
        if name and not env_value(name):
            out.append((k, name))
    return out


def utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
#  Mail: maildir and mbox share one record shape
# ---------------------------------------------------------------------------

def _snippet(msg) -> str:
    part = msg.get_body(preferencelist=("plain",))
    if part is None:
        return ""
    try:
        body = part.get_content()
    except Exception:                                    # noqa: BLE001 (bad charset)
        return ""
    lines: list[str] = []
    for ln in body.splitlines():
        if _QUOTE.match(ln):
            break                                        # everything below is the thread
        ln = ln.strip()
        if ln and not ln.startswith(("--", "http")):
            lines.append(ln)
        if len(lines) == 2:
            break
    return " ".join(lines)[:SNIPPET_CHARS]


def mail_record(head, account: str, folder: str, sent: bool, arrived: datetime, now: datetime,
                name_hint: str, exclude: tuple[str, ...]) -> dict | None:
    """Fields every mail reader gives (see docs/sources.md). None drops the message: no
    sender address at all, or an excluded counterpart (the recipients when it is sent mail)."""
    h: dict[str, str] = {}
    for k, v in head.items():
        h.setdefault(str(k).lower().replace("-", "_"), str(v))
    h.setdefault("auto_submitted", "no")       # a header that was never set is not "auto"
    name, addr = parseaddr(str(head.get("From", "")))
    addr = addr.lower()
    to = [(n, a.lower()) for n, a in getaddresses([str(v) for v in head.get_all("To", [])]) if a]
    if not addr or any(s in a for s in exclude for a in ([a for _, a in to] if sent else [addr])):
        return None
    subject = " ".join(str(head.get("Subject", "")).split())[:160]
    try:
        date = parsedate_to_datetime(str(head.get("Date", "")))
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        date = arrived
    if date > now + timedelta(days=1):                   # a clock-skewed sender
        date = arrived
    mid = str(head.get("Message-ID", "")) or name_hint
    own = node_id(account, mid)
    answers = list(dict.fromkeys(_MSGID.findall(
        " ".join(str(v) for k in ("In-Reply-To", "References") for v in head.get_all(k, [])))))
    refs = [n for n in (node_id(account, r) for r in answers) if n != own]
    who = ""
    if sent:
        first = (to[0][0] or to[0][1]) if to else "unknown"
        who = first + (f" and {len(to) - 1} more" if len(to) > 1 else "")
    return {"h": h, "account": account, "folder": folder, "sent": sent, "subject": subject,
            "from_name": name, "from_addr": addr, "to": [a for _, a in to], "who": who,
            "snippet": "", "refs": refs, "id": own, "date": date.astimezone(timezone.utc),
            "arrived": arrived}


_MAIL_FIELDS = {"h", "account", "folder", "sent", "subject", "from_name", "from_addr", "to", "who",
                "snippet", "refs", "id", "date", "arrived"}


class _MailReader(Reader):
    FIELDS = _MAIL_FIELDS
    LATE = {"snippet"}
    PREFILTERED = True
    ORDERED = True
    OPTIONS = {"path", "path_env", "folders", "folders_env", "sent_folders", "sent_folders_env",
               "exclude_senders", "exclude_senders_env"}

    def __init__(self, file, table):
        super().__init__(file, table)
        self.path, self.path_env = self.path_or_env()
        self.folders_lit = defs.str_list(file, table, "folders")
        self.sent_lit = defs.str_list(file, table, "sent_folders")
        self.exclude_lit = defs.str_list(file, table, "exclude_senders")
        self.folders_env = self.env_name("folders_env")
        self.sent_env = self.env_name("sent_folders_env")
        self.exclude_env = self.env_name("exclude_senders_env")

    # the environment, when set, wins over the file: the file is the default a deployment overrides
    def root(self) -> Path:
        return Path(env_value(self.path_env) or self.path or "").expanduser()

    def folders(self) -> tuple[str, ...]:
        default = tuple(self.folders_lit) if self.folders_lit is not None else self.DEFAULT_FOLDERS
        return parse_folders(env_value(self.folders_env), default)

    def sent_folders(self) -> tuple[str, ...]:
        default = tuple(self.sent_lit) if self.sent_lit is not None else self.DEFAULT_SENT
        got = parse_folders(env_value(self.sent_env), default)
        return tuple(f for f in got if f not in (self.folders() or ()))

    PART = "folder"

    def floor(self, folder: str, since, known, first: datetime) -> datetime:
        """Where to resume reading one folder. One watermark per source cannot do it: a folder
        read for the first time later (Sent) holds files older than the INBOX watermark, and
        they would never be read. `known` maps a folder to the newest `arrived` stored for it
        (None: stored before `arrived` was kept, so the source watermark stands in); a folder
        absent from it has nothing stored and starts at `first` (the reader's backfill start)."""
        if known is None:
            return since or first
        if folder not in known:
            return first
        return known[folder] or since or first

    def exclude(self) -> tuple[str, ...]:
        env = env_value(self.exclude_env)
        items = env.replace(",", " ").split() if env else (self.exclude_lit or [])
        return tuple(s.lower() for s in items)

    def unset_env(self):
        return _unset(self, "path_env") if not self.path else []

    def problems(self):
        out = []
        if not self.unset_env() and not self.root().exists():
            out.append(DefError(self.file, "path_env" if self.path_env else "path",
                                f"{self.root()} does not exist"))
        return out

    DEFAULT_FOLDERS: tuple[str, ...] = ("INBOX",)
    DEFAULT_SENT: tuple[str, ...] = SENT_FOLDERS


@reader
class MaildirReader(_MailReader):
    """`<path>/<account>/<folder>/{cur,new}/<file>`, as mbsync keeps it. Resumes on the file's
    download epoch (fact 54), reads headers first and the body only after the filters."""

    name = "maildir"

    def records(self, since, until, known=None):
        root = self.root()
        if not root.exists():
            raise FileNotFoundError(f"{root} not mounted")
        now = datetime.now(timezone.utc)
        folders, sent_folders, exclude = self.folders(), self.sent_folders(), self.exclude()
        cands = []
        for account in sorted(p for p in root.iterdir() if p.is_dir()):
            _report_folders(account, folders, sent_folders)
            for folder in (*folders, *sent_folders):
                floor = self.floor(folder, since, known, now - BACKFILL)
                for sub in ("cur", "new"):
                    d = account / folder / sub
                    if not d.is_dir():
                        continue
                    for f in d.iterdir():
                        m = _EPOCH.match(f.name)
                        if m:
                            arrived = datetime.fromtimestamp(int(m.group(1)), timezone.utc)
                            if arrived > floor and (until is None or arrived <= until):
                                cands.append((arrived, f, account.name, folder))
        cands.sort(key=lambda c: (c[0], c[1].name))
        for arrived, path, account, folder in cands:
            try:
                with path.open("rb") as fh:
                    head = BytesHeaderParser(policy=policy.default).parse(fh)
                rec = mail_record(head, account, folder, folder in sent_folders, arrived, now,
                                  path.name.split(":")[0], exclude)
            except Exception as exc:                      # noqa: BLE001
                log.warning("mail: skipped %s: %s", path.name, type(exc).__name__)
                continue
            if rec is not None:
                rec["_path"] = path
                yield rec

    def enrich(self, rec):
        with rec["_path"].open("rb") as fh:
            rec["snippet"] = _snippet(BytesParser(policy=policy.default).parse(fh))


EPOCH0 = datetime.fromtimestamp(0, timezone.utc)      # an mbox is read whole the first time


@reader
class MboxReader(_MailReader):
    """One mbox file, or a directory of them (a file's stem is the folder). `arrived` is the
    Date header: an mbox keeps no download time."""

    name = "mbox"
    DEFAULT_FOLDERS = ()          # () = every file
    DEFAULT_SENT = SENT_FOLDERS

    def folders(self):
        return parse_folders(env_value(self.folders_env), tuple(self.folders_lit or ()))

    def _files(self) -> list[Path]:
        root = self.root()
        if not root.exists():
            raise FileNotFoundError(f"{root} not mounted")
        files = [root] if root.is_file() else sorted(p for p in root.iterdir() if p.is_file())
        want = self.folders()
        return [f for f in files if not want or f.stem in want or f.name in want]

    def records(self, since, until, known=None):
        import mailbox
        from io import BytesIO
        now = datetime.now(timezone.utc)
        sent_folders, exclude = self.sent_folders(), self.exclude()
        out = []
        for f in self._files():
            box = mailbox.mbox(str(f), create=False)
            for key in box.keys():
                try:
                    raw = box.get_bytes(key)
                    head = BytesHeaderParser(policy=policy.default).parse(BytesIO(raw))
                    folder = f.stem
                    sent = folder in sent_folders
                    arrived = utc(parsedate_to_datetime(str(head["Date"])))   # no Date: skipped below
                    if arrived <= self.floor(folder, since, known, EPOCH0) or (until and arrived > until):
                        continue
                    rec = mail_record(head, "mbox", folder, sent, arrived, now, f"{f.name}:{key}", exclude)
                except Exception as exc:                  # noqa: BLE001
                    log.warning("mbox: skipped message %s in %s: %s", key, f.name, type(exc).__name__)
                    continue
                if rec is not None:
                    rec["_raw"] = raw
                    out.append(rec)
        out.sort(key=lambda r: (r["arrived"], r["id"]))
        yield from out

    def enrich(self, rec):
        rec["snippet"] = _snippet(BytesParser(policy=policy.default).parsebytes(rec["_raw"]))


# ---------------------------------------------------------------------------
#  SQL: sqlite, postgres, mysql
# ---------------------------------------------------------------------------

_STORAGES = ("timestamp", "iso", "space", "epoch", "epoch_ms")
_PARAM = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")


_TOKEN = re.compile(r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|--[^\n]*|/\*.*?\*/|[^'"\-/]+|.""", re.S)


def prepare_query(sql: str, dialect: str, file: Path | str, field: str = "query") -> str:
    """`:since` / `:until` -> `%(since)s` outside strings and comments; `%` doubled for the
    drivers that read `%` (psycopg parses placeholders even inside comments, fact 40);
    anything else that looks like a parameter is an error."""
    sql = sql.strip().rstrip(";").strip()
    head = re.sub(r"^(\s|--[^\n]*\n|/\*.*?\*/)*", "", sql, flags=re.S).lower()
    if not head.startswith(("select", "with")):
        raise DefError(file, field, "a read-only query: it must start with SELECT or WITH")
    pct = (lambda t: t.replace("%", "%%")) if dialect != "sqlite" else (lambda t: t)
    out = []
    for m in _TOKEN.finditer(sql):
        tok = m[0]
        if tok[0] in "'\"" or tok.startswith(("--", "/*")):
            out.append(pct(tok))
            continue
        if ";" in tok:
            raise DefError(file, field, "one statement only")

        def sub(pm: re.Match) -> str:
            if pm[1] not in ("since", "until"):
                raise DefError(file, field, f"unknown parameter :{pm[1]}; a query may use :since and :until")
            return f"%({pm[1]})s"
        out.append(_PARAM.sub(sub, pct(tok)))
    return "".join(out)


def _bounds(storage: str, dialect: str) -> tuple[Any, Any]:
    if storage == "iso":
        return "0000-01-01T00:00:00+00:00", "9999-12-31T23:59:59+00:00"
    if storage == "space":
        return "0000-01-01 00:00:00+00:00", "9999-12-31 23:59:59+00:00"
    if storage in ("epoch", "epoch_ms"):
        return -(2 ** 53), 2 ** 53
    lo, hi = datetime(1900, 1, 1), datetime(9999, 12, 31, 23, 59, 59)
    if dialect == "mariadb":
        return lo, hi
    return lo.replace(tzinfo=timezone.utc), hi.replace(tzinfo=timezone.utc)


def bind_time(dt: datetime | None, storage: str, dialect: str, side: int) -> Any:
    """The bound in the column's OWN format (fact 11). Never NULL (fact 16): an open end is a
    sentinel past any real value."""
    if dt is None:
        return _bounds(storage, dialect)[side]
    dt = utc(dt)
    if storage == "iso":
        return dt.isoformat()
    if storage == "space":
        return dt.isoformat(sep=" ")
    if storage == "epoch":
        return int(dt.timestamp())
    if storage == "epoch_ms":
        return int(dt.timestamp() * 1000)
    return dt.replace(tzinfo=None) if dialect == "mariadb" else dt


class _Stream(SqlAdapter):
    """Streams one declared query. Its own class so each declared source gets the real
    cursor handling of its dialect (named Postgres cursor, MariaDB SSCursor, read-only
    SQLite URI) and a read-only session."""

    read_only = True

    def fetch(self, since=None, until=None):                 # pragma: no cover (never used)
        raise NotImplementedError


class _SqlReader(Reader):
    OPTIONS = {"query", "ts_storage"}
    dialect = "postgres"
    DEFAULT_STORAGE = "timestamp"

    def __init__(self, file, table):
        super().__init__(file, table)
        self.query_text = self.opt("query", str, required=True)
        self.storage = self.opt("ts_storage", str, default=self.DEFAULT_STORAGE)
        if self.storage not in _STORAGES:
            raise DefError(file, "ts_storage", f"how the time column is stored: {', '.join(_STORAGES)}")
        self.sql = prepare_query(self.query_text, self.dialect, file)

    def target(self) -> str:
        raise NotImplementedError

    def records(self, since, until):
        stream = _Stream(self.target())
        stream.dialect = self.dialect
        stream.source = str(self.table.get("name", "declared"))
        params = {"since": bind_time(since, self.storage, self.dialect, 0),
                  "until": bind_time(until, self.storage, self.dialect, 1)}
        for row in stream._stream(self.sql, params):
            yield dict(zip(stream.columns or (), row))


@reader
class SqliteReader(_SqlReader):
    name = "sqlite"
    dialect = "sqlite"
    DEFAULT_STORAGE = "iso"
    OPTIONS = _SqlReader.OPTIONS | {"path", "path_env"}
    ORDERED = True

    def __init__(self, file, table):
        super().__init__(file, table)
        self.path, self.path_env = self.path_or_env()
        if self.storage == "timestamp":
            raise DefError(file, "ts_storage", "sqlite has no time type: say how the column is stored "
                                               "(iso, space, epoch or epoch_ms)")

    def target(self):
        return str(Path(env_value(self.path_env) or self.path or "").expanduser())

    def unset_env(self):
        return _unset(self, "path_env") if not self.path else []

    def problems(self):
        if self.unset_env() or Path(self.target()).is_file():
            return []
        return [DefError(self.file, "path_env" if self.path_env else "path",
                         f"{self.target()} is not a file")]


class _DsnReader(_SqlReader):
    OPTIONS = _SqlReader.OPTIONS | {"dsn_env"}
    ORDERED = True

    def __init__(self, file, table):
        super().__init__(file, table)
        self.dsn_env = self.env_name("dsn_env", required=True)

    def target(self):
        return env_value(self.dsn_env) or ""

    def unset_env(self):
        return _unset(self, "dsn_env")


@reader
class PostgresReader(_DsnReader):
    name = "postgres"
    dialect = "postgres"


@reader
class MysqlReader(_DsnReader):
    name = "mysql"
    dialect = "mariadb"          # pymysql, which also speaks to MySQL


# ---------------------------------------------------------------------------
#  Files and HTTP: jsonl, http-json
# ---------------------------------------------------------------------------

@reader
class JsonlReader(Reader):
    """One JSON object per line, from a file or from every file matching `glob` in a
    directory. A line that is not an object is skipped."""

    name = "jsonl"
    OPTIONS = {"path", "path_env", "glob"}

    def __init__(self, file, table):
        super().__init__(file, table)
        self.path, self.path_env = self.path_or_env()
        self.glob = self.opt("glob", str, default="*.jsonl")

    def root(self) -> Path:
        return Path(env_value(self.path_env) or self.path or "").expanduser()

    def unset_env(self):
        return _unset(self, "path_env") if not self.path else []

    def problems(self):
        if self.unset_env() or self.root().exists():
            return []
        return [DefError(self.file, "path_env" if self.path_env else "path", f"{self.root()} does not exist")]

    def records(self, since, until):
        root = self.root()
        if not root.exists():
            raise FileNotFoundError(f"{root} not mounted")
        files = [root] if root.is_file() else sorted(root.rglob(self.glob))
        for f in files:
            with f.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(obj, dict):
                        yield obj


def _dig(obj: Any, path: str) -> Any:
    for part in [p for p in path.split(".") if p]:
        if isinstance(obj, dict):
            obj = obj.get(part)
        elif isinstance(obj, list) and part.isdigit() and int(part) < len(obj):
            obj = obj[int(part)]
        else:
            return None
    return obj


def http_get_json(url: str, headers: dict[str, str]) -> Any:
    import urllib.request
    req = urllib.request.Request(url, headers={"Accept": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:        # noqa: S310
        return json.loads(resp.read().decode("utf-8", errors="replace"))


@reader
class HttpJsonReader(Reader):
    """A JSON API: GET `url` with the `[params]` templates filled (`{since}`, `{until}`,
    `{since_epoch}`, `{until_epoch}`, `{page}`), the list at `items` (a dotted path; empty
    means the response is the list), and the next page by `next` (a dotted path to the next
    URL) or `page` (the name of a query parameter counted up from 1 until a page is empty)."""

    name = "http-json"
    OPTIONS = {"url", "url_env", "token_env", "token_header", "token_prefix", "items", "next", "page", "params"}

    def __init__(self, file, table):
        super().__init__(file, table)
        self.url = self.opt("url", str)
        self.url_env = self.env_name("url_env")
        if bool(self.url) == bool(self.url_env):
            raise DefError(file, "url", "give exactly one of `url` or `url_env`")
        self.token_env = self.env_name("token_env")
        self.token_header = self.opt("token_header", str, default="Authorization")
        self.token_prefix = self.opt("token_prefix", str, default="Bearer ")
        self.items = self.opt("items", str, default="")
        self.next = self.opt("next", str)
        self.page = self.opt("page", str)
        if self.next and self.page:
            raise DefError(file, "page", "give `next` or `page`, not both")
        self.params = self.opt("params", dict, default={})
        for k, v in self.params.items():
            if not isinstance(v, str):
                raise DefError(file, f"params.{k}", "a string template; a fixed number is a cap written into a file")
            defs.check_template(v, file, f"params.{k}", {"since", "until", "since_epoch", "until_epoch", "page"})
        if self.url and not re.match(r"https?://", self.url):
            raise DefError(file, "url", "an http:// or https:// URL")

    def unset_env(self):
        return _unset(self, "token_env", "url_env")

    def _base(self) -> str:
        return env_value(self.url_env) or self.url or ""

    def _query(self, since, until, page: int) -> str:
        from urllib.parse import urlencode
        vars_ = {"since": utc(since).isoformat() if since else "", "until": utc(until).isoformat() if until else "",
                 "since_epoch": int(utc(since).timestamp()) if since else "",
                 "until_epoch": int(utc(until).timestamp()) if until else "", "page": page}
        q = {k: defs.render(v, vars_) for k, v in self.params.items()}
        if self.page:
            q[self.page] = str(page)
        q = {k: v for k, v in q.items() if v != ""}
        base = self._base()
        return base + (("&" if "?" in base else "?") + urlencode(q) if q else "")

    def records(self, since, until):
        headers = {}
        tok = env_value(self.token_env)
        if self.token_env and tok:
            headers[self.token_header] = f"{self.token_prefix}{tok}"
        url, page, seen = self._query(since, until, 1), 1, set()
        while url and url not in seen:
            seen.add(url)
            body = http_get_json(url, headers)
            items = _dig(body, self.items) if self.items else body
            if not isinstance(items, list):
                raise ValueError(f"`items` ({self.items or 'the response'}) is not a list")
            for it in items:
                if isinstance(it, dict):
                    yield it
            if self.next:
                nxt = _dig(body, self.next)
                url = nxt if isinstance(nxt, str) and nxt else ""
            elif self.page and items:
                page += 1
                url = self._query(since, until, page)
            else:
                url = ""
