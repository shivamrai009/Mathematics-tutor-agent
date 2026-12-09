import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from mathcheck import check_attempt, parse_line, verify_line  # noqa: E402


def test_parses_handwriting_style():
    for line in ["3(x - 2) = 2x + 5", "x(x-5) = 0", "x² − 5x + 6 = 0", "∴ x = 11", "x = 2, 3",
                 "x = 2 or x = 3", "x = (5 ± √1)/2", "(x-2)(x-3)=0", "= 3x - 6", "x + y = 5; x - y = 1"]:
        parse_line(line)


def test_distribution_error_found():
    r = check_attempt("3(x - 2) = 2x + 5", "solve", ["x"],
                      ["3x - 2 = 2x + 5", "3x - 2x = 5 + 2", "x = 7"])
    assert r.first_error == 0
    assert [s.status for s in r.steps] == ["wrong", "follows", "follows"]


def test_division_by_variable_loses_root():
    r = check_attempt("x^2 = 5x", "solve", ["x"], ["x^2 - 5x = 0", "x^2/x = 5x/x", "x = 5"])
    assert r.first_error == 1
    assert r.steps[0].status == "ok"


def test_correct_quadratic_reaches_final():
    r = check_attempt("x^2 - 5x + 6 = 0", "solve", ["x"], ["(x - 2)(x - 3) = 0", "x = 2 or x = 3"])
    assert r.first_error is None and r.reached_correct_final


def test_missing_root_is_an_error():
    r = check_attempt("x^2 - 5x + 6 = 0", "solve", ["x"], ["(x - 2)(x - 3) = 0", "x = 2"])
    assert r.first_error == 1


def test_sign_error_in_transposition():
    r = check_attempt("2x + 3 = 11", "solve", ["x"], ["2x = 11 + 3", "x = 7"])
    assert r.first_error == 0 and r.steps[1].status == "follows"


def test_linear_system():
    r = check_attempt("x + y = 5 ; x - y = 1", "solve", ["x", "y"], ["2x = 6 ; x - y = 1", "x = 3 ; y = 2"])
    assert r.first_error is None and r.reached_correct_final


def test_simplify_mode():
    r = check_attempt("(x + 2)^2 - x^2", "simplify", [], ["= x^2 + 4 - x^2", "= 4"])
    assert r.first_error == 0 and r.steps[1].status == "follows"


def test_arith_slip():
    r = check_attempt("", "other", [], ["a = 3, d = 4", "a_10 = 3 + 9*4", "3 + 36 = 37"])
    assert r.first_error == 2


def test_verify_line():
    v = verify_line("3(x - 2) = 2x + 5", "solve", ["x"], "3x - 6 = 2x + 5")
    assert v.parsed and v.correct and not v.final
    v = verify_line("3(x - 2) = 2x + 5", "solve", ["x"], "x = 11")
    assert v.correct and v.final
    v = verify_line("3(x - 2) = 2x + 5", "solve", ["x"], "x = 7")
    assert v.parsed and not v.correct


def test_pair_of_equations_single_line_is_checked_at_the_solution():
    r = check_attempt("x + y = 7 ; x - y = 1", "solve", ["x", "y"], ["2y = 8", "y = 4", "x = 3 ; y = 4"])
    assert r.first_error == 0


def test_number_check_with_plus_minus_line():
    from mathcheck import number_check
    nc = number_check("2x^2 - 5x + 3 = 0", "solve", ["x"], ["x = (5 ± sqrt(25 - 24))/2", "x = 3 or x = 2"], 0)
    assert nc and "x = 2" in nc["text"] and "is true" in nc["text"]
