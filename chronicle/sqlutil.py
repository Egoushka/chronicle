"""Small SQL helpers that need no web framework, so tests can run them anywhere."""


def fetch_rows(cur) -> list[tuple]:
    """The rows a statement produced. DDL and a plain INSERT produce none, and psycopg's fetchall() raises on them
    (the live 500 on /signals in 0.8.2, which stamps signal_raised with a CREATE TABLE and an INSERT)."""
    return cur.fetchall() if cur.description else []
