# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions
follow [ROADMAP.md](ROADMAP.md): the minor number is the roadmap goals done,
the patch number is fixes in between. A release that needs anything beyond
pulling the code and restarting — a migration, a new setting, a backfill —
says so under **Upgrade**.

## [Unreleased]

### Fixed
- Signal gap queries no longer sort every matching event by thread on each run. A new
  `event_signal_group_idx` index on `event (source, kind, thread_key, ts)` lets PostgreSQL group
  in index order; pg_stat_statements showed about 127 MB of temp blocks per call and 4.4 TB
  written, firing `PostgresTempSpill`.

### Upgrade
- Migration `010_event_signal_group_idx.sql` builds one new index on `event`; `make migrate`
  applies it. On a large event table the build takes a table scan and lock; run it during a
  quiet window.

### Changed
- The README shows what an assistant can ask your archive, with a runnable example that adds a
  source of your own (`examples/your-own-source`). The measured numbers moved to
  `docs/guide/status.md`.
- No import cycles: the source registry is in `chronicle.sources`, the redaction patterns in
  `chronicle.scrub`, and `chronicle.adapters.builtin` registers the built-in adapters. Importing
  `chronicle.adapters` alone no longer registers them; plugins keep importing
  `chronicle.adapters.base`.

## [1.0.4] - 2026-12-26

### Fixed
- Lifeline says which days of the question's window have records when some have none, in
  the answer and in a refusal: "Coding records cover 5 of 7 days. No record for 2
  (2026-03-04, 2026-03-07)." It counts them in code, per kind of record the question is about, in
  `LIFELINE_TZ` days, and tells a day the ring was not worn from a missing record. A
  question about the "most" over partial data used to be refused or answered with no word of it.

### Added
- The log names what kind of reply cited nothing: `answered_uncited`,
  `said_not_covered` or `unclear`. It carries no text of the reply.

## [1.0.3] - 2026-12-26

### Fixed
- Lifeline asks the model once more when its first reply breaks the contract (no
  citation, an unknown one, not JSON) before it refuses. "Last night" is a window
  of its own instead of the last 30 days; when that night is not stored yet,
  the newest stored one answers and the answer says which.
- A refused question names its rule in the log, and `lifeline_ask` passes the
  reason to the caller. Neither carries text the model wrote.

### Added
- `scripts/enrich-batch.py`: scores a candidate enrich model on about 20 stored segments through the worker's prompt and parser, before `ENRICH_MODEL` switches to it. Prints counts only; the inputs file must be 0600 and is deleted with `--consume`. Its default model is `ovh/Mistral-Small-3.2-24B-Instruct-2506` (tier t2 in the privacy routes).
- `scripts/sample-facts.sql`: lists current stored facts with their subject, object, confidence and source segment; `tests/test_sample_facts.py` runs it against a made-up schema when `CHRONICLE_TEST_DSN` is set.

### Changed
- Docs: `.claude/rules/adapters.md` fact 56 records the per-part resume and the facade trap.

## [1.0.2] - 2026-12-16

### Fixed
- The per-folder resume of 1.0.1 never reached the worker: the `mail` adapter it builds is a facade that dropped the per-folder resume points. It now passes them on, with a test through that adapter, so Sent folders are read.

## [1.0.1] - 2026-12-16

### Fixed
- Mail resumes per folder. One watermark per source left a folder read for the first time later (Sent, behind an INBOX that was already ingested) unread, so `awaiting-reply` never saw an answer. The worker now takes each folder's resume point from the events already stored (`payload.arrived`, the file's download time, newly kept on every mail event) and a folder with nothing stored starts from the backfill window. Events stored before this fall back to the source watermark. The source watermark itself no longer moves backwards.

**Upgrade:** pull and restart. The next ingest reads every Sent folder from the backfill window once.

## [1.0.0] - 2026-12-16

The public surface is the eight MCP tools (`recall`, `first_mention`, `evolution`, `tally`, `timeline`, `open_commitments`, `ground`, `lifeline_ask`), held by `tests/test_mcp_server.py::test_tool_surface_is_unchanged`. From here a new tool is a minor, a removed or renamed one a major, a fix a patch. No change to the code since 0.10.1.

## [0.10.1] - 2026-12-15

### Added

- The maildir reader logs which wanted folders are not in the mirror and which folders are present (names only), so a missing Sent folder no longer looks like an empty one.

## [0.10.0] - 2026-12-15

### Added

- Sources and signals are files. `sources.d/*.toml` declares a source with one of the readers `maildir`, `mbox`, `sqlite`, `postgres`, `mysql`, `jsonl` or `http-json`, a `[map]` to the event fields, `[filter]`, `[redact]` and, for telemetry, `rollup = { gap = "derived" }`; `signals.d/*.toml` declares a signal with the generic rules `gap`, `outlier`, `awaiting` or `latest`, with no number in it. A Python file in `CHRONICLE_PLUGINS_DIR` can still `@register` a source. `python -m chronicle.doctor` validates every file and exits non-zero naming the file and the field (unknown field, literal secret, numeric threshold, unset env var, unreadable path); `python -m chronicle.doctor --discover --root DIR` writes starter files for the Maildirs and SQLite databases it finds and never overwrites. See `docs/sources.md` and `examples/`.

### Changed

- `mail` is now the shipped definition `chronicle/defaults/sources.d/mail.toml` read by the `maildir` reader, and the seven `/signals` signals are shipped definitions in `chronicle/defaults/signals.d/`. Their output is byte-identical (a golden test pins every adapter's events and `/signals`); `MailAdapter(...)` keeps its constructor. A file of yours with the same `name` replaces a shipped one, and `enabled = false` switches it off.

**Upgrade:** nothing to migrate and no setting is required; `MAIL_MAILDIR`, `MAIL_FOLDERS`, `MAIL_SENT_FOLDERS` and `MAIL_EXCLUDE_SENDERS` still work (the shipped definition names them as `*_env`). To add a source, set `CHRONICLE_SOURCES_DIR` (default `/etc/chronicle/sources.d`) and mount the directory into the container; the signals and plugins directories work the same way. No new dependency (Python 3.11+ `tomllib`).

## [0.9.7] - 2026-12-14

### Added

- Signal `awaiting-reply` on `GET /signals` (`memory:awaiting-reply` in kiwi): a person wrote, he has sent nothing in that thread since, and the wait is longer than he normally takes. The yardstick is his own reply latencies (an inbound message to his next message in its thread): that sender's when he has at least 3 of them, otherwise everyone's, beyond median + 2 spread and no longer than the slowest answer he ever gave in that pool (a longer wait is dormant, not an open wait, which also keeps the first poll after the upgrade to the threads still open); with fewer than 3 replies on record it says nothing. Threads join on In-Reply-To/References, so a reply that cites any message of the thread counts. The title and detail carry the sender's name and the wait, never the subject or text.
- The `mail` adapter also reads his sent folders as `kind="sent"` events (`To <name>: <subject> - <snippet>`, same snippet, redaction, bulk/auto-submitted filter and `show_sample = False` as inbound). Every mail event now carries `payload.refs`, the ids of the messages it answers hashed like `source_id`, so no raw Message-ID is stored; `from_name` joins `from` on inbound mail.

**Upgrade:** nothing to migrate. `MAIL_SENT_FOLDERS` (comma or newline separated; default `[Gmail]/Sent Mail`, `Sent`, `Sent Items`, `Sent Messages`, a folder that is not on disk is skipped; `none` turns it off) needs no change on the stack that mirrors Gmail. `MAIL_FOLDERS` is now split on commas only, because a folder name may hold a space; the default `INBOX` is unaffected. Mail already ingested has no `refs` but still joins, because its `source_id` is the id a reply points at; sent mail is read from the first `ingest --tier 4` after the upgrade (the adapter's 365-day backfill).

## [0.9.6] - 2026-12-14

### Added

- New source `selfmarks` (self-knowledge app, slice 1; closes #100): the owner's felt-change marks (better, same, worse, with a size), pulled from the approvals server's `GET /selfmarks/events`. One event per mark, keyed by its id and dated by when it was felt; an undo or a redo flips `undone` on the same event, and a mark entered after the moment carries `late`. Only `has_word` is read, never the word. A wrong token fails the run loudly and ingests nothing.

**Upgrade:** nothing to migrate. The source is off until `SELFMARKS_URL` and `SELFMARKS_TOKEN` (or `SELFMARKS_TOKEN_FILE`) are set (`.env.example`); `make doctor` reports SKIP until then. The token is the `chronicle=<token>` entry in approvals' `APPROVALS_SOURCE_TOKENS`.

## [0.9.5] - 2026-12-13

### Fixed

- Telegram events never got a `person_id`: the adapter did not pass Telegram's `sender_id` and the worker never wrote the column, so on a live deployment `person` was empty (no `is_self` row) and every segment's `participant_ids` was `{}`. Ingest now resolves `sender_id` to a `person` row (the sender of an outgoing message is marked `is_self`) and segments carry their `participant_ids`.

**Upgrade:** run `python -m chronicle.worker link-people` once to link events and segments stored before this fix. It re-reads the telegram source, only touches events with no person, and is safe to run twice. No migration.

## [0.9.4] - 2026-12-08

### Fixed

- `board-done` signals stayed in `/signals` only on the call that first raised them; the next call dropped them. They are now the items done on the newest day that has any, so they stay until a newer day replaces them.

## [0.9.3] - 2026-12-08

### Added

- `python -m chronicle.purge --source sessions` also finds stored `sessions` events whose text, title or cwd names the employer's folder and deletes their threads, so a filter fix reaches rows an earlier filter let in.

**Upgrade:** the homelab nightly runs it after each ingest.

## [0.9.2] - 2026-12-08

### Fixed

- The sessions source drops a report that names the employer's folder (`Projects/work`, `work/work`) when a backtick, space or full stop follows it, not only a slash.

**Upgrade:** delete earlier `sessions` events that name the folder (see the PR).

## [0.9.1] - 2026-12-08

- `WHEELHOUSE_CHRONICLE_KEY_FILE`: the sessions source can read the hub key from a mounted file instead of an env value, so the key the hub makes is never copied. Nothing to migrate.

## [0.9.0] - 2026-12-08

- New source `sessions` (life-memory slice 5, LM-6): the agent's last report of each session and each board item's state changes, read from the wheelhouse hub with its scoped read-only `chronicle` key (non-work data only). One event per session result (`kind` `turn_summary`, keyed session and result number) and per board state change (`board_state`). A session still working is held back until idle. The adapter drops anything naming the employer's folder as a second fence, and never reads what the owner typed.
- New signals on `GET /signals`: `agent-gap` (no agent session for longer than any earlier break, his own history as the baseline) and `board-done` (a board item reached done since the last one raised). Fields stay `id, kind, at, title, detail, url`.
- Fix: the wakapi adapter no longer splits one coding session in two when a run ends mid-session. A session whose last heartbeat is within 15 minutes of the run is held back, along with any session that ends after its start, and is emitted whole by the next run.

### Upgrade
- Nothing to migrate. The source is off until `WHEELHOUSE_HUB_URL` and `WHEELHOUSE_CHRONICLE_KEY` are both set (`.env.example`); `make doctor` reports it as SKIP until then.

## [0.8.3] - 2026-12-08

- Fix: `GET /signals` answered 500 on 0.8.2 (`fetchall()` on the `CREATE TABLE`/`INSERT` that stamp `signal_raised`); `q()` now returns no rows for a statement that makes none.

### Upgrade
- Nothing to migrate.

## [0.8.2] - 2026-12-08

- `chronicle-mcp` sends `Authorization: Bearer $CHRONICLE_API_TOKEN` to the API when the token is set, so the MCP keeps working once the API enforces it (chronicle/mcp_server.py).

### Upgrade
- Nothing to migrate. The MCP container reads the same `CHRONICLE_API_TOKEN` as the API (one env file).

## [0.8.1] - 2026-12-08

- `POST /last-contact {name}`: the newest messages with a named person, ordered by time, not relevance; «Егор» / «Єгор» / "Yehor" / "Egor" are one person (chronicle/contact.py).
- `GET /signals?after=<ISO>`: `{"signals":[{id,kind,at,title,detail,url}]}`, oldest first, `at >= after`: unusual against his own history (kinds `contact-gap`, `spend`, `sleep`, `coding-gap`; baselines from his data, no constants). `at` is when chronicle first raised the signal (table `signal_raised`), so a late-syncing source still yields a signal newer than the consumer's cursor (chronicle/signals.py).
- `make eval-life`: the gate for the life-memory redesign. Chronicle must answer more of his asks than telegram-sync plus Hindsight, or it exits non-zero (chronicle/evaluate_life.py, eval/life.json; golds still to fill in).
- Optional bearer token: set `CHRONICLE_API_TOKEN` and every route but `/health` needs `Authorization: Bearer`.

### Upgrade
- `migrations/009_signal_raised.sql` adds `signal_raised`; the API also creates it on the first `/signals` call, so no hand step. Set `CHRONICLE_API_TOKEN` to lock the API.

## [0.8.0] - 2026-11-25

- Lifeline: `POST /lifeline/ask` and the MCP tool `lifeline_ask(question, since?, until?)` answer one question across sleep, coding, Telegram and mail and return `{answer, citations: [{source, event_id, ts, snippet}]}`. Every cited id must be an event that was retrieved; an answer with no citation is a 422, not a guess. One planning call at most, then one answer call, through the same Bifrost key as enrich (`LIFELINE_MODEL`, default `ENRICH_MODEL`; `LIFELINE_TZ` sets the day boundary, default UTC).
- `GET /event/{id}` resolves a citation.
- `oura` adapter: per complete day, one `sleep`, `readiness`, `activity` and `heart` event ("Sleep 7h12, score 81, HRV 54") from the Oura warehouse, over a read-only session.
- `mail` adapter: one event per human-written message from the mail-sync Maildir (sender, subject, two-line snippet; no attachments, no quoted thread; bulk, list and auto-submitted mail dropped). Resumes by download time.
- CLAUDE.md split into a 6.6 KB core plus path-scoped `.claude/rules/*.md` (43.2 KB before), so agents load area facts only when they touch matching files. Text moved verbatim.
- `.worktreeinclude` copies the private `CLAUDE.local.md`, `.private-terms` and `.claude/rules/local-*.md` into new worktrees; those local rule files are gitignored.
- `redact()` now redacts a bare secret alone on a CRLF-terminated line; `$` under `(?m)` does not match before `\r`, so such a value was left as is (#47).

### Upgrade
- Events stored before this fix may hold a bare secret on a CRLF line: run `make redact-secrets` to count them, `APPLY=1` to rewrite.
- Set `OURA_DB_URL` for oura, and mount the Maildir and set `MAIL_MAILDIR` (optional `MAIL_FOLDERS`, default `INBOX`; `MAIL_EXCLUDE_SENDERS`) for mail. Both appear on the next `ingest --tier 4`; nothing else migrates.

## [0.7.6] - 2026-10-30

### Added
- The `github` source now reads the owner's history ledger (`github_pages`):
  the `events.jsonl` asset of a GitHub release, downloaded once per run with a
  read-only token and served to the adapter in windows. Ledger ids are the
  event ids, so reruns add nothing. `/freshness` lists `github` with its newest
  event.

### Upgrade
- Set `LEDGER_GITHUB_TOKEN` (a fine-grained token, read access to the ledger
  repository's contents). `scripts/nightly.sh` reads it from
  `../chronicle-ingest/.env`. Without it the source is skipped.
  `LEDGER_GITHUB_REPO` (`Egoushka/workspace`) and `LEDGER_GITHUB_TAG`
  (`ledger`) are optional.

## [0.7.5] - 2026-10-29

### Fixed
- The nightly run no longer stops every source when one source stack is retired.
  Cause: homelab-gitops #766 retired dawarich on 2026-10-13, its
  `dawarich_default` network went with it, and Compose refused to start the
  worker ("network dawarich_default declared as external, but could not be
  found"), so nothing was ingested from 2026-10-14 to 10-29. `scripts/nightly.sh`
  now runs without any external source network that does not exist, logs it and
  sends an ntfy warning.
- `/freshness` could not report `ok` while a retired source still had events:
  dawarich (last event 2026-06-30) read "silent" and would until it turned
  dormant at 365 days. A source with `source.enabled = false` is now left out
  of `/freshness`, and the worker skips it at ingest; its events stay.

### Upgrade
- To retire a source: `UPDATE source SET enabled = false WHERE source = '<name>'`.

### Changed
- README rewritten to the shared README standard: pitch, diagram, Why, Numbers
  with a source per row. Enrichment gating moved to docs/guide/operate.md, the
  curated-memory pairing to how-it-works.md, development to docs/guide/develop.md.

## [0.7.4] - 2026-10-08

### Changed
- The enrich prompt is two messages instead of one: a system message (instructions,
  owner, predicates; identical for every call of a deployment, so the provider's
  prompt cache can hit) and a user message (chat, date with weekday, text last).
  Output format and wording are unchanged.
- The worker reads that prompt from Langfuse (`chronicle/enrich`, chat type, label
  `production`, 5 min cache) and logs `prompt=chronicle/enrich@<version>`. Without
  keys, or with Langfuse unreachable, it uses the embedded copy in `enrich.py`.

### Upgrade
- Optional: set `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` in `.env`
  and add `langfuse_net` to the worker (see `compose.sources.example.yaml`). Unset,
  behaviour is the same as 0.7.3.

## [0.7.3] - 2026-10-06

### Changed
- chronicle-api and chronicle-worker share one image, `ghcr.io/egoushka/chronicle`
  (api builds it, worker only references it); they used to build two identical
  ~10 GB images. torch now comes from the CPU wheel index, pip layers use a
  BuildKit cache mount, and a `.dockerignore` keeps `models/` out of the build context.
- A tag push publishes `ghcr.io/egoushka/chronicle` and `chronicle-mcp` (new
  `.github/workflows/image.yml`; PRs build without pushing).

### Upgrade
- Optional: set `CHRONICLE_VERSION=X.Y.Z` in `.env` and `docker compose pull`
  to run the published image instead of building. Unset, behaviour is unchanged
  (`up` builds `:local`).

## [0.7.2] - 2026-10-04

### Added
- `/recall` takes `"rerank": true`: a chat model (`RERANK_MODEL`, through
  LiteLLM with chronicle's own key) reorders the top `RERANK_POOL` (40)
  segments and the best `limit` are returned. Off by default, and ignored when
  `RERANK_MODEL` is unset; any failure keeps retrieval order. `evaluate
  --rerank` measures it. Not yet evaluated.

### Upgrade
- Nothing changes until `RERANK_MODEL` is set in `.env` and a caller asks.

## [0.7.1] - 2026-10-04

The pre-extraction gate and the `nytka` source (off until configured).

### Added
- Pre-extraction gate for enrichment (`chronicle/gate.py`): `GATE_BACKEND=none|jev|chat`,
  default `none`. `jev` is TypeSafe's Jev through LiteLLM's `/typesafe`
  pass-through; `chat` is any LiteLLM chat model. Scores land in
  `segment.gate_p` / `gate_version` and are reused. `GATE_SKIP=0` (default) is
  shadow mode: score, still extract. `GATE_SKIP=1` skips segments under
  `GATE_THRESHOLD` (0.42). Replay on 600 enriched segments: 97% of facts and
  commitments kept, 21% of calls skipped.
- `ENRICH_RPM` (default 120) and `GATE_RPM` (default 300) cap calls a minute.
- `nytka` source (tier 4, narrative): ambient speech from a Nytka server's
  PostgreSQL, read in place over a read-only role (`NYTKA_DB_URL`). One
  utterance is one event, one conversation one thread. It skips speech inside
  the server's mute windows (the server applies them only to audio captured
  after they were saved), excludes `NYTKA_EXCLUDE_CONVERSATIONS` and
  conversations deleted upstream (not ones merged into another), and
  `doctor` never prints an utterance. Measured before enabling: 71-question
  eval 75.4% with and without it, with 456, 3,648 and 18,240 Nytka segments.
- `evaluate` prints which source each `/recall` result came from;
  `eval-homelab.sh` takes `EVAL_DB` and `EVAL_API` to run against a copy.

### Changed
- A source with no Hindsight bank (nytka, miniflux, owntracks) never reaches a
  curated memory or a hosted model: `v_promotable_facts` leaves out its facts
  and any fact it supports, and `enrich` does not select its segments.

### Upgrade
- Apply `migrations/007_enrich_gate.sql` and `migrations/008_promotion_bankless.sql`
  (`make migrate`): two columns, and the view.
- Nothing changes until `GATE_BACKEND` is set. The proxy needs
  `TYPESAFE_API_KEY` and a `GATE_KEY` virtual key first.
- Nytka stays off until `NYTKA_DB_URL` is set, the worker is on the
  `nytka_default` network (`compose.sources.example.yaml`), and the nightly run
  uses `TIER=4`. Create the read-only role first.

## [0.7.0] - 2026-09-29

Goals 6, 7 and 8 of ROADMAP.md: the lookup misses are explained, enrichment is
decided, a silent source is noticed.

### Added
- `GET /freshness`: each source's silence against its own longest gap in the
  past year; `ok` is false when any source is silent (a gatus body condition).
- `evaluate` logs every question with zero recall.
- `use_enrich` on `/recall`, `evaluate --enrich`, `ENRICH_THREADS`: the A/B
  switch for enrichment as a third lexical list.

### Changed
- Enrichment writes `segment.enrich_text` and no longer rewrites `embed_text`
  or drops the embedding. Still off by default: the A/B scored 71.8% against
  75.4% without it (36,635 segments enriched).

### Upgrade
- Apply `migrations/006_enrich_side_index.sql` (`make migrate`): a column, a
  partial index, and `hybrid_search` gains `use_enrich`.

## [0.4.0] - 2026-09-29

Goal 0.5 of ROADMAP.md: segment size is measured, not assumed. The cap was
swept on the eval's threads and the reference archive rebuilt at the winner:
71 questions, chronicle 75.4% (was 71.1%) vs ripgrep 54.2%.

### Changed
- Default events per segment is 15, not 30 (`SEGMENT_MAX_MESSAGES`,
  `segment_chat(max_messages=)`, `make resegment`'s `CAP`). Swept on 46 eval
  threads: 15 -> 73.2%, 20 -> 71.6%, 30 -> 71.1%. Rebuilt archive at 15:
  lookup recall 67.0% -> 75.5%, complete misses 10 -> 7, lookup p@1 unchanged
  (36.2%); the one evolution question that scored went from found to missed.
- `chronicle-db` runs PostgreSQL 18 (`pgvector/pgvector:0.8.6-pg18`, pinned by
  digest; pgvector stays 0.8.6). From 18 the image keeps its data in
  `/var/lib/postgresql/18/docker`, so the volume is a new one, `chronicle_pg18`,
  mounted at `/var/lib/postgresql`. The old `chronicle_pg` stays declared and
  untouched.
- README states the 2026-09-29 eval (71 questions: chronicle 71.1% vs ripgrep
  54.2%, 68.4% with answer words), not the 2026-09-26 one (63.5% vs 62.8%, which
  had leaked answer words into grep's keywords), and no longer calls retrieval
  level with grep.
- CLAUDE.md records the segment cap sweep and the rebuild at 15.

### Upgrade
- A new major cannot read the old data directory. On an existing install, dump
  before switching and restore into the new, empty volume: stop the api,
  `pg_dumpall` from the 16 container, stop it, deploy this compose file, start
  `chronicle-db` alone, restore the dump through the `postgres` database, then
  start the rest. The migrations in `./migrations` run on the empty volume
  first; drop the `chronicle` database they built before restoring, or the
  restore collides with it. A fresh install needs nothing.
- The new cap applies to NEW segments only. To rebuild existing ones, run
  `python -m chronicle.worker resegment --thread K …` in the worker for each
  narrative thread with a segment over 15 events, then `embed`. Rebuilding
  drops those segments' enrichment (facts, commitments, entity mentions,
  summaries); re-run `enrich` afterwards if you use it. Reference archive: 184
  threads, 37,540 -> ~49,300 segments, ~5 h of CPU embedding at ~170/min.

## [0.3.0] - 2026-09-29

Goal 0.4 of ROADMAP.md: chronicle beats ripgrep by 10+ points on its
owner's questions, measured honestly. Goal 0.3 (secret redaction) is still
open; the minor number counts goals done, not the highest one.

### Changed
- The grep baseline's keywords are the question's own words only — stems,
  other spellings, the RU/UK form of the same word, never a word from the
  answer (`Question.keywords` in `chronicle/evaluate.py`). On 71 questions:
  chronicle 71.1% vs ripgrep 54.2%; grep with answer words scores 68.4%.

## [0.2.0] - 2026-09-29

Goal 0.2 of ROADMAP.md: a deployment says which release it runs.

### Added
- `chronicle.__version__`, reported by the api's `/health`, so a deployment
  says which release it runs.
- This changelog and [ROADMAP.md](ROADMAP.md).
- `worker resegment --thread K --max-messages N` and `SEGMENT_MAX_MESSAGES`,
  to measure the segment cap; `make eval-threads` for its scope.
- Secret redaction at ingest for every source (`chronicle/redact.py`), and
  `make redact-secrets` to rewrite what is already stored.

### Fixed
- Reply edges now suppress segment splits; the worker had disabled the rule.
- Telegram's service account (777000) is excluded; run `make purge-excluded`.
- Eval scores p@1 per segment, routes evolution questions to `/evolution`,
  and `make eval` runs at all (it was a silent no-op).

### Upgrade
- Run `python -m chronicle.redact` in the worker to count stored secrets,
  then `--apply` and `embed`. Rotate anything it finds: redaction removes the
  value from chronicle, not from wherever else it was pasted.

## [0.1.0] - 2026-09-29

First public release: the state of the reference deployment when the
repository went public.

### Added
- Event store on PostgreSQL 16 + pgvector (migrations 001-005): events,
  segments, bi-temporal facts, commitments, entities, erasure log.
- Segmentation by a per-thread fitted time gap; incremental and safe to
  re-run (hard-won facts 37-38).
- 18 adapters behind a source policy (density, tier, Hindsight bank), with
  `doctor` to validate a source before ingesting it.
- Hybrid retrieval: dense BGE-M3 + IDF-weighted lexical, fused by RRF, with
  the question's own date window (facts 46-47).
- HTTP api (`/recall`, `/first-mention`, `/evolution`, `/tally`, `/stats`)
  and an MCP server (mcp 2.x) over the same functions.
- Enrichment through any OpenAI-compatible endpoint, off by default.
- Erasure: `make purge-excluded` deletes what an adapter's filters now
  exclude, with an `erasure_log` row per run.
- Evaluation harness: chronicle vs ripgrep on your own questions.
