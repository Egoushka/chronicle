# Wire your own source or signal: a file, not a release

A source (where events come from) and a signal (what `/signals` tells you) are TOML files in a
directory. Adding one is writing a file and running `python -m chronicle.doctor`; nothing is
installed, rebuilt or released. The mailbox, database or API you point it at is read-only.

| What | Where (env var, default) | Shipped examples |
|---|---|---|
| source definitions | `CHRONICLE_SOURCES_DIR` (`/etc/chronicle/sources.d`) | `examples/sources.d/` |
| signal definitions | `CHRONICLE_SIGNALS_DIR` (`/etc/chronicle/signals.d`) | `examples/signals.d/` |
| Python plugins | `CHRONICLE_PLUGINS_DIR` (`/etc/chronicle/plugins`) | below |

Chronicle ships its own definitions inside the package (`chronicle/defaults/`): `mail` and seven
signals. A file of yours with the same `name` replaces the shipped one; a file with that `name`
and `enabled = false` switches it off. Built-in adapters written in Python (telegram, wakapi,
firefly, ...) keep working by name and need no file.

## Start in three steps

```bash
python -m chronicle.doctor --discover --root /srv     # writes a starter for each Maildir / SQLite file found
$EDITOR /etc/chronicle/sources.d/sqlite-notes-notes.toml   # fix `why`, the text column, the tier
python -m chronicle.doctor --tier 4                   # validates every definition; non-zero on a problem
```

`--discover` only writes files that do not exist yet and skips a path some definition already
reads, so running it twice changes nothing. It guesses the shape (it reads the time column off the
first row); the `why` line is the one to rewrite.

## A source file

```toml
name = "notes"                   # unique; the file name does not matter
reader = "sqlite"                # maildir | mbox | sqlite | postgres | mysql | jsonl | http-json
density = "narrative"            # narrative | discrete | telemetry | ambient
tier = 3                         # 1 core .. 4 ambient: which `ingest --tier` reads it
bank = "personal"                # memory bank the worker files it under (optional)
why = "what this source is for"  # shown by doctor; required
caution = "..."                  # optional, shown with the source
show_sample = true               # false: doctor must not print a sample (other people's text)
enabled = true                   # false switches a shipped source of that name off
# reader options, below   [filter]   [map]   [redact]   rollup = { ... }
```

Connection values are never in the file. A field ending `_env` holds the NAME of an environment
variable (`dsn_env = "NOTES_DB_URL"`, `token_env`, `path_env`); `path` and `url` hold a place that is
not secret. Doctor says which variable is unset and which file names it.

### Readers and their options

| reader | reads | options |
|---|---|---|
| `maildir` | `<root>/<account>/<folder>/{cur,new}`; sent folders too | `path`/`path_env`, `folders`, `sent_folders`, `exclude_senders` (each with an `_env` twin) |
| `mbox` | a `.mbox` file or a directory of them | same as `maildir` |
| `sqlite` | a SQLite file, opened read-only | `path`/`path_env`, `query`, `ts_storage` |
| `postgres` | PostgreSQL, session set read-only | `dsn_env`, `query`, `ts_storage` |
| `mysql` | MySQL or MariaDB, session set read-only | `dsn_env`, `query`, `ts_storage` |
| `jsonl` | a file or directory of JSON lines | `path`/`path_env`, `glob` (default `*.jsonl`) |
| `http-json` | a JSON HTTP API | `url`/`url_env`, `token_env`, `token_header`, `token_prefix`, `items`, `next` or `page`, `[params]` |

`query` is one `SELECT`; it may use `:since` and `:until`, which Chronicle fills in (an open end is
a far sentinel, never NULL). `ts_storage` is how the time column is stored: `timestamp`, `iso`,
`space`, `epoch`, `epoch_ms`. A TEXT time compares as text, so the bound must have the column's own
format (hard-won fact 11); that is why you say it per definition. Anything but one read
(`DELETE`, a second statement, an unknown `:name`) is refused.

### `[map]`: how a row becomes an event

Required: `ts` and `source_id`. Optional: `watermark` (what resumes ingest; default `ts`), `text`,
`actor`, `kind`, `thread_key` (set one: without it every event lands in `default`, fact 12),
`reply_to`, and a `[map.payload]` table (without one, the payload is every field of the row).

A value is a template over the row's fields: `{field}`, `{a|b}` first non-empty, `{x:trunc=160}`
a filter, `[[ - {snippet}]]` dropped when a field inside is empty, `{a|'fallback'}` a literal fallback. Rendering is
single pass: text that came from the data is never expanded again. `[[map.case]]` blocks with
`when = "FIELD OP VALUE"` override keys for the rows they match (mail uses one for sent mail).

### `[filter]` and `[redact]`

```toml
[filter]
include = ["kind = 'message'"]            # every clause must hold
exclude = ["h.list_unsubscribe exists"]   # any clause drops the row
[redact]
patterns = ['\b\d{16}\b']                 # regexes scrubbed from text and payload
replacement = "[redacted]"
drop = ["token"]                          # payload keys removed, by name
```

A clause is `FIELD OP VALUE`, with OP one of `= != > >= < <= in not in contains ~ !~ exists missing`.
A reader's default filter (mail's bulk-mail filter) merges key by key with yours; `exclude = []`
turns it off. Filters cannot use a field computed later (`snippet`).

### Rollup (telemetry)

```toml
rollup = { gap = "derived", by = "{project}", at = "time", collect = ["file"] }
```

`collect` names row fields whose distinct values over the run are kept (as a sorted list on the span).
Rows become one event per run of activity per `by` group. The gap that ends a run is derived from
the data's own spacing; a number such as `gap = "30m"` is refused. A rollup `[map]` can use
`{start} {end} {count} {group} {minutes}`; set `watermark = "{end}"` (fact 5). A run that ended
too recently to be sure is held back until a later ingest.

### Plugins

A `*.py` file in `CHRONICLE_PLUGINS_DIR` (not starting with `_`) registers an adapter the usual way:

```python
from chronicle.adapters.base import Adapter, Density, SourceEvent, register

@register
class Weather(Adapter):
    source = "weather"
    density = Density.DISCRETE
    tier = 4
    why = "Daily weather for the places I was."
    def fetch(self, since=None, until=None): ...
```

`doctor` lists it with the definitions; a plugin that fails to import is reported by file and the
rest still load.

## A signal file

```toml
name = "chat-awaiting"
rule = "awaiting"          # gap | outlier | awaiting | latest
source = "telegram"
kind = ["message"]
where = ["payload.chat_type = 'user'"]     # optional clauses over the event
title = "{subject} is waiting for your reply"
detail = "{who} wrote {ago} ago; you usually answer {whose} within {usual}"
```

| rule | fires when | rule fields |
|---|---|---|
| `gap` | silence is longer than any earlier silence | `group`, `label`, `evidence` |
| `outlier` | the newest period is far from your median of earlier ones | `period`, `field`, `aggregate`, `direction`, `day_from`, `extract` |
| `awaiting` | a person wrote and the wait outlasts your own reply latencies | `mine`, `thread`, `refs`, `who` |
| `latest` | the newest day's events of a kind exist | `subject_from` |

A signal file holds no number: how long is too long is derived from your own history at run time,
and a numeric threshold is a doctor error. `title` and `detail` may mention counts, durations and
names, never message text. The output of `/signals` and the kiwi kind `memory:<name>` do not change.
`examples/signals.d/` has one file per rule and one that switches a shipped signal off.

## What doctor checks

`python -m chronicle.doctor` loads every file and exits non-zero when any is wrong, naming the file
and the field: an unknown field, a literal secret (a connection string or token in any string), a
numeric threshold in a signal, an unset `*_env` variable, an unreadable `path`, a filter on a late
field, a query that is not one `SELECT`. Fixing the one it names is the loop.
