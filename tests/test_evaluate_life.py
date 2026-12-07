from chronicle.evaluate_life import Ask, score


def test_chronicle_must_answer_more_than_the_baseline():
    asks = [Ask("a", "q", ["2026-12-04"]), Ask("b", "q", ["father"])]
    res = score(asks, lambda a: "last message 2026-12-04 father", lambda a: "nothing")
    assert (res["chronicle"], res["baseline"], res["pass"]) == (2, 0, True)


def test_a_tie_fails():
    asks = [Ask("a", "q", ["x"])]
    assert not score(asks, lambda a: "x", lambda a: "x")["pass"]


def test_a_question_without_gold_counts_for_nobody():
    res = score([Ask("a", "q")], lambda a: "anything", lambda a: "")
    assert res["chronicle"] == 0 and res["ungolded"] == ["a"] and not res["pass"]


def test_a_dead_probe_is_no_answer_not_a_crash():
    def boom(a):
        raise OSError("down")
    res = score([Ask("a", "q", ["x"])], lambda a: "x", boom)
    assert res["pass"] and "baseline_error" in res["rows"][0]
