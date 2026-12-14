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
        if "source = 'mail'" in sql:
            return []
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


# --------------------------------------------------------------------------
#  awaiting-reply: mail he has not answered for longer than he normally takes
# --------------------------------------------------------------------------

H = timedelta(hours=1)
T0 = datetime(2026, 11, 1, 9, tzinfo=timezone.utc)
ME = "me@example.org"


def mail(n, ts, sent=False, sender="ann@example.org", refs=(), name="Ann"):
    """Message `m<n>`; `refs` are the numbers of the messages it answers."""
    return S.MailEvent(n, f"m{n}", [f"m{r}" for r in refs], ts, sent, ME if sent else sender, "" if sent else name)


def answered(first, count, sender, latency, start=T0, step=timedelta(days=2)):
    """`count` threads from `sender`, each answered after `latency` (a delay, or a list of one per thread)."""
    out = []
    for i in range(count):
        latency_i = latency[i] if isinstance(latency, list) else latency
        t = start + i * step
        out += [mail(first + 2 * i, t, sender=sender), mail(first + 2 * i + 1, t + latency_i, True, refs=(first + 2 * i,))]
    return out


LATER = T0 + timedelta(days=30)
# His usual answers to Ann: median 3 h, spread 1.5 h, so the line is about 6 h; the slowest was 48 h.
USUAL = [2 * H, 2 * H, 3 * H, 4 * H, 48 * H]
DAY = timedelta(days=1)


def usual(first=10, sender="ann@example.org"):
    return answered(first, len(USUAL), sender, USUAL)


def test_awaiting_reply_fires_when_the_wait_outlasts_his_usual_latency():
    hist = usual()
    got = S.awaiting_reply(hist + [mail(1, LATER - DAY)], LATER)
    assert [(s.kind, s.subject, s.evidence) for s in got] == [("awaiting-reply", "Ann", [1])]
    assert got[0].title == "Ann is waiting for your reply"
    assert got[0].value == 24 and got[0].baseline == 3


def test_awaiting_reply_is_silent_inside_his_normal_wait():
    hist = usual()
    assert S.awaiting_reply(hist + [mail(1, LATER - H)], LATER) == []


def test_his_slow_replies_to_that_sender_set_the_bar_not_everyone_elses():
    slow = answered(10, 3, "ann@example.org", timedelta(days=6))
    fast = answered(30, 6, "bob@example.org", H, start=T0 + timedelta(days=1))
    waiting = mail(1, LATER - DAY)
    assert S.awaiting_reply(slow + fast + [waiting], LATER) == []
    # a sender he has never answered is measured against everyone: there it is overdue
    stranger = mail(2, LATER - DAY, sender="cy@example.org", name="Cy")
    assert [s.subject for s in S.awaiting_reply(slow + fast + [stranger], LATER)] == ["Cy"]


def test_a_sender_with_little_history_falls_back_to_all_senders():
    hist = answered(10, 2, "ann@example.org", 2 * H) + answered(30, len(USUAL), "bob@example.org", USUAL,
                                                                 start=T0 + timedelta(days=1))
    assert len(S.awaiting_reply(hist + [mail(1, LATER - DAY)], LATER)) == 1


def test_an_in_thread_reply_clears_it_even_when_it_answers_a_later_message():
    hist = usual()
    wrote = LATER - DAY
    thread = [mail(1, wrote), mail(2, wrote + H, refs=(1,)),                    # she wrote twice
              mail(3, wrote + 2 * H, sent=True, refs=(1,))]                      # his answer cites the first
    assert S.awaiting_reply(hist + thread, LATER) == []
    # a reply that only cites a message of the thread joins it too
    thread = [mail(1, wrote), mail(2, wrote + H, sent=True, refs=(1,)),
              mail(3, wrote + 5 * H, refs=(2,)), mail(4, wrote + 6 * H, sent=True, refs=(2,))]
    assert S.awaiting_reply(hist + thread, LATER) == []


def test_her_follow_up_after_his_reply_is_waiting_again_from_the_newest_message():
    hist = usual()
    old = LATER - timedelta(days=9)
    thread = [mail(1, old), mail(2, old + H, sent=True, refs=(1,)),
              mail(3, LATER - DAY, refs=(2,))]
    got = S.awaiting_reply(hist + thread, LATER)
    assert [s.evidence for s in got] == [[3]]


def test_fewer_than_three_past_replies_derive_nothing():
    for n in range(3):
        hist = answered(10, n, "ann@example.org", 2 * H)
        assert S.awaiting_reply(hist + [mail(1, LATER - timedelta(days=30))], LATER) == []
    assert S.awaiting_reply([], LATER) == []


def test_mail_from_himself_is_not_a_person_waiting():
    hist = usual()
    assert S.awaiting_reply(hist + [mail(1, LATER - DAY, sender=ME)], LATER) == []


def test_awaiting_reply_is_raised_once_per_thread_as_the_wait_grows():
    hist = usual()
    waiting = [mail(1, LATER - DAY), mail(2, LATER - DAY, sender="ann@example.org")]
    first = S.awaiting_reply(hist + waiting, LATER)
    again = S.awaiting_reply(hist + waiting + answered(50, 2, "bob@example.org", 5 * H), LATER + 6 * H)
    assert len({s.key for s in first}) == 2, "two threads from one sender on one day stay two signals"
    assert {s.key for s in first} == {s.key for s in again}
    q, clock = fake_store()
    stamp = clock[0]
    assert len(S.raised(q, first, None)) == 2
    clock[0] += timedelta(days=2)
    assert S.raised(q, again, stamp + timedelta(seconds=1)) == [], "the next poll raises nothing new"
    assert {r["at"] for r in S.raised(q, again, None)} == {stamp.isoformat()}


def _write(root, folder, name, headers, body="Hello there"):
    d = root / "acct" / folder / "cur"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text("".join(f"{k}: {v}\n" for k, v in headers.items()) + "\n" + body, encoding="utf-8")


def _rows_like_the_event_table(events):
    return [(i, e.source_id, e.ts, e.kind, e.actor, e.payload.get("from_name"), e.payload.get("refs"))
            for i, e in enumerate(events, 1)]


def test_collect_over_a_maildir_with_sent_mail_and_bulk(tmp_path):
    """The whole path: adapter events -> rows -> collect. Bulk is dropped, replies are joined."""
    from chronicle.adapters.mail import MailAdapter
    d = lambda dt: dt.strftime("%a, %d %b %Y %H:%M:%S +0000")
    epoch = lambda dt: int(dt.timestamp())
    for n in range(len(USUAL)):
        t = T0 + timedelta(days=2 * n)
        _write(tmp_path, "INBOX", f"{epoch(t)}.{n}_1.host,U={n}:2,S",
               {"From": "Ann <ann@example.org>", "To": ME, "Subject": f"q{n}", "Message-ID": f"<in{n}@x>", "Date": d(t)})
        t2 = t + USUAL[n]
        _write(tmp_path, "[Gmail]/Sent Mail", f"{epoch(t2)}.{n}_2.host,U={n}:2,S",
               {"From": ME, "To": "Ann <ann@example.org>", "Subject": f"Re: q{n}", "Message-ID": f"<out{n}@x>",
                "In-Reply-To": f"<in{n}@x>", "References": f"<in{n}@x>", "Date": d(t2)})
    wrote = LATER - DAY
    _write(tmp_path, "INBOX", f"{epoch(wrote)}.9_1.host,U=9:2,S",
           {"From": "Ann <ann@example.org>", "To": ME, "Subject": "still there?", "Message-ID": "<open@x>", "Date": d(wrote)})
    for i, extra in enumerate(({"List-Unsubscribe": "<mailto:u@x>"}, {"Precedence": "bulk"}, {"Auto-Submitted": "auto-generated"})):
        t = LATER - timedelta(days=10 + i)
        _write(tmp_path, "INBOX", f"{epoch(t)}.{20 + i}_1.host,U={20 + i}:2,S",
               {"From": "Deals <deals@example.net>", "To": ME, "Subject": "offer", "Message-ID": f"<bulk{i}@x>",
                "Date": d(t), **extra})
    events = list(MailAdapter(tmp_path).fetch(since=datetime(2026, 1, 1, tzinfo=timezone.utc)))
    assert {e.kind for e in events} == {"message", "sent"}
    assert all(e.source_id and "deals" not in e.actor for e in events)

    def q(sql, params=()):
        return _rows_like_the_event_table(events) if "source = 'mail'" in sql else []
    got = [s for s in S.collect(q, LATER) if s.kind == "awaiting-reply"]
    assert [(s.subject, len(s.evidence)) for s in got] == [("Ann", 1)]
    assert got[0].at == wrote


# --------------------------------------------------------------------------
#  dormant: a wait longer than he has ever taken to answer is not an open wait
# --------------------------------------------------------------------------

def test_a_wait_longer_than_his_slowest_answer_raises_nothing():
    assert max(USUAL) == 48 * H
    assert S.awaiting_reply(usual() + [mail(1, LATER - 49 * H)], LATER) == []
    assert S.awaiting_reply(usual() + [mail(1, LATER - 365 * DAY)], LATER) == []


def test_a_wait_between_his_line_and_his_slowest_answer_is_raised():
    for wait in (7 * H, 24 * H, 48 * H):
        got = S.awaiting_reply(usual() + [mail(1, LATER - wait)], LATER)
        assert [s.evidence for s in got] == [[1]], wait
    assert S.awaiting_reply(usual() + [mail(1, LATER - 5 * H)], LATER) == [], "inside his usual wait"


def test_the_slowest_answer_is_taken_from_the_same_pool_as_the_line():
    ann = answered(10, 5, "ann@example.org", [2 * H, 2 * H, 3 * H, 4 * H, 10 * H])
    bob = answered(30, 6, "bob@example.org", [H, H, H, H, H, 20 * DAY], start=T0 + DAY)
    assert S.awaiting_reply(ann + bob + [mail(1, LATER - 15 * H)], LATER) == [], "past the slowest he gave Ann"
    assert [s.evidence for s in S.awaiting_reply(ann + bob + [mail(1, LATER - 8 * H)], LATER)] == [[1]]


def _as_rows(mails):
    return [(m.event_id, m.node, m.ts, "sent" if m.sent else "message", m.sender, m.name, m.refs) for m in mails]


def test_first_poll_over_a_year_of_unanswered_threads_returns_only_the_open_ones():
    """No cursor, and kiwi's first cursor (its own now): `raised` stamps every signal true at that moment,
    so what `collect` finds is exactly what arrives. A year of old unanswered threads must not."""
    first_poll = LATER + 2 * DAY
    backlog = [mail(100 + i, LATER - age, name="Ann")
               for i, age in enumerate([H, 3 * H, 6 * H, 24 * H, 30 * H, 48 * H, 49 * H, 72 * H]
                                       + [d * DAY for d in range(3, 366)])]
    ages = {m.event_id: (LATER - m.ts) for m in backlog}
    rows = _as_rows(usual() + backlog)

    def q(sql, params=()):
        return rows if "source = 'mail'" in sql else []
    found = [s for s in S.collect(q, LATER) if s.kind == "awaiting-reply"]
    assert sorted(ages[s.evidence[0]] for s in found) == [6 * H, 24 * H, 30 * H, 48 * H]
    assert len(backlog) > 360

    store, clock = fake_store()
    for cursor in (None, clock[0]):
        got = S.raised(store, found, cursor)
        assert len(got) == 4 and all(r["title"] == "Ann is waiting for your reply" for r in got)
    # two days on, every one of them has outlasted his slowest answer: nothing is left open, nothing floods back
    assert [s for s in S.collect(q, first_poll) if s.kind == "awaiting-reply"] == []
