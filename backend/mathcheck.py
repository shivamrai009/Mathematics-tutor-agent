"""Deterministic maths checking with SymPy.

The LLM reads handwriting and talks to the student, but it never decides on its
own whether a line of algebra is right. This module does that:

* For "solve" problems, every line the student writes must have the same
  solution set as the original equation. The first line whose solution set
  differs is the line where the thinking broke. (Dividing by x, dropping a
  sign, distributing to one term only... all change the solution set.)
* For "simplify"/"evaluate" problems, every line must be an expression equal
  to the original one.
* For anything else, we still catch pure arithmetic slips like 3 + 9*4 = 37.

Lines after the first error are also checked against the previous line, so the
tutor can say "only one line broke - everything after it was good algebra".
"""

from __future__ import annotations

import concurrent.futures
import random
import re
import string
from dataclasses import dataclass, field

import sympy as sp
from sympy.parsing.sympy_parser import (
    convert_xor,
    implicit_multiplication_application,
    parse_expr,
    standard_transformations,
)

TRANSFORMS = standard_transformations + (implicit_multiplication_application, convert_xor)

# Every single letter is a plain symbol, so a student's "e", "i", "E", "S" or "N"
# never turns into a SymPy constant or class.
LOCAL_DICT = {c: sp.Symbol(c) for c in string.ascii_letters}
LOCAL_DICT.update({"sqrt": sp.sqrt, "pi": sp.pi})

_REPLACEMENTS = {
    "−": "-", "–": "-", "—": "-", "×": "*", "·": "*", "∙": "*", "÷": "/",
    "²": "^2", "³": "^3", "⁴": "^4", "π": "pi", " ": " ", "：": ":",
    "{": "(", "}": ")", "[": "(", "]": ")",
}

SOLVE_TIMEOUT_S = 6


class ParseError(ValueError):
    pass


# --------------------------------------------------------------------------- parsing

def _prep(text: str) -> str:
    t = (text or "").strip()
    for a, b in _REPLACEMENTS.items():
        t = t.replace(a, b)
    # Leading connectives students write: "=> x = 3", "∴ x = 3", "so x = 3"
    t = re.sub(r"^\s*(?:∴|=>|⇒|->|→|therefore|hence|thus|so)\s*[:,]?\s*", "", t, flags=re.I)
    t = re.sub(r"^\s*(?:ans(?:wer)?|step\s*\d+)\s*[:.)\-]\s*", "", t, flags=re.I)
    t = re.sub(r"√\s*\(", "sqrt(", t)
    t = re.sub(r"√\s*([0-9.]+|[a-zA-Z])", r"sqrt(\1)", t)
    t = t.replace("==", "=")
    return t.strip().rstrip(".").strip()


def parse_expr_safe(s: str) -> sp.Expr:
    s = s.strip()
    if not s:
        raise ParseError("empty expression")
    if re.search(r"[<>≤≥≠]", s):
        raise ParseError("inequalities are not supported")
    try:
        expr = parse_expr(s, local_dict=LOCAL_DICT, transformations=TRANSFORMS, evaluate=True)
    except Exception as exc:  # SymPy raises many exception types on bad input
        raise ParseError(f"could not parse {s!r}: {exc}") from exc
    if not isinstance(expr, sp.Expr):
        raise ParseError(f"{s!r} is not an expression")
    return expr


def _expand_plus_minus(t: str) -> list[str]:
    if "±" not in t:
        return [t]
    i = t.index("±")
    return _expand_plus_minus(t[:i] + "+" + t[i + 1:]) + _expand_plus_minus(t[:i] + "-" + t[i + 1:])


def _split_alternatives(t: str) -> list[str]:
    alts = [a for a in re.split(r"\s*(?:\bor\b|\|)\s*", t, flags=re.I) if a.strip()]
    out: list[str] = []
    for a in alts:
        if "," in a:
            parts = [p.strip() for p in a.split(",") if p.strip()]
            m = re.match(r"^([a-zA-Z](?:_\w+)?)\s*=", parts[0])
            if all("=" in p for p in parts):
                out.extend(parts)  # "x = 2, x = 3"
                continue
            if m and all("=" not in p for p in parts[1:]):
                var = m.group(1)
                out.append(parts[0])
                out.extend(f"{var} = {p}" for p in parts[1:])  # "x = 2, 3"
                continue
            raise ParseError("could not understand the commas in this line")
        out.append(a)
    return out


@dataclass
class Parsed:
    """alternatives (OR) -> conjunction (AND) -> chain of equal sides (a = b = c)."""
    alts: list[list[list[sp.Expr]]]
    continuation: bool = False  # line started with "=", i.e. continues an expression chain

    @property
    def all_sides(self) -> list[sp.Expr]:
        return [side for conj in self.alts for chain in conj for side in chain]

    @property
    def has_equation(self) -> bool:
        return any(len(chain) > 1 for conj in self.alts for chain in conj)


def parse_line(text: str) -> Parsed:
    t = _prep(text)
    if not t:
        raise ParseError("empty line")
    continuation = t.startswith("=")
    if continuation:
        t = t.lstrip("=").strip()
    alts: list[list[list[sp.Expr]]] = []
    for variant in _expand_plus_minus(t):
        for alt in _split_alternatives(variant):
            conj = []
            for part in re.split(r"\s*(?:;|\band\b|&)\s*", alt, flags=re.I):
                if not part.strip():
                    continue
                sides = [s for s in part.split("=")]
                if any(not s.strip() for s in sides):
                    raise ParseError("an equals sign is missing a side")
                conj.append([parse_expr_safe(s) for s in sides])
            if conj:
                alts.append(conj)
    if not alts:
        raise ParseError("nothing to parse")
    return Parsed(alts=alts, continuation=continuation)


# --------------------------------------------------------------------------- solving

def _key(values: list[sp.Expr]) -> tuple | None:
    out = []
    for v in values:
        c = complex(sp.N(v, 15))
        if abs(c.imag) > 1e-9:
            return None  # complex root: Class 10 works over the reals
        out.append(round(c.real, 9) + 0.0)
    return tuple(out)


def _solve_conj(conj: list[list[sp.Expr]], variables: list[sp.Symbol]) -> set[tuple] | None:
    """Real solution set of one AND-group, or None if it can't be checked."""
    eqs = []
    for chain in conj:
        if len(chain) < 2:
            return None  # a bare expression in a solve problem: we don't guess "= 0"
        eqs.extend(sp.together(a - b) for a, b in zip(chain, chain[1:]))
    live = []
    for e in eqs:
        if e.free_symbols:
            live.append(e)
        elif sp.simplify(e) != 0:
            return set()  # contradiction, e.g. 0 = 5: no solutions
    if not live:
        return None  # identity like 0 = 0: infinitely many solutions
    free = set().union(*(e.free_symbols for e in live))
    if not free <= set(variables):
        return None
    if len(variables) == 1 and len(live) == 1:
        sol = sp.solveset(live[0], variables[0], domain=sp.S.Reals)
        if not isinstance(sol, sp.FiniteSet):
            return None
        keys = {_key([s]) for s in sol}
        keys.discard(None)
        return keys
    sols = sp.solve(live, variables, dict=True)
    keys = set()
    for s in sols:
        if set(s) != set(variables) or any(s[v].free_symbols for v in variables):
            return None  # under-determined / parametric
        k = _key([s[v] for v in variables])
        if k is not None:
            keys.add(k)
    return keys


def solution_set(parsed: Parsed, variables: list[sp.Symbol]) -> set[tuple] | None:
    out: set[tuple] = set()
    for conj in parsed.alts:
        s = _solve_conj(conj, variables)
        if s is None:
            return None
        out |= s
    return out


def _point_satisfies(parsed: Parsed, subs: dict) -> bool | None:
    """Does this point make at least one alternative of the line true? None if it can't be evaluated."""
    any_eval = False
    for conj in parsed.alts:
        ok = True
        for chain in conj:
            if len(chain) < 2:
                return None
            for a, b in zip(chain, chain[1:]):
                try:
                    d = complex(sp.N((a - b).subs(subs)))
                except (TypeError, ValueError):
                    return None
                any_eval = True
                if abs(d) > 1e-7:
                    ok = False
        if ok:
            return True
    return False if any_eval else None


def _holds_at(parsed: Parsed, variables: list[sp.Symbol], truth: set[tuple]) -> bool | None:
    if not truth:
        return None
    free = set().union(*(side.free_symbols for side in parsed.all_sides))
    if not free or not free <= set(variables):
        return None
    for point in truth:
        r = _point_satisfies(parsed, dict(zip(variables, [sp.nsimplify(v) for v in point])))
        if r is not True:
            return r
    return True


def is_final_form(parsed: Parsed, variables: list[sp.Symbol]) -> bool:
    """Every alternative reads like `x = <number>` (and `y = <number>` for systems)."""
    for conj in parsed.alts:
        solved = set()
        for chain in conj:
            if len(chain) != 2:
                return False
            lhs, rhs = chain
            if isinstance(lhs, sp.Symbol) and lhs in variables and not rhs.free_symbols:
                solved.add(lhs)
            elif isinstance(rhs, sp.Symbol) and rhs in variables and not lhs.free_symbols:
                solved.add(rhs)
            else:
                return False
        if solved != set(variables):
            return False
    return True


def equivalent(a: sp.Expr, b: sp.Expr) -> bool:
    d = a - b
    try:
        if sp.simplify(d) == 0:
            return True
    except Exception:
        pass
    syms = sorted(d.free_symbols, key=str)
    rng = random.Random(7)
    for _ in range(6):
        subs = {s: sp.Rational(rng.randint(-40, 40), rng.randint(1, 9)) + sp.Rational(1, 7) for s in syms}
        try:
            v = complex(sp.N(d.subs(subs)))
        except Exception:
            return False
        if abs(v) > 1e-8:
            return False
    return True


def _fmt_set(keys: set[tuple] | None, variables: list[sp.Symbol]) -> str:
    if keys is None:
        return "?"
    if not keys:
        return "no real solution"
    parts = []
    for k in sorted(keys):
        vals = [sp.nsimplify(v, rational=False, tolerance=1e-9) for v in k]
        parts.append(", ".join(f"{var} = {sp.sstr(val)}" for var, val in zip(variables, vals)))
    return " or ".join(parts)


# --------------------------------------------------------------------------- checking a whole attempt

@dataclass
class StepResult:
    index: int
    text: str
    status: str  # ok | wrong | follows | unchecked | arith_ok
    note: str = ""


@dataclass
class CheckResult:
    mode: str  # solve | simplify | arith | none
    variables: list[str]
    truth: str  # human-readable correct answer (never shown to the student before they reach it)
    steps: list[StepResult] = field(default_factory=list)
    first_error: int | None = None  # 0-based
    uncertain: bool = False  # unchecked lines appear before the first error
    reached_correct_final: bool = False
    question_parsed: bool = False

    def to_dict(self) -> dict:
        return {
            "mode": self.mode,
            "variables": self.variables,
            "first_error": self.first_error,
            "uncertain": self.uncertain,
            "reached_correct_final": self.reached_correct_final,
            "question_parsed": self.question_parsed,
            "steps": [s.__dict__ for s in self.steps],
        }


def _with_timeout(fn, *args, default=None):
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        fut = ex.submit(fn, *args)
        try:
            return fut.result(timeout=SOLVE_TIMEOUT_S)
        except Exception:
            return default


def _symbols(names: list[str]) -> list[sp.Symbol]:
    return [sp.Symbol(n.strip()) for n in names if n and n.strip()]


def check_attempt(question_math: str, task: str, variable_names: list[str], steps: list[str]) -> CheckResult:
    task = (task or "other").lower()
    q: Parsed | None = None
    if question_math and question_math.strip():
        try:
            q = parse_line(question_math)
        except ParseError:
            q = None

    if task == "solve" and q is not None and q.has_equation:
        variables = _symbols(variable_names) or sorted(
            set().union(*(s.free_symbols for s in q.all_sides)), key=str)
        truth = _with_timeout(solution_set, q, variables)
        if truth is not None:
            return _check_solve(q, variables, truth, steps)

    if task in ("simplify", "evaluate") and q is not None and not q.has_equation:
        return _check_simplify(q.all_sides[0], steps)

    return _check_arith(steps, question_parsed=q is not None)


def _check_solve(q: Parsed, variables: list[sp.Symbol], truth: set[tuple], steps: list[str]) -> CheckResult:
    res = CheckResult(mode="solve", variables=[str(v) for v in variables],
                      truth=_fmt_set(truth, variables), question_parsed=True)
    prev_set: set[tuple] | None = truth
    last_checked: tuple[Parsed, set] | None = None
    for i, text in enumerate(steps):
        try:
            p = parse_line(text)
            s = _with_timeout(solution_set, p, variables)
        except ParseError as exc:
            res.steps.append(StepResult(i, text, "unchecked", str(exc)))
            continue
        if s is None:
            # Can't solve this line on its own (e.g. "2y = 8" in a pair of equations). A correct line must
            # still hold at every true solution, so a line that fails there is provably broken.
            holds = _holds_at(p, variables, truth)
            if holds is False and res.first_error is None:
                res.first_error = i
                res.uncertain = any(st.status == "unchecked" for st in res.steps)
                res.steps.append(StepResult(i, text, "wrong", "this line is not true for the actual solution"))
            elif holds is True and res.first_error is None:
                res.steps.append(StepResult(i, text, "ok", "consistent with the solution"))
            else:
                res.steps.append(StepResult(i, text, "unchecked", "could not be checked automatically"))
            continue
        if res.first_error is None:
            if s == truth:
                res.steps.append(StepResult(i, text, "ok", ""))
            else:
                res.first_error = i
                res.uncertain = any(st.status == "unchecked" for st in res.steps)
                res.steps.append(StepResult(
                    i, text, "wrong",
                    f"solutions changed from [{_fmt_set(prev_set, variables)}] to [{_fmt_set(s, variables)}]"))
        else:
            same_as_prev = prev_set is not None and s == prev_set
            res.steps.append(StepResult(i, text, "follows" if same_as_prev else "wrong",
                                        "correct working from the earlier mistake" if same_as_prev
                                        else "another change in the solutions"))
        prev_set = s
        last_checked = (p, s)
    if last_checked and res.first_error is None:
        p, s = last_checked
        res.reached_correct_final = s == truth and is_final_form(p, variables)
    return res


def _check_simplify(target: sp.Expr, steps: list[str]) -> CheckResult:
    res = CheckResult(mode="simplify", variables=[str(s) for s in sorted(target.free_symbols, key=str)],
                      truth=sp.sstr(sp.simplify(target)), question_parsed=True)
    prev: sp.Expr | None = target
    last: sp.Expr | None = None
    for i, text in enumerate(steps):
        try:
            p = parse_line(text)
        except ParseError as exc:
            res.steps.append(StepResult(i, text, "unchecked", str(exc)))
            continue
        sides = p.all_sides
        if len(p.alts) != 1 or not sides:
            res.steps.append(StepResult(i, text, "unchecked", "unexpected form"))
            continue
        claim = sides[-1]
        ok = all(_with_timeout(equivalent, side, target, default=False) for side in sides)
        if res.first_error is None:
            if ok:
                res.steps.append(StepResult(i, text, "ok"))
            else:
                res.first_error = i
                res.uncertain = any(st.status == "unchecked" for st in res.steps)
                res.steps.append(StepResult(i, text, "wrong", "this is no longer equal to the original expression"))
        else:
            follows = prev is not None and _with_timeout(equivalent, sides[0] if len(sides) > 1 else claim,
                                                         prev, default=False) and (
                len(sides) == 1 or all(_with_timeout(equivalent, s, sides[0], default=False) for s in sides))
            res.steps.append(StepResult(i, text, "follows" if follows else "wrong",
                                        "correct working from the earlier mistake" if follows else ""))
        prev = claim
        last = claim
    if last is not None and res.first_error is None:
        simplest = min(sp.count_ops(sp.expand(target)), sp.count_ops(sp.factor(target)),
                       sp.count_ops(sp.simplify(target)))
        res.reached_correct_final = sp.count_ops(last) <= simplest
    return res


def _check_arith(steps: list[str], question_parsed: bool) -> CheckResult:
    """No structure we can verify: still catch pure-number slips like 3 + 9*4 = 37."""
    res = CheckResult(mode="arith", variables=[], truth="", question_parsed=question_parsed)
    for i, text in enumerate(steps):
        status, note = "unchecked", ""
        try:
            p = parse_line(text)
            for conj in p.alts:
                for chain in conj:
                    numeric = [s for s in chain if not s.free_symbols]
                    for a, b in zip(numeric, numeric[1:]):
                        if abs(complex(sp.N(a - b))) > 1e-9:
                            status, note = "wrong", f"{sp.sstr(a)} is not equal to {sp.sstr(b)}"
                        elif status != "wrong":
                            status = "arith_ok"
        except (ParseError, TypeError, ValueError):
            pass
        if status == "wrong" and res.first_error is None:
            res.first_error = i
        res.steps.append(StepResult(i, text, status, note))
    return res


# --------------------------------------------------------------------------- checking a single new line

@dataclass
class LineVerdict:
    parsed: bool
    correct: bool = False
    final: bool = False
    note: str = ""


def verify_line(question_math: str, task: str, variable_names: list[str], line: str) -> LineVerdict:
    """Is a line the student just typed a valid (true) step for this problem? Is it the final answer?"""
    if not line or not line.strip():
        return LineVerdict(parsed=False, note="empty")
    r = check_attempt(question_math, task, variable_names, [line])
    if r.mode == "arith" or not r.steps:
        return LineVerdict(parsed=False, note="cannot verify this problem type automatically")
    st = r.steps[0]
    if st.status == "unchecked":
        return LineVerdict(parsed=False, note=st.note)
    return LineVerdict(parsed=True, correct=st.status == "ok", final=r.reached_correct_final, note=st.note)


def _fmt_num(v) -> str:
    v = sp.nsimplify(v)
    return sp.sstr(v)


def _eval_chain(chain: list[sp.Expr], subs: dict) -> list[sp.Expr] | None:
    out = []
    for side in chain:
        try:
            val = sp.simplify(side.subs(subs))
        except Exception:
            return None
        if val.free_symbols or val.has(sp.zoo, sp.nan, sp.oo):
            return None
        out.append(val)
    return out


def number_check(question_math: str, task: str, variable_names: list[str], steps: list[str],
                 error_index: int) -> dict | None:
    """Build a concrete number test that shows the broken line and the line before can't both be right.

    Prefers the student's OWN wrong answer (e.g. "x = 7 works in your line 1 but not in the question"),
    so the test never reveals the correct answer. Falls back to a root the student lost (x = 0 when
    they divided by x) - that is the classic teacher move for that mistake.
    Returns {"text": ..., "value": "x = 7"} with arithmetic done by SymPy, or None.
    """
    r = check_attempt(question_math, task, variable_names, steps[:error_index + 1])
    if r.mode == "solve" and len(r.variables) == 1:
        var = sp.Symbol(r.variables[0])
        prev_idx = max((s.index for s in r.steps if s.status == "ok" and s.index < error_index), default=None)
        prev_text = steps[prev_idx] if prev_idx is not None else question_math
        prev_name = f"your line {prev_idx + 1}" if prev_idx is not None else "the question"
        try:
            prev, err = parse_line(prev_text), parse_line(steps[error_index])
        except ParseError:
            return None
        ps, es = solution_set(prev, [var]), solution_set(err, [var])
        if ps is None or es is None:
            return None
        candidates = sorted(es - ps) + sorted(ps - es)
        def describe(name, parsed, v):
            simple = len(parsed.alts) == 1 and len(parsed.alts[0]) == 1 and len(parsed.alts[0][0]) == 2
            sides = _eval_chain(parsed.alts[0][0], {var: v}) if simple else None
            if sides:
                ok = sp.simplify(sides[0] - sides[1]) == 0
                return (f"in {name}, the left side is {_fmt_num(sides[0])} and the right side is "
                        f"{_fmt_num(sides[1])} - {'equal ✓' if ok else 'NOT equal ✗'}")
            ok = _point_satisfies(parsed, {var: v})
            if ok is None:
                return None
            return f"{name} {'is true ✓' if ok else 'is NOT true ✗'} for {var} = {_fmt_num(v)}"

        for (val,) in candidates:
            v = sp.nsimplify(val)
            b, a = describe(f"your line {error_index + 1}", err, v), describe(prev_name, prev, v)
            if not a or not b:
                continue
            text = (f"Put {var} = {_fmt_num(v)}: " + b + "; but " + a +
                    ". A correct step never changes which values work.")
            return {"text": text, "value": f"{var} = {_fmt_num(v)}"}
        return None
    if r.mode == "simplify":
        try:
            err = parse_line(steps[error_index]).all_sides[-1]
            prev_idx = max((s.index for s in r.steps if s.status == "ok" and s.index < error_index), default=None)
            prev = parse_line(steps[prev_idx] if prev_idx is not None else question_math).all_sides[-1]
        except ParseError:
            return None
        syms = sorted(err.free_symbols | prev.free_symbols, key=str)
        for trial in (2, 3, 1, 5):
            subs = {s: trial for s in syms}
            try:
                a, b = sp.simplify(prev.subs(subs)), sp.simplify(err.subs(subs))
            except Exception:
                continue
            if a.free_symbols or b.free_symbols or sp.simplify(a - b) == 0:
                continue
            names = ", ".join(f"{s} = {trial}" for s in syms) or "these numbers"
            return {"text": f"Put {names}: the line before gives {_fmt_num(a)}, but your line {error_index + 1} "
                            f"gives {_fmt_num(b)}. Equal expressions must give the same number.",
                    "value": ""}
    return None


def solve_truth(question_math: str, task: str, variable_names: list[str]) -> str | None:
    r = check_attempt(question_math, task, variable_names, [])
    return r.truth if r.mode in ("solve", "simplify") else None
