---
title: "Troubleshooting"
description: "Symptoms with cause and fix: compose start errors, doctor findings, empty or slow /recall, /tally and lifeline errors, and where to report a problem."
order: 9
section: "Guides"
---

Each entry is a symptom, its cause and the fix. The messages come from the code ([compose.yaml](../../compose.yaml), [doctor.py](../../chronicle/doctor.py), [api.py](../../chronicle/api.py), [worker.py](../../chronicle/worker.py)). Run `doctor` first when the problem is a source ([Connect a source](sources.md#what-doctor-checks)).

## Compose stops with "set DB_PASSWORD in chronicle/.env"

Cause: `DB_PASSWORD` is empty or missing. The compose file refuses to start any service that needs it.

Fix: set `DB_PASSWORD` in `.env` and start again ([Quickstart](quickstart.md#configure)).

## Tables are missing after the first start

Cause: the migrations run only when the database directory is empty. A first start that failed halfway leaves them unapplied.

Fix: on a fresh install only, remove the volumes and start again.

```bash title="Start over with empty volumes"
docker compose down -v
docker compose up -d chronicle-db chronicle-api chronicle-mcp
```

> [!CAUTION]
> `docker compose down -v` deletes every event and segment. Do not use it on an install that holds data you want.

## /health answers 503 "db unreachable"

Cause: the api cannot reach `chronicle-db`. The message ends with the driver's error.

Fix: check that `chronicle-db` is running with `docker compose ps`, and that the api and the database share the Compose network.

## doctor: "unable to open database file"

Cause: the SQLite path is wrong or not mounted. A second cause is less obvious: a WAL-mode database needs to create a `-shm` file even for a read-only connection, so a bind mount marked `:ro` fails while the same file on a read-write mount opens.

Fix: correct the host path. Mount the directory read-write; the `mode=ro` URI in the adapter keeps the connection read-only.

## doctor: "not configured"

Cause: the source's variables in `.env` are incomplete, so the source is skipped. For an API-kind adapter the line adds "(API adapters need MCP wiring)".

Fix: set the `<SOURCE>_*` variables for that source ([Connect a source](sources.md)).

## doctor: "host unreachable", "wrong credentials" or "schema mismatch"

These are hints doctor prints under a failed source.

- "host unreachable": the stack is down, or chronicle is not on its network. Start it and check the network.
- "wrong credentials": the source's password is wrong. Fix it in `.env`.
- "schema mismatch": the upstream stack has a different table layout than the adapter expects. Check its version and fix the adapter's query; do not guess.
- "pip install pymysql" or "pip install 'psycopg[binary]'": the driver is missing from the image you run.

## doctor: "reachable, but produced no events at all"

Cause: the upstream is empty, or the adapter's query filters everything out.

Fix: confirm the source holds data, then re-run `doctor`. A source with nothing in the last 90 days is a warning, not a failure, and is expected for a dormant source.

## /recall returns no results

Cause: only embedded segments are searched. Ingest and segment do not make a segment searchable by themselves.

Fix: run `embed`, then ask again ([Quickstart](quickstart.md#embed)).

## The first /recall is slow

Cause: the encoder loads on first use.

Fix: ask again. A warm call is fast.

## /tally answers 503 "tally role unavailable"

Cause: migration 004 has not run, so the read-only `chronicle_tally` role does not exist.

Fix: apply [004_tally_role.sql](../../migrations/004_tally_role.sql) to the database.

## /tally answers 400

Cause: the request has no `sql`, or the SQL failed. The failure message is the database error, so the caller can fix the query.

Fix: send a `sql` field holding a read-only query ([Reference](reference.md#http-api)).

## /lifeline/ask answers 503 "lifeline needs LITELLM_BASE_URL..."

Cause: the route needs an OpenAI-compatible model endpoint, and `LITELLM_BASE_URL`, `LITELLM_API_KEY` and `LIFELINE_MODEL` (or `ENRICH_MODEL`) are not all set.

Fix: set them in `.env` and restart `chronicle-api` ([Reference](reference.md#environment-variables)).

## /lifeline/ask answers 404, 400 or 502

- 404 "no events found in that window for those sources": widen the window or pick sources that hold events in it.
- 400 "empty question" or "empty time window": send both. A question over 1000 characters is also a 400.
- 502 "lifeline model call failed": the model endpoint answered with an error. Check its address and key.

## resegment: "resegment needs --thread"

Cause: `resegment` rebuilds only the threads you name.

Fix: pass `--thread` once per thread, or use the make target ([Rebuild threads at a new segment cap](operate.md#rebuild-threads-at-a-new-segment-cap)).

## purge: "purge incomplete ... rolling back"

Cause: after the delete, some events, segments or entity mentions remained. The transaction is rolled back, so nothing was removed.

Fix: nothing is lost. Re-run the purge without `APPLY=1` to see what is left, and open an issue with the output if it persists ([Erase what a filter now excludes](operate.md#erase-what-a-filter-now-excludes)).

## evaluate: "ripgrep (rg) not installed"

Cause: the harness compares chronicle with ripgrep, so it needs `rg` on the path.

Fix: install ripgrep ([Measure it against grep](evaluate.md)).

## Report a problem

Open an issue at [github.com/Egoushka/chronicle/issues/new/choose](https://github.com/Egoushka/chronicle/issues/new/choose). The repository has no issue form, so a blank issue is the route. Include:

- the version, from `/health` or `CHANGELOG.md`;
- your operating system and Docker version;
- the command or request you ran;
- the full output, with any addresses, passwords and message text you do not want public removed.

For a security problem, follow [SECURITY.md](../../SECURITY.md) instead of opening a public issue.
