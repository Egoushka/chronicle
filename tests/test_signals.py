from datetime import date, datetime, timedelta, timezone

from chronicle import signals as S

NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)


def every(n, count, last):
    return [last - timedelta(days=n * i) for i in range(count)]


def test_contact_gap_fires_past_his_longest_gap_and_not_before():
    last = date(2026, 12, 7) - timedelta(days=40)
    days = every(5, 20, last)                       # talks every 5 days, then stops
    assert S.contact_gap("Олена", days, NOW).kind == "contact-gap"
    quiet = every(5, 20, date(2026, 12, 7) - timedelta(days=3))
    assert S.contact_gap("Олена", quiet, NOW) is None


def test_contact_gap_baseline_is_his_own():
    # Someone he talks to yearly: 200 quiet days is normal, 400 is not.
    yearly = [date(2020, 1, 1) + timedelta(days=365 * i) for i in range(5)]
    assert S.contact_gap("x", yearly, datetime(2024, 7, 18, tzinfo=timezone.utc)) is None
    assert S.contact_gap("x", yearly, datetime(2025, 2, 5, tzinfo=timezone.utc))


def test_contact_gap_without_history_is_silent():
    assert S.contact_gap("new", [date(2026, 1, 1)], NOW) is None


def test_spend_fires_on_a_big_month_only():
    prev = [900, 1000, 1100, 950, 1050]
    assert S.spend("2026-12", 2400, prev, NOW).kind == "spend"
    assert S.spend("2026-12", 1080, prev, NOW) is None
    assert S.spend("2026-12", 2400, [1000], NOW) is None      # no baseline yet


def test_sleep_fires_on_a_short_night_only():
    hist = [7.0, 7.5, 6.8, 7.2, 7.4, 7.1]
    assert S.sleep(date(2026, 12, 6), 3.5, hist).kind == "sleep"
    assert S.sleep(date(2026, 12, 6), 6.6, hist) is None
    assert S.sleep(date(2026, 12, 6), 3.5, [7.0, 7.1]) is None


def test_coding_gap():
    last = date(2026, 12, 7) - timedelta(days=30)
    days = [last - timedelta(days=i) for i in range(0, 40, 2)]
    assert S.coding_gap("wakapi", days, NOW).kind == "coding-gap"
    ok = [date(2026, 12, 7) - timedelta(days=i) for i in range(1, 40, 2)]
    assert S.coding_gap("wakapi", ok, NOW) is None


def test_gap_signal_does_not_look_new_as_the_silence_grows():
    last = date(2026, 11, 1)
    days = every(5, 20, last)
    a = S.contact_gap("x", days, NOW)
    b = S.contact_gap("x", days, NOW + timedelta(days=3))
    assert a.at == b.at and a.key == b.key


def test_cursor_returns_only_newer_candidates_oldest_first():
    mk = lambda d: S.Signal("sleep", str(d), datetime(2026, 12, d, tzinfo=timezone.utc),
                            "", 1, 2, [])
    got = S.after_cursor([mk(5), mk(3), mk(4)], datetime(2026, 12, 3, tzinfo=timezone.utc))
    assert [s.at.day for s in got] == [4, 5]
    assert S.parse_cursor(None) is None


def test_collect_runs_every_detector_over_fake_rows():
    def q(sql, params=()):
        if "telegram" in sql:
            return [("telegram:1", "Олена", every(5, 20, date(2026, 10, 1)), 9)]
        if "firefly" in sql:
            return [("2026-07", 1000.0, 1, NOW), ("2026-08", 1100.0, 2, NOW),
                    ("2026-09", 900.0, 3, NOW), ("2026-12", 5000.0, 4, NOW)]
        if "oura" in sql:
            return [(date(2026, 12, d), 7.0 + d % 2 / 10, d) for d in range(1, 6)] + \
                   [(date(2026, 12, 6), 3.0, 99)]
        if "board_state" in sql:
            assert "signal_raised" not in sql, "board-done must not depend on what was already raised"
            return [("Ship the thing", NOW, 77)]
        if "turn_summary" in sql:
            return [(date(2026, 11, d), 50 + d) for d in (1, 2, 4, 5, 8, 9)]
        return [(date(2026, 12, 7) - timedelta(days=i),) for i in range(1, 30, 2)]
    found = S.collect(q, NOW)
    assert {s.kind for s in found} == {"contact-gap", "spend", "sleep", "agent-gap", "board-done"}
    assert [s.title for s in found if s.kind == "board-done"] == ["Done: Ship the thing"]


def test_agent_gap_fires_past_his_longest_break_only():
    days = [date(2026, 11, d) for d in (1, 2, 4, 5, 8, 9)]
    assert S.agent_gap(days, NOW).kind == "agent-gap"
    assert S.agent_gap(days, datetime(2026, 11, 11, tzinfo=timezone.utc)) is None
    assert S.agent_gap(days[:3], NOW) is None


def fake_store():
    """An in-memory `signal_raised`, answering the three statements `raised` sends."""
    table, clock = {}, [datetime(2026, 12, 8, 10, tzinfo=timezone.utc)]

    def q(sql, params=()):
        if sql.startswith("CREATE"):
            return []
        if sql.startswith("INSERT"):
            new = [i for i in params[0] if i not in table]
            for i in new:
                table[i] = clock[0]
            return [(i,) for i in new]
        ids, cur = params[0], params[1]
        return sorted(((i, table[i]) for i in ids if i in table and (cur is None or table[i] >= cur)),
                      key=lambda r: (r[1], r[0]))
    return q, clock


def test_at_is_when_chronicle_raised_it_so_a_late_signal_still_follows_the_cursor():
    q, clock = fake_store()
    old = S.Signal("sleep", "2026-11-01", datetime(2026, 11, 1, tzinfo=timezone.utc), "short", 3, 7, [])
    first = S.raised(q, [old], None)
    assert [r["id"] for r in first] == [old.key] and first[0]["at"].startswith("2026-12-08T10")
    cursor = S.parse_cursor(first[0]["at"])
    clock[0] = datetime(2026, 12, 8, 11, tzinfo=timezone.utc)
    late = S.Signal("spend", "2026-09", datetime(2026, 9, 30, tzinfo=timezone.utc), "big", 9, 1, [])
    got = S.raised(q, [old, late], cursor)
    assert [r["id"] for r in got] == [old.key, late.key]       # the tie at the cursor is re-sent, the late one follows
    assert got[1]["at"].startswith("2026-12-08T11")
    assert set(got[1]) == {"id", "kind", "at", "title", "detail", "url"} and "2026-09-30" in got[1]["detail"]
    assert S.raised(q, [], None) == []
