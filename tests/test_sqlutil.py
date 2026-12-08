import pytest

from chronicle.sqlutil import fetch_rows


class Cur:
    def __init__(self, description, rows):
        self.description, self.rows = description, rows

    def fetchall(self):
        if self.description is None:
            raise RuntimeError("the last operation didn't produce records (command status: CREATE TABLE)")
        return self.rows


def test_a_statement_that_makes_no_rows_returns_an_empty_list():
    assert fetch_rows(Cur(None, [])) == []


def test_a_select_returns_its_rows():
    assert fetch_rows(Cur([("x",)], [(1,)])) == [(1,)]


def test_the_unguarded_call_is_what_broke():
    with pytest.raises(RuntimeError):
        Cur(None, []).fetchall()
