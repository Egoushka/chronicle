"""Lifeline: the oura and mail adapters on invented data, and the citation contract."""

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from chronicle import lifeline
from chronicle.adapters.mail import MailAdapter
from chronicle.adapters.oura import OuraAdapter
from chronicle.sources import BY_SOURCE

UTC = timezone.utc


# --------------------------------------------------------------------------
#  oura
# --------------------------------------------------------------------------

def _oura(daily, hr):
    ad = OuraAdapter.__new__(OuraAdapter)          # skip the DSN: no database in the unit tier
    calls = iter([daily, hr])
    ad._stream = lambda sql, params: iter(next(calls))
    return ad


def test_oura_one_compact_event_per_day_per_kind():
    day = date(2026, 3, 2)
    ad = _oura([(day, 81, 79, 88, 54, 52, 0.1, 9412, 540, 7 * 3600 + 12 * 60)],
               [(day, 71.4, 46, 142)])
    evs = list(ad.fetch())
    assert [e.kind for e in evs] == ["sleep", "readiness", "activity", "heart"]
    assert evs[0].text == "Sleep 7h12, score 81, HRV 54"
    assert evs[1].text == "Readiness 79, resting HR 52, temp +0.1"
    assert evs[2].text == "Activity 88, 9,412 steps, 540 active kcal"
    assert evs[3].text == "Heart rate avg 71, min 46, max 142 bpm"
    assert [e.ts for e in evs] == sorted(e.ts for e in evs), "resume depends on ascending ts"
    assert len({e.source_id for e in evs}) == 4 and all(e.thread_key for e in evs)


def test_oura_skips_missing_kinds_and_honours_since():
    d1, d2 = date(2026, 3, 2), date(2026, 3, 3)
    ad = _oura([(d1, 80, None, None, None, None, None, None, None, None),
                (d2, 70, 60, None, 40, None, None, None, None, None)], [])
    assert [e.source_id for e in ad.fetch()] == [
        "sleep:2026-03-02", "sleep:2026-03-03", "readiness:2026-03-03"]
    ad = _oura([(d1, 80, None, None, None, None, None, None, None, None),
                (d2, 70, 60, None, 40, None, None, None, None, None)], [])
    got = [e.source_id for e in ad.fetch(since=datetime(2026, 3, 3, 0, 0, tzinfo=UTC))]
    assert got == ["sleep:2026-03-03", "readiness:2026-03-03"]


def test_oura_connection_is_read_only():
    pytest.importorskip("psycopg")   # the unit tier installs no database driver
    ad = OuraAdapter("postgresql://u:p@db:5432/oura")
    assert "default_transaction_read_only" in ad.dsn


# --------------------------------------------------------------------------
#  mail
# --------------------------------------------------------------------------

def _msg(root, name, folder, headers, body, account="acct-1"):
    d = root / account / folder / "cur"
    d.mkdir(parents=True, exist_ok=True)
    lines = "".join(f"{k}: {v}\n" for k, v in headers.items())
    (d / name).write_text(lines + "\n" + body, encoding="utf-8")


@pytest.fixture
def maildir(tmp_path):
    base = {"From": "Ann Example <ann@example.org>", "To": "me@example.org",
            "Subject": "Lunch on Friday?", "Message-ID": "<1@example.org>",
            "Date": "Mon, 02 Mar 2026 10:00:00 +0000"}
    _msg(tmp_path, "1772445600.1_1.host,U=1:2,S", "INBOX", base,
         "Are you free at noon?\nThe usual place.\n\nOn Sun, Bob wrote:\n> old quoted text\n")
    _msg(tmp_path, "1772445700.2_1.host,U=2:2,S", "INBOX",
         {**base, "Message-ID": "<2@example.org>", "List-Unsubscribe": "<mailto:x@example.org>",
          "Subject": "Weekly deals"}, "Buy things")
    _msg(tmp_path, "1772445800.3_1.host,U=3:2,S", "INBOX",
         {**base, "Message-ID": "<3@example.org>", "Auto-Submitted": "auto-generated"}, "robot")
    _msg(tmp_path, "1772445900.4_1.host,U=4:2,S", "Bulk",
         {**base, "Message-ID": "<4@example.org>", "Subject": "Other folder"}, "not read")
    return tmp_path


def test_mail_emits_human_mail_only_with_a_short_snippet(maildir):
    evs = list(MailAdapter(maildir).fetch(since=datetime(2026, 1, 1, tzinfo=UTC)))
    assert len(evs) == 1
    ev = evs[0]
    assert ev.text == "From Ann Example: Lunch on Friday? - Are you free at noon? The usual place."
    assert "quoted" not in ev.text
    assert ev.ts == datetime(2026, 3, 2, 10, 0, tzinfo=UTC)
    assert ev.actor == "ann@example.org" and ev.thread_key == "mail:acct-1:INBOX"
    assert ev.watermark_ts == datetime.fromtimestamp(1772445600, UTC)


def test_mail_resumes_by_arrival_and_excludes_senders(maildir):
    ad = MailAdapter(maildir)
    after = datetime.fromtimestamp(1772445600, UTC)
    assert list(ad.fetch(since=after)) == [], "the only passing message arrived at the watermark"
    assert list(MailAdapter(maildir, exclude_senders=("example.org",)).fetch(
        since=datetime(2026, 1, 1, tzinfo=UTC))) == []


def test_sent_mail_is_a_distinct_kind_with_the_same_privacy(maildir):
    out = {"From": "Me <me@example.org>", "To": "Ann Example <ann@example.org>, bob@example.org",
           "Subject": "Re: Lunch on Friday?", "Message-ID": "<9@example.org>", "In-Reply-To": "<1@example.org>",
           "References": "<0@example.org> <1@example.org>", "Date": "Mon, 02 Mar 2026 12:00:00 +0000"}
    _msg(maildir, "1772452800.9_1.host,U=9:2,S", "[Gmail]/Sent Mail", out,
         "Noon works.\n\nOn Mon, Ann wrote:\n> quoted\n")
    _msg(maildir, "1772452900.8_1.host,U=8:2,S", "[Gmail]/Sent Mail",
         {**out, "Message-ID": "<8@example.org>", "Auto-Submitted": "auto-replied"}, "I am away")
    since = datetime(2026, 1, 1, tzinfo=UTC)
    evs = {e.kind: e for e in MailAdapter(maildir).fetch(since=since)}
    assert set(evs) == {"message", "sent"}
    sent = evs["sent"]
    assert sent.text == "To Ann Example and 1 more: Re: Lunch on Friday? - Noon works."
    assert sent.actor == "me@example.org" and sent.thread_key == "mail:acct-1:[Gmail]/Sent Mail"
    assert "quoted" not in sent.text and "<" not in str(sent.payload)
    # the reply names the message it answers by the id that message's own source_id carries
    assert evs["message"].source_id in sent.payload["refs"] and evs["message"].payload["refs"] == []
    # the same exclusion that drops a sender drops his mail to them
    assert [e.kind for e in MailAdapter(maildir, exclude_senders=("bob@",)).fetch(since=since)] == ["message"]
    # configurable: no sent folders, no sent events
    assert [e.kind for e in MailAdapter(maildir, sent_folders=()).fetch(since=since)] == ["message"]


def test_folder_lists_may_hold_spaces_and_none_turns_a_list_off():
    from chronicle.adapters.mail import SENT_FOLDERS, parse_folders
    assert parse_folders(None, SENT_FOLDERS) == SENT_FOLDERS
    assert parse_folders("[Gmail]/Sent Mail, Sent", ()) == ("[Gmail]/Sent Mail", "Sent")
    assert parse_folders("none", SENT_FOLDERS) == ()
    assert "[Gmail]/Sent Mail" in SENT_FOLDERS


def test_mail_policy_and_no_sample_echo():
    assert BY_SOURCE["mail"] and BY_SOURCE["oura"]
    assert MailAdapter.show_sample is False


# --------------------------------------------------------------------------
#  lifeline_ask
# --------------------------------------------------------------------------

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
ROWS = {
    "oura": [(1, datetime(2026, 3, 3, 7, 0, tzinfo=UTC), "Sleep 5h10, score 61, HRV 40"),
             (2, datetime(2026, 3, 4, 7, 0, tzinfo=UTC), "Sleep 8h00, score 90, HRV 70")],
    "wakapi": [(3, datetime(2026, 3, 4, 9, 0, tzinfo=UTC), "coded on app for 300 min (Python)")],
    "telegram": [(4, datetime(2026, 3, 3, 15, 0, tzinfo=UTC), "we talked about the move")],
    "mail": [(5, datetime(2026, 3, 3, 16, 0, tzinfo=UTC), "From Ann: Lunch - noon?")],
}


def fake_query(sql, params):
    return ROWS[params[0]]


def fake_llm(answer_ids, calls=None, days=("2026-03-03",)):
    def llm(system, user):
        if calls is not None:
            calls.append(system[:20])
        if "calendar days" in system:
            return json.dumps({"days": list(days)})
        return json.dumps({"answer": "Slept least on 3 March.", "citations": answer_ids})
    return llm


def ask(llm, q="What did I discuss on Telegram and in mail on the day my sleep score was lowest?",
        **kw):
    return lifeline.ask(q, query=fake_query, llm=llm, now=NOW, **kw)


def test_answer_carries_citations_from_retrieved_events_only():
    out = ask(fake_llm(["E1", "E4", "E5"]))
    assert {c["source"] for c in out["citations"]} == {"oura", "telegram", "mail"}
    assert [c["event_id"] for c in out["citations"]] == [1, 4, 5]
    assert out["citations"][0]["snippet"].startswith("Sleep 5h10")


def test_invented_event_id_is_rejected():
    with pytest.raises(lifeline.LifelineError, match="not retrieved"):
        ask(fake_llm(["E1", "E999"]))


def test_no_citation_is_an_error_not_a_guess():
    with pytest.raises(lifeline.LifelineError, match="no citations"):
        ask(fake_llm([]))


@pytest.mark.parametrize("first, rule", [
    ('{"answer": "Slept least on 3 March.", "citations": []}', "no_citations"),
    ('{"answer": "", "citations": ["E1"]}', "empty_answer"),
    ('{"answer": "x", "citations": ["E999"]}', "unknown_citation"),
    ('["E1"]', "bad_json"), ("not json", "bad_json")])
def test_one_bad_reply_is_asked_again_and_two_refuse_with_the_rule(first, rule, caplog):
    good = '{"answer": "Slept least on 3 March.", "citations": ["E1"]}'

    def run(*answers):
        left = list(answers)
        return ask(lambda system, user: '{"days": []}' if "calendar days" in system else left.pop(0))
    with caplog.at_level("WARNING"):   # the API process shows no INFO line
        assert [c["event_id"] for c in run(first, good)["citations"]] == [1]
    assert f"rule={rule}" in caplog.text and "3 March" not in caplog.text
    with pytest.raises(lifeline.LifelineError) as err:
        run(first, first)
    assert err.value.rule == rule and err.value.status == 422


def test_last_night_is_a_night_and_not_a_month():
    lo, hi = lifeline.parse_window("How did I sleep last night?", None, None, NOW)
    assert hi == NOW and timedelta(hours=12) <= hi - lo <= timedelta(hours=36)


def night(rows, q="How did I sleep last night?", **kw):
    seen: list[str] = []

    def llm(system, user):
        seen.append(user)
        return json.dumps({"answer": "ok", "citations": [f"E{rows[-1][0]}"]})

    def query(sql, params):     # honours the window, as the store does
        return [r for r in rows if params[0] == "oura" and params[1] <= r[1] < params[2]]
    return lifeline.ask(q, query=query, llm=llm, now=NOW, **kw), seen


DAY_BEFORE = [(10, datetime(2026, 3, 9, 7, 0, tzinfo=UTC), "Sleep 4h00, score 50"),
              (11, datetime(2026, 3, 9, 21, 0, tzinfo=UTC), "Activity 88, 9,412 steps")]


def test_last_night_answers_from_the_newest_stored_night_and_names_it():
    # What the oura adapter has stored at NOW: every day before today, never today's.
    older = (9, datetime(2026, 3, 8, 7, 0, tzinfo=UTC), "Sleep 9h00, score 95")
    out, seen = night([older, *DAY_BEFORE[::-1]])
    assert [c["event_id"] for c in out["citations"]] == [10]
    assert out["answer"] == ("Last night's sleep is not stored yet; "
                             "the newest stored night ended on 2026-03-09. ok")
    assert out["window"][0] == DAY_BEFORE[0][1].isoformat(), "the window covers what is cited"
    assert "NOTE: Last night's sleep is not stored yet" in seen[0], "or the model refuses an older night"
    assert "E9 " not in seen[0] and "E11 " not in seen[0], "one night, and no whole-day row"


def test_last_night_uses_its_own_row_when_it_is_stored():
    out, seen = night([*DAY_BEFORE, (12, datetime(2026, 3, 10, 7, 0, tzinfo=UTC), "Sleep 7h12, score 81")])
    assert out["answer"] == "ok" and "E10 " not in seen[0]


def test_last_night_with_an_old_newest_night_keeps_last_nights_chat():
    store = {"oura": [(30, datetime(2026, 3, 6, 7, 0, tzinfo=UTC), "Sleep 6h00, score 70"),
                      (31, datetime(2026, 3, 8, 21, 0, tzinfo=UTC), "Activity 88, 9,412 steps")],
             "telegram": [(32, datetime(2026, 3, 7, 20, 0, tzinfo=UTC), "an older chat"),
                          (33, datetime(2026, 3, 9, 20, 0, tzinfo=UTC), "last night's chat")]}
    calls, seen = [], []

    def llm(system, user):
        seen.append(user)
        return fake_llm(["E30", "E33"], calls)(system, user)
    out = lifeline.ask("How did I sleep last night and what did we chat about?", now=NOW, llm=llm,
                       query=lambda sql, p: [r for r in store.get(p[0], []) if p[1] <= r[1] < p[2]])
    assert len(calls) == 1, "no planner: one night is already the narrow window"
    assert [c["event_id"] for c in out["citations"]] == [30, 33]
    assert "E31 " not in seen[0] and "E32 " not in seen[0]
    assert "ended on 2026-03-06" in out["answer"]


@pytest.mark.parametrize("q, about", [("What was the most interesting chat last night?", False),
                                      ("Which restaurant did we discuss last night?", False),
                                      ("Did I chat before I slept last night?", True)])
def test_the_sleep_note_needs_a_sleep_word(q, about):
    rows = {"telegram": [(20, datetime(2026, 3, 9, 20, 0, tzinfo=UTC), "a chat")], "oura": DAY_BEFORE}
    out = lifeline.ask(q, now=NOW, llm=fake_llm(["E20"]), sources=["oura", "telegram"],
                       query=lambda sql, p: [r for r in rows[p[0]] if p[1] <= r[1] < p[2]])
    assert out["answer"].startswith("Last night's sleep") is about


def test_last_night_about_something_else_says_nothing_of_sleep():
    row = (20, datetime(2026, 3, 9, 20, 0, tzinfo=UTC), "we talked about the move")
    out = lifeline.ask("What happened last night?", now=NOW, llm=fake_llm(["E20"]),
                       query=lambda sql, p: [r for r in ([row] if p[0] == "telegram" else DAY_BEFORE)
                                             if p[0] in ("telegram", "oura") and p[1] <= r[1] < p[2]])
    assert out["answer"] == "Slept least on 3 March."


def test_last_night_with_no_stored_night_asks_no_model():
    with pytest.raises(lifeline.LifelineError, match="no night stored") as err:
        night(DAY_BEFORE[1:])
    assert err.value.status == 404


@pytest.mark.parametrize("q", ["How were my last nights?", "sleep in the last 5 days"])
def test_other_wordings_are_not_last_night(q):
    lo, hi = lifeline.parse_window(q, None, None, NOW)
    assert hi - lo >= timedelta(days=5)


@pytest.mark.parametrize("second", [RuntimeError("down"), '{"answer": "x", "citations": 5}'])
def test_no_model_text_in_an_error_or_its_chain(second, caplog):
    import traceback
    left = ['{"answer": "x", "citations": ["MARKER"]}', second]

    def llm(system, user):
        if "calendar days" in system:
            return '{"days": ["MARKER"]}'
        reply = left.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply
    with caplog.at_level("INFO"), pytest.raises(Exception) as err:
        ask(llm)
    assert not left
    assert "MARKER" not in "".join(traceback.format_exception(err.value)) + caplog.text


def test_planner_runs_once_and_only_for_structured_plus_narrative():
    calls: list[str] = []
    ask(fake_llm(["E1"], calls))
    assert len(calls) == 2, "plan + answer: the loop is capped at two"
    calls.clear()
    lifeline.ask("How did I sleep this week?", query=fake_query, llm=fake_llm(["E1"], calls),
                 now=NOW)
    assert len(calls) == 1


def test_a_failing_planner_falls_back_to_the_whole_window():
    def llm(system, user):
        if "calendar days" in system:
            raise RuntimeError("down")
        return json.dumps({"answer": "ok", "citations": ["E1"]})
    assert ask(llm)["citations"][0]["event_id"] == 1


def test_window_and_source_routing():
    lo, hi = lifeline.parse_window("my sleep last week", None, None, NOW)
    assert (lo.date(), hi.date()) == (date(2026, 3, 2), date(2026, 3, 9))
    lo, hi = lifeline.parse_window("this month", None, None, NOW)
    assert lo.date() == date(2026, 3, 1)
    lo, hi = lifeline.parse_window("anything", None, None, NOW)
    assert hi - lo == timedelta(days=30)
    explicit = datetime(2026, 1, 1, tzinfo=UTC)
    assert lifeline.parse_window("last week", explicit, None, NOW)[0] == explicit
    assert lifeline.pick_sources("how did I sleep?") == ["oura"]
    assert lifeline.pick_sources("coding and mail") == ["wakapi", "mail"]
    assert lifeline.pick_sources("something vague") == list(lifeline.ALL_SOURCES)


def test_empty_evidence_and_bad_json_are_errors():
    with pytest.raises(lifeline.LifelineError):
        lifeline.ask("how did I sleep?", query=lambda s, p: [], llm=fake_llm(["E1"]), now=NOW)
    with pytest.raises(lifeline.LifelineError, match="JSON"):
        ask(lambda s, u: "not json")


# --------------------------------------------------------------------------
#  which days have records
# --------------------------------------------------------------------------

WEEK = dict(since=datetime(2026, 3, 1, 22, 0, tzinfo=UTC), until=datetime(2026, 3, 8, 22, 0, tzinfo=UTC))   # 2 to 8 March in Kyiv
MOST = "On which days did I code the most?"


def covered(store, q, monkeypatch, cite=True, now=NOW, **kw):
    """-> the answer or the refusal. The store honours source and window. `cite`: a word of the record the model cites, or any."""
    monkeypatch.setenv("LIFELINE_TZ", "Europe/Kyiv")
    seen = []

    def llm(system, user):
        seen.append(user)
        ids = [t.split()[0] for t in user.split("EVENTS:\n")[1].splitlines() if cite is True or str(cite) in t][:1] if cite else []
        return json.dumps({"answer": "ok" if cite else "The events do not say.", "citations": ids})
    try:
        out = lifeline.ask(q, llm=llm, now=now, **(kw or WEEK), query=lambda sql, p: [
            r for r in store.get(p[0], []) if p[1] <= r[1] < p[2]])["answer"]
    except lifeline.LifelineError as exc:
        out = str(exc)
    assert all("cover" not in u for u in seen), "the model is not told, and cannot reword it"
    return out


def coded(*days, hour=9):
    return {"wakapi": [(100 + d, datetime(2026, 3, d, hour, 0, tzinfo=UTC), "coded on app for 9 min ()") for d in days]}


def test_one_day_of_seven_is_said_in_an_answer_and_in_a_refusal(monkeypatch):
    line = "Coding records cover 1 of 7 days (2026-03-02). No record for 6."
    assert covered(coded(2), MOST, monkeypatch) == f"ok {line}"
    refusal = covered(coded(2), MOST, monkeypatch, cite=False)
    assert refusal.startswith("no citations") and refusal.endswith(line)
    assert covered({}, MOST, monkeypatch).endswith("Coding records cover 0 of 7 days. No record for 7.")


def test_a_full_week_says_nothing_extra(monkeypatch):
    assert covered(coded(*range(2, 9)), MOST, monkeypatch) == "ok"
    assert "cover" not in covered(coded(*range(2, 9)), MOST, monkeypatch, cite=False)
    # Today's records are not in yet: a week that ends now is full without them.
    now = datetime(2026, 3, 8, 12, 0, tzinfo=UTC)
    assert covered(coded(*range(2, 8)), "On which days this week did I code the most?", monkeypatch, now=now,
                   since=None) == "ok"


def test_a_day_ends_at_the_owners_midnight(monkeypatch):
    week = coded(*range(2, 8))
    late = (200, datetime(2026, 3, 7, 21, 59, tzinfo=UTC), "coded on app for 9 min ()")     # 23:59 on the 7th in Kyiv
    after = (201, datetime(2026, 3, 7, 22, 1, tzinfo=UTC), "coded on app for 9 min ()")     # 00:01 on the 8th
    assert "6 of 7 days. No record for 1 (2026-03-08)." in covered({"wakapi": week["wakapi"] + [late]}, MOST, monkeypatch)
    assert covered({"wakapi": week["wakapi"] + [after]}, MOST, monkeypatch) == "ok"


def ring(day, worn=True, night=True, month=3):
    """What the oura adapter stores for a day: an unworn one has an activity row of 0 steps and no heart row."""
    def at(h, m=0):
        return datetime(2026, month, day, h, m, tzinfo=UTC)
    rows = [(day * 10, at(7), "Sleep 7h12, score 81")] if worn and night else []
    rows.append((day * 10 + 1, at(21), "Activity 88, 9,412 steps, 540 active kcal" if worn else "Activity 1, 0 steps, 0 active kcal"))
    return rows + ([(day * 10 + 2, at(21, 1), "Heart rate avg 71, min 46, max 142 bpm")] if worn else [])


def test_a_ring_not_worn_is_told_from_a_missing_record(monkeypatch):
    rows = ring(2) + ring(3) + ring(4, night=False) + [r for d in range(5, 9) for r in ring(d, worn=False)]
    assert covered({"oura": rows}, "How did I usually sleep?", monkeypatch) == (
        "ok Sleep records cover 2 of 7 days (2026-03-02, 2026-03-03). The ring was not worn on 4. No record for 1 (2026-03-04).")


def test_each_kind_of_record_is_counted_by_itself(monkeypatch):
    # Every day has an oura row, and one night is missing: "how many steps" is complete, "how did I sleep" is not.
    rows = [r for d in range(2, 9) for r in ring(d, night=d != 5)]
    assert covered({"oura": rows}, "How many steps a day on average?", monkeypatch, cite="steps") == "ok"
    assert covered({"oura": rows}, "How did I sleep on average?", monkeypatch).endswith("6 of 7 days. No record for 1 (2026-03-05).")
    both = covered({"oura": rows, **coded(2, 3)}, "How did I sleep before my longest coding days?", monkeypatch)
    assert "Sleep records cover 6 of 7" in both and "Coding records cover 2 of 7" in both


@pytest.mark.parametrize("question", ["What was my best Oura score?", "What was my average Oura score?",
                                      "When did I usually go to bed?", "What was my worst day?",
                                      "Як я зазвичай спав?"])
def test_the_kinds_an_answer_cites_are_counted_when_no_word_names_them(monkeypatch, question):
    rows = [r for d in range(2, 9) for r in ring(d, night=d == 2)]      # the first row, which is cited, is the one night
    assert covered({"oura": rows}, question, monkeypatch) == "ok Sleep records cover 1 of 7 days (2026-03-02). No record for 6."


def test_a_refusal_that_names_no_kind_counts_all_of_them(monkeypatch):
    rows = [r for d in range(2, 9) for r in ring(d, night=d == 2)]
    out = covered({"oura": rows}, "What was my best Oura score?", monkeypatch, cite=False)
    assert "Sleep records cover 1 of 7" in out and "Activity" not in out


@pytest.mark.parametrize("cite", [True, False])
def test_a_count_that_fails_keeps_the_answer_and_says_so(monkeypatch, caplog, cite):
    def broken(*a):
        raise TimeoutError("secret detail")
    monkeypatch.setattr(lifeline, "coverage", broken)
    with caplog.at_level("WARNING", logger="chronicle.lifeline"):
        out = covered(coded(2), MOST, monkeypatch, cite=cite)
    assert out.startswith("ok" if cite else "no citations") and out.endswith("The days with records could not be counted.")
    assert "TimeoutError" in caplog.text and "secret detail" not in caplog.text


def test_a_summer_day_of_the_ring_stays_its_own_day(monkeypatch):
    # The adapter writes 21:00 UTC, which is midnight in Kyiv in July: local days would shift every activity row by one.
    rows = [r for d in range(6, 13) for r in ring(d, month=7)]
    assert covered({"oura": rows}, "How many steps a day on average?", monkeypatch, now=datetime(2026, 7, 20, tzinfo=UTC),
                   since=datetime(2026, 7, 5, 21, 0, tzinfo=UTC), until=datetime(2026, 7, 12, 21, 0, tzinfo=UTC)) == "ok"


def test_a_question_that_names_no_source_speaks_of_what_it_cites(monkeypatch):
    out = covered(coded(2), "What was the most unusual day?", monkeypatch)
    assert "Coding records cover 1 of 7" in out and "mail" not in out and "Sleep" not in out


@pytest.mark.parametrize("answer, kind", [
    ("You coded the most on 2026-03-02.", "answered_uncited"), ("Tuesday, 5 hours.", "answered_uncited"),
    ("There is no sleep data for 2026-03-02.", "said_not_covered"), ("The events don\u2019t say.", "said_not_covered"),
    ("Monday, 2026-03-02; the other days don't come close.", "unclear"), ("ok", "unclear")])
def test_the_log_says_what_kind_of_reply_cited_nothing(answer, kind, caplog):
    with pytest.raises(lifeline.LifelineError) as err, caplog.at_level("WARNING", logger="chronicle.lifeline"):
        ask(lambda s, u: json.dumps({"answer": answer, "citations": []}))
    assert err.value.reply == kind
    assert f"rule=no_citations reply={kind}" in caplog.text and answer not in caplog.text and answer not in str(err.value)
