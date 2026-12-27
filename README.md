<picture>
  <source media="(max-width: 600px)" srcset=".github/readme/welcome-phone.svg">
  <img alt="Chat messages as stars in an evening sky. One message says almost nothing. The silences between them split the sky into two constellations: five messages about a flat form a house, and six hours later five about signing form a key. A person at a telescope asks when they first mentioned the flat." src=".github/readme/welcome.svg" width="100%">
</picture>

<p>
  <a href="https://github.com/Egoushka/chronicle/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/Egoushka/chronicle/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5f5a51"></a>
</p>

Self-hosted memory for one person's chat archive and activity streams, indexed by conversation instead of by message and served to AI assistants over MCP.

<!-- readme:status:start -->
**Parked**. It works; I am not changing it now and may come back. I stopped running it on my own server on 2026-12-06; the code, tests and history stay here.
<!-- readme:status:end -->

Most chat messages are a few characters: `ок`, `ага`, `+1`, `😂`. Index each one and those fragments crowd the search
and bury the messages that say something. Chronicle indexes whole exchanges instead, next to your coding time, spending,
places and notes on one timeline, and your assistant asks it what you said and did.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/readme/demo-dark.svg">
  <img alt="Terminal recording: chronicle segmenter, router and name keys on a ten-message sample chat" src=".github/readme/demo-light.svg">
</picture>

<sub>One real run of <a href="https://github.com/Egoushka/chronicle/blob/main/.github/readme/demo.py">.github/readme/demo.py</a>: ten invented messages cut into two segments, four questions routed to a tool, and four spellings of one name given one key.</sub>

## Ask your own past, and get the lines that prove it

- **Get the whole exchange back, with its sources.** A search returns the run of messages around a match, the date and
  the ids of the events it came from, so an assistant can quote what was said. "When did this first come up?" has its
  own tool. On 71 of the author's own questions it found 75.4% against 54.2% for ripgrep
  ([CHANGELOG 0.4.0](CHANGELOG.md#040---2026-09-29)).
- **Bring in an app it has never heard of, with one file.** `doctor --discover` walks a folder and writes a definition
  for each SQLite database and Maildir it finds. Mail exports, PostgreSQL, MariaDB, JSON lines and HTTP APIs work the
  same way, read-only ([example below](#worked-example-add-an-app-it-has-never-heard-of)).
- **Ask one question across sleep, coding, chat and mail.** The `lifeline_ask` tool answers with citations to events it
  retrieved, or refuses. It needs a model endpoint you configure, and reads the Oura, Wakapi, Telegram and mail sources
  ([lifeline.py](chronicle/lifeline.py)).
- **Hear what is unusual for you.** `GET /signals` reports things such as a message waiting longer than you usually
  take to answer, or a habit quiet for longer than ever before. The thresholds come from your own history, and a signal
  is a file too ([examples/signals.d](examples/signals.d)).
- **Find the last thing someone said, however you spell them.** `POST /last-contact` matches a name across Russian,
  Ukrainian and Latin spellings and returns the newest messages with that person.
- **Check that it beats grep for you before you trust it.** Write questions from memory, and the harness scores
  chronicle against ripgrep on your own archive ([measure it](docs/guide/evaluate.md)).

## Worked example: add an app it has never heard of

Say a reading app of yours keeps notes in SQLite. This needs no database and no model. After the
[Quickstart](#quickstart), in the same shell:

```bash
pip install --quiet 'psycopg[binary]' pymysql
export PYTHONPATH=. CHRONICLE_SOURCES_DIR=$PWD/my-sources
python examples/your-own-source/make_app.py my-app   # an invented app: four notes in SQLite
python -m chronicle.doctor --discover --root my-app
```

```text
chronicle doctor --discover  my-app  ->  .../chronicle/my-sources

  + sqlite-reader-note.toml

  Edit the `why` and `tier` lines, then run `python -m chronicle.doctor --tier 4`.
```

It read the table, found the time column and how times are stored, and wrote this (trimmed):

```toml
name = "sqlite-reader-note"
reader = "sqlite"
path = 'my-app/reader.db'
ts_storage = "iso"
query = '''
SELECT "id" AS id, "created_at" AS ts, "body" AS text
FROM "note"
WHERE "created_at" > :since AND "created_at" <= :until
ORDER BY "created_at", "id"
'''

[map]
ts = "{ts}"
source_id = "{id}"
text = "{text}"
```

`python -m chronicle.doctor --tier 4` then reads the source and shows what would be ingested, before a single row is
stored (the lines for sources that are not set up are cut):

```text
  ! sqlite-reader-note  [definition] 4 events, but: no events in the last 90 days (validated against history instead) — expected for a dormant source, suspicious for telegram or wakapi
      e.g. [2026-01-12T09:10] 'The flat on Lisova has a boiler; ask what a winter costs.'

  0 ok · 1 warn · 0 fail · 23 not configured
```

The warning is right: the invented notes are old. The same file format filters rows, scrubs patterns and rolls up
noisy streams ([wire your own source or signal](docs/sources.md)).

## Quickstart

This part needs Python 3.11 or later and git, nothing else: no database, no model download, no account. It runs the
segmenter, the question router and the name keys from this repository on a ten-message sample chat, then the unit
suite.

```sh
git clone --depth 1 https://github.com/Egoushka/chronicle && cd chronicle
python -m venv .venv && . .venv/bin/activate
pip install --quiet numpy pytest httpx 'mcp>=2.2,<3'
PYTHONPATH=. python .github/readme/demo.py
PYTHONPATH=. python -m pytest tests -q
```

### Run the whole service

The service itself needs Docker with Compose and a source of your own to read; the
[quickstart guide](docs/guide/quickstart.md) walks through one Telegram archive step by step.

```text
git clone https://github.com/Egoushka/chronicle.git && cd chronicle
cp .env.example .env                                   # DB_PASSWORD, the owner, one block per source
cp compose.sources.example.yaml compose.override.yaml  # how the worker reaches your sources; trim it
docker compose up -d chronicle-db chronicle-api chronicle-mcp

docker compose --profile batch run --rm chronicle-worker python -m chronicle.worker doctor --tier 1
docker compose --profile batch run --rm chronicle-worker python -m chronicle.worker all --tier 1
```

`doctor` checks every source read-only before a single row is ingested: reachability, timestamps that are really
timestamps, duplicate ids, import time posing as event time. Every database adapter here was wrong somewhere the
first time it met a real database. `all` runs ingest, fit-gaps, segment, enrich (off) and embed; every stage is
incremental, so the same command is the nightly job. Point an MCP client at `http://127.0.0.1:8031/sse`.
Set `CHRONICLE_API_TOKEN` in `.env` to require a bearer token on the HTTP API.

## What it does

```mermaid
flowchart LR
  tg[Chat archive] --> ad[Read-only adapters]
  st[Coding time, spending, music, photos, documents] --> ad
  ad --> ev[Events: one timeline]
  ev --> seg[Segments: whole exchanges]
  seg --> pg[(PostgreSQL + pgvector)]
  pg --> api[HTTP API]
  pg --> mcp[MCP server]
  mcp --> ai[AI assistant]
```

1. **Reads your sources read-only** into immutable events on one timeline. Adapters for Telegram, Wakapi, Karakeep,
   OwnTracks, Last.fm and GitHub are tested; Dawarich, Firefly, Forgejo, Immich, Miniflux and Paperless are partial
   ([status](docs/guide/status.md)). Every database-backed adapter has run against its real application's database on
   the author's deployment.
2. **Cuts events into segments**, at a time gap fitted to each chat, with a size cap and replies holding an exchange
   together. Dense streams are rolled up first: editor heartbeats become coding sessions, GPS points become stays.
3. **Indexes segments** in one PostgreSQL: BGE-M3 embeddings with an exact scan, so date filters stay exact
   ([ADR-001](docs/ADR-001-postgres-not-qdrant.md)), and a full-text branch weighted by how rare each word is. The two
   rankings merge by reciprocal rank fusion.
4. **Answers over HTTP and MCP** (Model Context Protocol, how assistants call tools): search, first mention, how a
   topic changed, timeline, open commitments, claim checking and the cross-source question. A date named in the
   question narrows the search. Routing is fixed rules, logged.
5. **Forgets on request.** Every derived row cites its events, so excluding a chat removes what was built from it, and
   secrets are redacted before a row is stored.

[How it works](docs/guide/how-it-works.md) follows the pipeline; the [reference](docs/guide/reference.md) lists tools,
routes and settings.

## What it does not do

- The MCP port has no authentication, and the HTTP API has none until you set a token.
- The MCP `tally` tool cannot succeed: nothing writes SQL from a question. Call `POST /tally` with your own SQL, which
  runs as a read-only role ([reference](docs/guide/reference.md#mcp-tools)).
- Calendar, Jira, Gmail, Notion, LinkedIn and Slack adapters are not built.
- No trained query router and no recency penalty on old content.
- No summaries of summaries. Enrichment (an LLM pass that extracts facts per segment) exists and is off: it lowered
  the score.
- It never writes to your sources.

> [!WARNING]
> The database holds every message of every chat it reads, other people's words included, and nothing
> authenticates. Keep ports 8030 and 8031 on loopback and reach them over an SSH tunnel ([SECURITY.md](SECURITY.md)).

## Where it is going

Parked means nothing here is being worked on now.

| Direction | State | Source |
|---|---|---|
| Add a source or a signal as one TOML file | Works today | [docs/sources.md](docs/sources.md) |
| No secret reaches the index, the MCP server or a model, backfill included | Planned | [roadmap](ROADMAP.md) |
| A fresh host gets from `git clone` to a first answer by the docs alone, proven in CI | Planned | [roadmap](ROADMAP.md), [#83](https://github.com/Egoushka/chronicle/issues/83) |
| No "waiting for your reply" for machine senders | Planned | [#102](https://github.com/Egoushka/chronicle/issues/102) |
| The calendar source working end to end | Planned | [roadmap](ROADMAP.md) |
| Facts that recur across conversations promoted into a curated memory | Idea | [roadmap](ROADMAP.md) |

## Docs

- [Overview](docs/guide/index.md): who it is for, what it leaves out, where it stands
- [Quickstart](docs/guide/quickstart.md): from a clone to a first answer from `/recall`
- [Connect a source](docs/guide/sources.md): every adapter, its tier and the variables it needs
- [Deploy and operate](docs/guide/operate.md): nightly run, upgrades, erasure, redaction, gated enrichment, rollback
- [Measure it against grep](docs/guide/evaluate.md): the evaluation harness and how to keep it honest
- Rendered at [hrabovskyi.online/projects/chronicle/docs/](https://hrabovskyi.online/projects/chronicle/docs/)
- [How it works](docs/guide/how-it-works.md) · [Reference](docs/guide/reference.md) · [Status and evidence](docs/guide/status.md) · [Develop](docs/guide/develop.md)
- [Research](docs/RESEARCH.md) · [Deploy notes](docs/DEPLOY.md) · ADRs [001](docs/ADR-001-postgres-not-qdrant.md), [002](docs/ADR-002-entity-resolution.md), [003](docs/ADR-003-onnx-query-encoder.md)
- [Roadmap](ROADMAP.md) · [Changelog](CHANGELOG.md) · [Security](SECURITY.md)

## Help and feedback

Questions, bugs and ideas: [open an issue](https://github.com/Egoushka/chronicle/issues/new/choose). Security reports
go through [SECURITY.md](SECURITY.md).

Apache-2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE). Not affiliated with or endorsed by Telegram or any service it reads.