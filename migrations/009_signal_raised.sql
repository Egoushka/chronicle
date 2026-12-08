-- When chronicle first raised each signal (spec life-memory, `GET /signals`): `at` only grows, so a source that syncs late
-- still yields a signal newer than the consumer's cursor. The API also creates it on first use, so an upgrade needs no hand step.
CREATE TABLE IF NOT EXISTS signal_raised (id text PRIMARY KEY, raised_at timestamptz NOT NULL DEFAULT now());
