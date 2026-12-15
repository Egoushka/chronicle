# Declarative sources and signals (Chronicle)

Intent: adding a data source or a signal to Chronicle is a file, not a release. Anyone who runs Chronicle can wire their own
mailbox, database or API, and define what counts as worth telling them, without editing Python, rebuilding the image or
waiting for a version bump. Today each source is a hand-written adapter (`chronicle/adapters/*.py`), its policy is a literal
list in `chronicle/sources.py`, its settings are per-adapter env vars, and each signal is a hard-coded function in
`chronicle/signals.py`. Mail made this visible: one inbox needed a new adapter branch, a signal function, a release and a pin bump.

Class covered: every source and every signal, present and future, not mail alone.

## 1. Source definitions: `sources.d/*.toml`

Directory from `CHRONICLE_SOURCES_DIR` (default `/etc/chronicle/sources.d`). One file = one source. Loaded by worker, doctor
and API at start. Fields:

- `name`, `reader` (one of the generic readers below), `density`, `tier`, `bank`, `why`, optional `caution`
  (the content of today's `SourcePolicy`).
- connection: values come from environment variable NAMES (`dsn_env = "X"`, `token_env`, `path = "/mail"`), never literal secrets.
- `[map]`: how a record becomes a `SourceEvent`: `ts`, `source_id`, `text` (template over the reader's fields), `thread_key`,
  `actor`, `kind`, `reply_to`, `watermark`. Rollups are declared (`rollup = { gap = "derived" }`), not coded.
- `[filter]`: include/exclude rules over reader fields (headers, columns, JSON paths).
- `[redact]`: extra patterns on top of `chronicle.redact`.

Generic readers (all read-only): `maildir`, `sqlite`, `postgres`, `mysql`, `jsonl` (files with a glob), `http-json`
(paged GET with a cursor), `mbox`. Each reader owns its hard-won facts (WAL read-only open, text timestamp bounds, nullable
Postgres casts, watermark from the span end); a definition cannot bypass them.

Plugins: `CHRONICLE_PLUGINS_DIR` holds drop-in `*.py` that use `@register` for a source that no generic reader can express.
The existing built-in adapters keep working unchanged and are also loadable by name, so the migration is gradual.

The built-in mail adapter becomes the `maildir` reader plus a shipped default definition `mail.toml`. The mail-specific
knobs (folders, sent folders, bulk filter, `exclude_senders`) are definition fields, not env vars.

## 2. Signal definitions: `signals.d/*.toml`

One file = one signal. A rule names a kind from a small set of generic rules and binds it to a source or kind:

- `gap`: a series that normally recurs went quiet (contact gap, coding gap, agent gap).
- `outlier`: a value against its own history (spend, sleep).
- `awaiting`: an inbound item in a thread with no outbound since, past his own usual wait (awaiting-reply, for any source that
  has inbound and outbound events: mail, telegram, issues).
- Each takes `source`, `kind` filter, a title and detail template (names and counts only, never message text), and an
  `enabled` flag. No thresholds, caps or windows in a file: every cut-off is derived at run time from the history, as
  `awaiting-reply` already does. A definition that carries a numeric threshold is rejected.

Shipped defaults are definitions in the package (`chronicle/defaults/signals.d/`): contact-gap, spend, sleep, coding-gap,
agent-gap, awaiting-reply. A user file with the same `name` overrides or disables one. `/signals` output and the kiwi kind
(`memory:<name>`) stay as they are.

## 3. Setup that can be done in minutes

- `python -m chronicle.doctor --discover`: lists what it can see (a Maildir under the mounts, a sqlite file, env var names
  that match known services) and writes starter definition files to `CHRONICLE_SOURCES_DIR`, nothing overwritten.
- `python -m chronicle.doctor` validates every definition: unknown field, missing env var NAME's value, unreadable path, a
  literal secret, a numeric threshold. Exit non-zero, message names the file and the field.
- `docs/sources.md`: add a source in five minutes, one worked example per reader; `examples/sources.d/` and
  `examples/signals.d/`.

## Acceptance checks (all machine-run, in `tests/`, must be able to fail)

A. A `maildir` definition file pointing at a fixture Maildir ingests events with no Python change. The existing mail adapter
   tests pass against the definition-built adapter, and sent folders are read the same way.
B. A `sqlite` source defined only in TOML over a fixture database ingests with the mapped `ts`, `source_id`, `thread_key`;
   running ingest twice creates no duplicate events.
C. A new `awaiting` signal defined only in TOML for a second source (a telegram-shaped fixture) raises signals on `/signals`.
D. An invalid definition (unknown field; a literal secret; a numeric threshold) makes doctor exit non-zero and names the file
   and the field; a definition that disables a shipped signal removes it from `/signals`.
E. Golden test: with only the shipped defaults, `/signals` and every existing adapter's events equal the pre-change output on
   the existing fixtures. The whole existing suite stays green.
F. A drop-in plugin file in `CHRONICLE_PLUGINS_DIR` registers a source that doctor lists and ingests.
G. `doctor --discover` against a fixture tree writes starter files that then pass validation.

## Out of scope here (separate slices, same direction)

Postbox's mailbox backend choice and kiwi's interrupt policy; the homelab stack change that mounts `sources.d/` (that follows
the release).
