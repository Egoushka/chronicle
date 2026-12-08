from datetime import datetime, timezone

from chronicle.contact import Candidate, matching_threads, names_match, newest


def test_every_script_spelling_is_one_person():
    for spelling in ("Егор", "Єгор", "Yehor", "Egor"):
        assert names_match(spelling, "Егор Иванов")


def test_other_people_do_not_match():
    assert not names_match("Олена", "Егор Иванов")
    assert not names_match("", "Егор")


def test_every_word_of_the_query_must_match():
    assert names_match("Egor Ivanov", "Єгор Іванов")
    assert not names_match("Egor Petrov", "Єгор Іванов")


def test_threads_come_from_titles_senders_and_aliases():
    cands = [Candidate("telegram:1", ["Єгор Іванов", None]),
             Candidate("telegram:2", ["Олена", "Yehor"]),
             Candidate("telegram:3", ["Олена"])]
    assert matching_threads("Егор", cands) == ["telegram:1", "telegram:2"]


def test_last_contact_is_the_newest_not_the_best_ranked():
    # Rows arrive in relevance order, best first: the on-topic one is oldest.
    ranked = [(datetime(2025, 1, 1, tzinfo=timezone.utc), "t", "the perfect answer"),
              (datetime(2026, 12, 1, tzinfo=timezone.utc), "t", "ок"),
              (datetime(2026, 3, 1, tzinfo=timezone.utc), "t", "ага")]
    assert newest(ranked)[2] == "ок"
    assert newest([]) is None
