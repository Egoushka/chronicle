"""scripts/sample-facts.sql runs against a made-up database with the columns it reads.

Needs a PostgreSQL the test can reach: CHRONICLE_TEST_DSN, e.g. postgresql://u@localhost/db. Skipped without it
(the sandbox has no Postgres; CI sets the DSN in the migration smoke job). The schema below is the subset of
migrations/001_core.sql and migrations/002_retrieval.sql that the sample reads, copied in the same shape, so
the query is checked against the real view definition and the real column names.
"""

import os
import pathlib

import pytest

psycopg = pytest.importorskip("psycopg")

DSN = os.environ.get("CHRONICLE_TEST_DSN")
SQL_FILE = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "sample-facts.sql"

SCHEMA = """
CREATE TABLE entity (
    entity_id BIGSERIAL PRIMARY KEY,
    entity_type TEXT NOT NULL,
    canonical_name TEXT NOT NULL
);
CREATE TABLE segment (
    segment_id BIGSERIAL PRIMARY KEY,
    thread_key TEXT NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    source_event_ids TEXT[] NOT NULL
);
CREATE TABLE fact (
    fact_id BIGSERIAL PRIMARY KEY,
    subject_id BIGINT REFERENCES entity(entity_id),
    predicate TEXT NOT NULL,
    object_text TEXT,
    object_id BIGINT REFERENCES entity(entity_id),
    t_valid TIMESTAMPTZ NOT NULL,
    t_invalid TIMESTAMPTZ,
    t_expired TIMESTAMPTZ,
    version BIGINT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.5,
    polarity SMALLINT NOT NULL DEFAULT 1,
    source_segment_id BIGINT REFERENCES segment(segment_id),
    source_event_ids TEXT[] NOT NULL
);
CREATE OR REPLACE VIEW v_current_facts AS
SELECT DISTINCT ON (subject_id, predicate)
       fact_id, subject_id, predicate, object_text, object_id,
       t_valid, version, confidence, source_event_ids
FROM fact
WHERE t_invalid IS NULL AND t_expired IS NULL AND polarity = 1
ORDER BY subject_id, predicate, version DESC;
"""

# Made-up people and places only.
FIXTURE = """
INSERT INTO entity (entity_id, entity_type, canonical_name) VALUES (1, 'person', 'Alpha'), (2, 'place', 'Gamma');
INSERT INTO segment (segment_id, thread_key, started_at, source_event_ids)
VALUES (10, 'thread-a', '2024-03-01T10:00:00+00', '{e1,e2}'), (11, 'thread-b', '2025-06-01T09:00:00+00', '{e9}');
INSERT INTO fact (subject_id, predicate, object_text, t_valid, t_invalid, version, confidence, polarity,
                  source_segment_id, source_event_ids) VALUES
  (1, 'lives_in', 'Beta',  '2024-03-01T10:00:00+00', '2025-06-01T09:00:00+00', 1, 0.6, 1, 10, '{e1}'),
  (1, 'lives_in', 'Gamma', '2025-06-01T09:00:00+00', NULL,                   2, 0.9, 1, 11, '{e9}'),
  (1, 'works_at', 'Delta', '2024-03-01T10:00:00+00', NULL,                   1, 0.8, 1, 10, '{e2}'),
  (1, 'likes',    'Echo',  '2024-03-01T10:00:00+00', NULL,                   1, 0.7, -1, 10, '{e2}');
"""


@pytest.fixture
def conn():
    if not DSN:
        pytest.skip("CHRONICLE_TEST_DSN not set")
    # Autocommit: the schema must exist for good before the teardown drops it (a rollback would undo the create).
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute("DROP SCHEMA IF EXISTS sample_facts_test CASCADE")
        c.execute("CREATE SCHEMA sample_facts_test")
        c.execute("SET search_path TO sample_facts_test")
        c.execute(SCHEMA)
        c.execute(FIXTURE)
        yield c
        c.execute("DROP SCHEMA sample_facts_test CASCADE")


def sample_sql() -> str:
    # psql meta-lines start with a backslash; the file has none today, but the test should not depend on that.
    return "\n".join(line for line in SQL_FILE.read_text().splitlines() if not line.startswith("\\"))


def test_sample_returns_only_the_current_versions_with_polarity_one(conn):
    rows = conn.execute(sample_sql()).fetchall()
    cols = [d.name for d in conn.execute(sample_sql()).description]
    got = sorted((r[cols.index("subject")], r[cols.index("predicate")], r[cols.index("object_text")]) for r in rows)
    # lives_in: Beta is invalidated, Gamma is the newest version; works_at is current; likes has polarity -1.
    assert got == [("Alpha", "lives_in", "Gamma"), ("Alpha", "works_at", "Delta")]


def test_sample_cites_the_segment_and_its_events(conn):
    cur = conn.execute(sample_sql())
    cols = [d.name for d in cur.description]
    by_pred = {r[cols.index("predicate")]: dict(zip(cols, r)) for r in cur.fetchall()}
    assert by_pred["lives_in"]["thread"] == "thread-b"
    assert by_pred["lives_in"]["source_event_ids"] == ["e9"]
    assert by_pred["works_at"]["thread"] == "thread-a"
