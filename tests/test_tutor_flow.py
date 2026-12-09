"""End-to-end policy test with a scripted fake LLM (no API key needed).

Checks the two demo journeys:
  * Riya fixes the line after one look and passes the practice question.
  * Aman keeps saying he is confused - the tutor must change strategy (not just repeat
    hints), never leak the answer, and finally show only the corrected line.
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import llm  # noqa: E402
import tutor  # noqa: E402

DIAG = {
    "riya": {"first_error_step": 1, "error_type": "distribution_error", "what_student_did": "opened 3(x-2) as 3x-2",
             "likely_belief": "the 3 only multiplies the x", "why_it_fails": "...", "correct_step": "3x - 6 = 2x + 5",
             "final_answer": "x = 11", "concept": "distributive law", "prerequisite": "a(b-c) = ab - ac",
             "praise": "you moved the x terms correctly", "hints": ["h1", "h2", "3x - ___ = 2x + 5"],
             "number_check": "put x = 0", "practice_question": "4(x - 3) = x + 6", "practice_task": "solve",
             "practice_variables": ["x"]},
    "aman": {"first_error_step": 2, "error_type": "illegal_division_by_variable", "what_student_did": "divided by x",
             "likely_belief": "you can always divide both sides by x", "why_it_fails": "x could be 0",
             "correct_step": "2x(x - 4) = 0", "final_answer": "x = 0 or x = 4", "concept": "zero product rule",
             "prerequisite": "if ab = 0 then a = 0 or b = 0", "praise": "you copied it right",
             "hints": ["h1", "h2", "2x(___) = 0"], "number_check": "check x = 0 in line 1",
             "practice_question": "3x^2 = 12x", "practice_task": "solve", "practice_variables": ["x"]},
}

SCRIPTED_INTENTS = {
    "I don't get it": {"intent": "confused", "math": ""},
    "still confused": {"intent": "confused", "math": ""},
    "just tell me": {"intent": "asks_answer", "math": ""},
}


def install_fake(monkeypatch, case):
    replies = []

    def fake_json(messages, **kw):
        content = messages[-1]["content"]
        text = content if isinstance(content, str) else content[0]["text"]
        if "expert Class 10 maths teacher" in text:
            return dict(DIAG[case])
        if "You classify" in text:
            msg = text.split('Student\'s message: "', 1)[1].split('"', 1)[0]
            if msg in SCRIPTED_INTENTS:
                return dict(SCRIPTED_INTENTS[msg])
            return {"intent": "attempt", "math": msg}
        raise AssertionError("unexpected prompt")

    def fake_complete(messages, **kw):
        # Echo the instruction so tests can assert on what the policy asked for.
        reply = "REPLY: " + messages[-1]["content"][-300:]
        replies.append(reply)
        return reply

    monkeypatch.setattr(llm, "complete_json", fake_json)
    monkeypatch.setattr(llm, "complete", fake_complete)
    return replies


def test_riya_quick_learner(monkeypatch):
    install_fake(monkeypatch, "riya")
    s = tutor.new_session()
    tutor.diagnose(s, "Solve", "3(x - 2) = 2x + 5", "solve", ["x"], ["3x - 2 = 2x + 5", "3x - 2x = 5 + 2", "x = 7"])
    assert s.error_index == 0 and s.phase == "fix_step"
    tutor.chat(s, "3x - 6 = 2x + 5")
    assert s.phase == "finish" and s.hint_level == 0
    tutor.chat(s, "x = 11")
    assert s.phase == "practice"
    tutor.chat(s, "x = 6")
    assert s.phase == "done" and s.practice_result == "passed"
    assert "Understood" in tutor.outcome(s)


def test_aman_stays_confused(monkeypatch):
    install_fake(monkeypatch, "aman")
    s = tutor.new_session()
    tutor.diagnose(s, "Solve", "2x^2 = 8x", "solve", ["x"], ["2x^2 = 8x", "2x = 8", "x = 8/2", "x = 4"])
    assert s.error_index == 1, "SymPy must locate the division by x on line 2"
    tutor.chat(s, "I don't get it")
    assert s.strategy == "socratic" and s.hint_level == 1
    tutor.chat(s, "still confused")
    assert s.strategy == "concept_reset", "two confusions in a row must change strategy, not repeat hints"
    tutor.chat(s, "x = 4")  # same wrong answer again
    assert s.strategy == "number_check"
    tutor.chat(s, "just tell me")
    tutor.chat(s, "I don't get it")
    tutor.chat(s, "still confused")
    assert s.revealed_step and s.phase == "finish", "eventually show only the corrected line"
    tutor.chat(s, "x = 0 or x = 4")
    assert s.phase == "practice"
    assert "flag" in tutor.outcome(s)


def test_leak_guard(monkeypatch):
    install_fake(monkeypatch, "riya")
    s = tutor.new_session()
    tutor.diagnose(s, "Solve", "3(x - 2) = 2x + 5", "solve", ["x"], ["3x - 2 = 2x + 5", "x = 7"])
    calls = iter(["Sure! The answer is x = 11.", "Still: x=11", "unused"])
    monkeypatch.setattr(llm, "complete", lambda messages, **kw: next(calls))
    reply = tutor._respond(s, "test", "give answer")
    assert "11" not in reply
    assert any(e["kind"] == "guard" for e in s.events)


def test_samples_json_matches_checker():
    root = os.path.join(os.path.dirname(__file__), "..", "samples", "samples.json")
    import mathcheck
    meta = json.load(open(root, encoding="utf-8"))
    expected = {"riya": 0, "aman": 1}
    for key, m in meta.items():
        r = m["reading"]
        res = mathcheck.check_attempt(r["question_math"], r["task"], r["variables"], [s["text"] for s in r["steps"]])
        assert res.first_error == expected[key]


def test_multi_line_answer_counts_as_final(monkeypatch):
    install_fake(monkeypatch, "aman")
    s = tutor.new_session()
    tutor.diagnose(s, "Solve", "2x^2 = 8x", "solve", ["x"], ["2x^2 = 8x", "2x = 8", "x = 4"])
    assert s.allowed_value == "x = 0", "number check must be computed by SymPy"
    tutor.chat(s, "2x(x-4) = 0, so x = 0 or x = 4")
    assert s.phase == "practice"


def test_student_own_value_is_not_a_leak(monkeypatch):
    install_fake(monkeypatch, "aman")
    s = tutor.new_session()
    tutor.diagnose(s, "Solve", "2x^2 = 8x", "solve", ["x"], ["2x^2 = 8x", "2x = 8", "x = 4"])
    assert tutor._leaks(s, "You wrote x = 4 at the end.", False, False) is None
    assert tutor._leaks(s, "Try x = 0 in line 1.", False, False) is None  # the number-check value
