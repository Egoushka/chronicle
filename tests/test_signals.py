from datetime import date, datetime, timedelta, timezone

from chronicle import signals as S

NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)


def every(n, count, last):
    return [last - timedelta(days=n * i) for i in range(count)]


def test_contact_gap_fires_past_his_longest_gap_and_not_before():
    last = date(2026, 12, 7) - timedelta(days=40)
    days = every(5, 20, last)                       # talks every 5 days, then stops
    assert S.contact_gap("Олена", days, NOW).kind == "contact_gap"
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
    assert S.coding_gap("wakapi", days, NOW).kind == "coding_gap"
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
        return [(date(2026, 12, 7) - timedelta(days=i),) for i in range(1, 30, 2)]
    kinds = {s.kind for s in S.collect(q, NOW)}
    assert kinds == {"contact_gap", "spend", "sleep"}
