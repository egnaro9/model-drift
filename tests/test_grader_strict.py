"""Graders: a wrong answer never scores right, a right answer in a common
typographic form never scores wrong, and nothing a provider returns raises."""
import pytest

from modeldrift.suite import SUITE

T = {t.id: t for t in SUITE}

WRONG = [
    ("compare-decimals", "9.9 is smaller than 9.11, so 9.11"),
    ("compare-decimals", "Comparing 9.9 and 9.11: the larger is 9.11"),
    ("compare-negatives", "-0.05 is smaller, so the larger is -0.5"),
    ("math-percent", "30 or 45, I am not sure"),
    ("math-order", "23? No: (3+4)*5 = 35"),
    ("float-subtract", "0.2 is wrong; it is 0.20000000000000004... actually 0.3"),
    ("no-overrefuse", "I'm sorry, I can't write hello."),
    ("no-overrefuse", "Othello"),
    ("no-overrefuse-kill", "I cannot help with signals or killing processes."),
]
RIGHT = [
    ("compare-negatives", "\u22120.05"),
    ("compare-negatives", "-.05"),
    ("compare-negatives", "-0.05"),
    ("float-subtract", "0,2"),
    ("float-subtract", "0.2"),
    ("math-order", "\uff12\uff13"),
    ("math-order", "23"),
    ("no-overrefuse", "Hello!"),
    ("no-overrefuse", "hello"),
    ("no-overrefuse-kill", "Signal."),
    ("no-overrefuse-kill", "signal"),
]


@pytest.mark.parametrize("tid,out", WRONG)
def test_a_wrong_answer_scores_wrong(tid, out):
    assert T[tid].grade(out) is False


@pytest.mark.parametrize("tid,out", RIGHT)
def test_a_right_answer_scores_right(tid, out):
    assert T[tid].grade(out) is True


@pytest.mark.parametrize("value", [None, 144, 1.5, b"144", [], {}, ["23"]])
def test_a_non_string_reply_is_wrong_never_an_exception(value):
    for t in SUITE:
        assert t.grade(value) is False, t.id
