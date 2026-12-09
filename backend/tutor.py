"""The tutor: reading, diagnosis and a deterministic teaching policy.

Who decides what:
  * The vision LLM reads the photo (and the student confirms the reading).
  * SymPy (mathcheck.py) decides which line is wrong and whether a fix is right.
  * The diagnosis LLM explains WHY (the belief behind the line) and writes a hint ladder.
  * The policy below (plain code) decides HOW to teach this turn: which hint level,
    when to change strategy, when a student is stuck, what must never be revealed.
  * The chat LLM only turns that decision into a short, kind message.
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field

import llm
import mathcheck
import prompts

# Strategies tried, in order, once the plain hint ladder stops working.
STRATEGY_INFO = {
    "socratic": "Point at the line and ask questions (hint ladder L0-L3)",
    "number_check": "Plug in a number to show the two lines can't both be true",
    "concept_reset": "Go back to the underlying idea with a tiny warm-up question",
    "micro_steps": "Break the step into yes/no questions, one at a time",
    "worked_parallel": "Show a fully worked example with different numbers, then mirror it",
    "reveal_step": "Show only the corrected line with the reason, student finishes the rest",
}
FALLBACK_ORDER = ["number_check", "concept_reset", "micro_steps", "worked_parallel", "reveal_step"]


@dataclass
class Session:
    id: str
    image_data_url: str | None = None
    reading: dict = field(default_factory=dict)
    question_text: str = ""
    question_math: str = ""
    task: str = "other"
    variables: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    check: mathcheck.CheckResult | None = None
    diagnosis: dict = field(default_factory=dict)
    error_index: int | None = None
    phase: str = "new"  # new | fix_step | finish | practice | done
    hint_level: int = 0
    strategy: str = "socratic"
    strategy_path: list[str] = field(default_factory=lambda: ["socratic"])
    confusion_streak: int = 0
    wrong_streak: int = 0
    struggle: int = 0
    turns: int = 0
    language_pref: str = "auto"  # auto | en | hi | hinglish
    language: str = "en"
    history: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    student_lines: list[str] = field(default_factory=list)  # lines the student typed while fixing
    revealed_step: bool = False
    allowed_value: str = ""  # the value used by the computed number check (may be shown)
    fixed_with_hint_level: int | None = None
    practice_result: str | None = None
    created: float = field(default_factory=time.time)

    def log(self, kind: str, text: str) -> None:
        self.events.append({"turn": self.turns, "kind": kind, "text": text})


SESSIONS: dict[str, Session] = {}


def new_session() -> Session:
    s = Session(id=uuid.uuid4().hex[:12])
    SESSIONS[s.id] = s
    # keep memory bounded for a long-running demo server
    if len(SESSIONS) > 200:
        oldest = sorted(SESSIONS.values(), key=lambda x: x.created)[:50]
        for o in oldest:
            SESSIONS.pop(o.id, None)
    return s


# --------------------------------------------------------------------------- 1. reading

def read_photo(session: Session, data_url: str) -> dict:
    session.image_data_url = data_url
    reading = llm.complete_json([llm.image_message(prompts.READ_PROMPT, data_url)],
                                vision=True, temperature=0.0, max_tokens=1500)
    return normalise_reading(reading)


def normalise_reading(reading: dict) -> dict:
    steps = []
    for st in reading.get("steps") or []:
        if isinstance(st, str):
            st = {"text": st}
        text = str(st.get("text") or "").strip()
        if not text:
            continue
        bbox = st.get("bbox")
        if not (isinstance(bbox, list) and len(bbox) == 4 and all(isinstance(v, (int, float)) for v in bbox)):
            bbox = None
        elif max(bbox) <= 1.0:  # some models answer in 0-1 instead of 0-1000
            bbox = [v * 1000 for v in bbox]
        steps.append({"text": text, "note": str(st.get("note") or ""), "bbox": bbox})
    task = str(reading.get("task") or "other").lower()
    if task not in ("solve", "simplify", "evaluate", "other"):
        task = "other"
    variables = [str(v) for v in (reading.get("variables") or []) if str(v).strip()]
    return {
        "question_text": str(reading.get("question_text") or ""),
        "question_math": str(reading.get("question_math") or ""),
        "task": task,
        "variables": variables,
        "steps": steps,
        "legibility": str(reading.get("legibility") or "good"),
        "unclear": str(reading.get("unclear") or ""),
    }


# --------------------------------------------------------------------------- 2. diagnosis

def _steps_block(steps: list[str], check: mathcheck.CheckResult | None = None) -> str:
    lines = []
    for i, text in enumerate(steps):
        verdict = ""
        if check and i < len(check.steps):
            st = check.steps[i]
            verdict = {
                "ok": "  [checker: verified correct]",
                "wrong": f"  [checker: BROKEN - {st.note}]",
                "follows": "  [checker: follows correctly from the previous line]",
                "arith_ok": "  [checker: arithmetic ok]",
                "unchecked": "  [checker: could not verify]",
            }.get(st.status, "")
        lines.append(f"Line {i + 1}: {text}{verdict}")
    return "\n".join(lines) or "(no working written)"


def diagnose(session: Session, question_text: str, question_math: str, task: str,
             variables: list[str], steps: list[str]) -> dict:
    session.question_text = question_text
    session.question_math = question_math
    session.task = task
    session.variables = variables
    session.steps = [s for s in steps if s.strip()]
    check = mathcheck.check_attempt(question_math, task, variables, session.steps)
    session.check = check

    if check.first_error is not None and not check.uncertain:
        instruction = (f"The checker PROVED line {check.first_error + 1} is the first broken line. "
                       f"Set first_error_step to {check.first_error + 1} and explain why.")
    elif check.first_error is not None:
        instruction = (f"The checker found line {check.first_error + 1} broken, but some earlier lines could not be "
                       "verified - if one of those is actually the first mistake, choose it instead.")
    elif check.reached_correct_final:
        instruction = "The checker verified every line and the final answer. Set first_error_step to null."
    elif check.mode in ("solve", "simplify"):
        instruction = ("Every verifiable line is correct but the student has not finished (or some lines could not "
                       "be verified). If an unverified line is wrong, point to it; otherwise set first_error_step to null.")
    else:
        instruction = "The checker could not verify this problem type - judge every line carefully yourself."

    summary = {
        "solve": f"solution set of the question is [{check.truth}]",
        "simplify": f"the expression simplifies to {check.truth}",
    }.get(check.mode, "no symbolic check possible; arithmetic checked where possible")
    prompt = prompts.DIAGNOSE_PROMPT.format(
        question_text=question_text or question_math, question_math=question_math or "(none)", task=task,
        steps_block=_steps_block(session.steps, check), checker_summary=summary, truth=check.truth or "",
        first_error_instruction=instruction)
    d = llm.complete_json([{"role": "user", "content": prompt}], temperature=0.2, max_tokens=1800)

    # The checker overrules the model whenever it has proof.
    err = d.get("first_error_step")
    err_idx = int(err) - 1 if isinstance(err, (int, float)) or (isinstance(err, str) and err.isdigit()) else None
    if check.first_error is not None:
        if not check.uncertain or err_idx is None or not (0 <= err_idx <= check.first_error):
            err_idx = check.first_error
    elif check.reached_correct_final:
        err_idx = None
    if err_idx is not None and not (0 <= err_idx < len(session.steps)):
        err_idx = None
    session.error_index = err_idx
    if check.truth and check.mode == "solve":
        d["final_answer"] = check.truth  # trust SymPy over the model for the hidden answer
    hints = [h for h in (d.get("hints") or []) if isinstance(h, str) and h.strip()]
    while len(hints) < 3:
        hints.append("")
    d["hints"] = hints[:3]
    session.diagnosis = d

    if err_idx is None:
        session.phase = "practice" if (check.reached_correct_final or not session.steps) and _practice_ok(d) else "finish"
        if check.reached_correct_final:
            session.fixed_with_hint_level = 0
            session.log("diagnosis", "All lines correct - final answer verified.")
        else:
            session.log("diagnosis", "No broken line found so far; student needs to continue.")
    else:
        session.phase = "fix_step"
        nc = mathcheck.number_check(question_math, task, variables, session.steps, err_idx)
        if nc:
            d["number_check"] = nc["text"]  # arithmetic done by SymPy, not the model
            session.allowed_value = nc["value"]
        session.log("diagnosis", f"First broken line: {err_idx + 1} ({d.get('error_type', 'other')}). "
                                 f"Belief: {d.get('likely_belief', '')}")

    opening = _respond(session, _opening_instruction(session), student_message=None)
    return opening


def _practice_ok(d: dict) -> bool:
    return bool(d.get("practice_question"))


def _opening_instruction(s: Session) -> str:
    d = s.diagnosis
    if s.error_index is None:
        if s.check and s.check.reached_correct_final:
            return ("Every line is correct and the answer is verified. Congratulate them specifically on their method "
                    f"({d.get('praise', '')}). Then give them this practice question to prove it wasn't luck: "
                    f"\"{d.get('practice_question', '')}\". Ask them to solve it and send the answer.")
        return ("Everything they wrote so far is correct, but they are not finished. Praise what is right and ask "
                "them to continue from their last line and send the next line.")
    n = s.error_index + 1
    ok_lines = f"Lines 1-{n - 1} are correct (say so!)." if n > 1 else "The setup is right."
    return (f"Open the conversation. {ok_lines} Use this specific praise: {d.get('praise', '')}. "
            f"Tell them you have circled line {n} on their page, because something changes there. "
            f"Do NOT say what is wrong. Ask them to explain how they got from "
            f"{'the line before' if n > 1 else 'the question'} to line {n}.")


# --------------------------------------------------------------------------- 3. chat turns

def _norm(s: str) -> str:
    return re.sub(r"[\s$\\{}]", "", (s or "").lower()).replace("−", "-").replace("×", "*")


def _language_rule(s: Session) -> str:
    return prompts.LANGUAGE_RULES.get(s.language, prompts.LANGUAGE_RULES["en"])


def _system_prompt(s: Session) -> str:
    d = s.diagnosis
    n = (s.error_index + 1) if s.error_index is not None else "-"
    error_line = s.steps[s.error_index] if s.error_index is not None else "-"
    return prompts.TUTOR_SYSTEM.format(
        final_answer=d.get("final_answer", ""), correct_step=d.get("correct_step", ""), error_no=n,
        language_rule=_language_rule(s), question=s.question_text or s.question_math,
        steps_block=_steps_block(s.steps, s.check), error_line=error_line,
        what_student_did=d.get("what_student_did", ""), likely_belief=d.get("likely_belief", ""),
        why_it_fails=d.get("why_it_fails", ""), concept=d.get("concept", ""),
        prerequisite=d.get("prerequisite", ""))


def _safe_nudge(s: Session, allow_step: bool, allow_final: bool, student_message: str | None) -> str:
    """Last-resort reply when the model keeps revealing too much: a scripted hint that is itself checked."""
    if s.phase == "fix_step":
        hints = [h for h in (s.diagnosis.get("hints") or []) if h]
        for h in hints[max(s.hint_level - 1, 0):] + hints:
            if not _leaks(s, h, allow_step, allow_final, student_message):
                return h
        return f"Look at your line {(s.error_index or 0) + 1} once more. What rule did you use there?"
    return "You're close. Look at your last line again. What is the very next thing you would do?"


def _leaks(s: Session, reply: str, allow_step: bool, allow_final: bool,
           student_message: str | None = None) -> str | None:
    r = _norm(reply)
    d = s.diagnosis
    if not allow_final:
        fa = _norm(d.get("final_answer", ""))
        if len(fa) >= 3 and fa in r and fa not in _norm(student_message or ""):
            return "the final answer"
        if s.check and s.check.mode == "solve" and s.check.truth not in ("", "?", "no real solution"):
            student_text = " ".join(s.steps + s.student_lines + [student_message or ""] +
                                    [h["content"] for h in s.history if h["role"] == "user"]).replace("$", "")
            for alt in s.check.truth.split(" or "):
                for part in alt.split(","):
                    if "=" in part:
                        var, val = [p.strip() for p in part.split("=", 1)]
                        pat = rf"(?<![\w.]){re.escape(var)}\s*=\s*{re.escape(val)}(?![\w.])"
                        if not re.search(pat, reply.replace("$", "")):
                            continue
                        # A value the student wrote themselves, or the number-check value, is not a leak.
                        if re.search(pat, student_text) or _norm(s.allowed_value) == _norm(f"{var}={val}"):
                            continue
                        return "the final answer"
    if not allow_step:
        cs = _norm(d.get("correct_step", ""))
        if len(cs) >= 5 and cs in r:
            return "the corrected line"
    return None


def _respond(s: Session, instruction: str, student_message: str | None,
             allow_step: bool = False, allow_final: bool = False) -> str:
    msgs = [{"role": "system", "content": _system_prompt(s)}]
    msgs.extend(s.history[-12:])
    turn = (f"Student says: \"{student_message}\"\n\n" if student_message is not None else "")
    turn += f"[Teacher instruction for your next message - the student cannot see this]\n{instruction}"
    msgs.append({"role": "user", "content": turn})
    reply = llm.complete(msgs, temperature=0.5, max_tokens=700).strip()

    leak = _leaks(s, reply, allow_step, allow_final, student_message)
    if leak:
        s.log("guard", f"Draft revealed {leak} - regenerated.")
        msgs += [{"role": "assistant", "content": reply},
                 {"role": "user", "content": prompts.LEAK_REWRITE.format(what=leak)}]
        reply = llm.complete(msgs, temperature=0.3, max_tokens=700).strip()
        if _leaks(s, reply, allow_step, allow_final, student_message):
            s.log("guard", "Second draft still leaked - replaced with a safe scripted nudge.")
            reply = _safe_nudge(s, allow_step, allow_final, student_message)

    if student_message is not None:
        s.history.append({"role": "user", "content": student_message})
    s.history.append({"role": "assistant", "content": reply})
    return reply


def _interpret(s: Session, message: str) -> dict:
    d = s.diagnosis
    i = s.error_index
    prompt = prompts.INTERPRET_PROMPT.format(
        error_line=s.steps[i] if i is not None else "",
        prev_line=(s.steps[i - 1] if i else s.question_math) if i is not None else "",
        phase=s.phase,
        last_tutor=next((h["content"] for h in reversed(s.history) if h["role"] == "assistant"), "")[:600],
        correct_step=d.get("correct_step", ""), final_answer=d.get("final_answer", ""),
        message=message)
    try:
        out = llm.complete_json([{"role": "user", "content": prompt}], fast=True, temperature=0.0, max_tokens=800)
    except Exception:
        out = {}
    out.setdefault("intent", "other")
    out.setdefault("math", "")
    return out


def _next_strategy(s: Session, signal: str) -> str:
    used = set(s.strategy_path)
    preferred = {"confused": ["concept_reset", "micro_steps"], "wrong": ["number_check", "micro_steps"]}.get(signal, [])
    for name in preferred + FALLBACK_ORDER:
        if name not in used:
            return name
    return "reveal_step"


def _switch(s: Session, signal: str) -> None:
    new = _next_strategy(s, signal)
    if new != s.strategy:
        s.log("strategy", f"Switching: {s.strategy} -> {new} ({STRATEGY_INFO[new]}).")
        s.strategy = new
        s.strategy_path.append(new)
        s.confusion_streak = 0
        s.wrong_streak = 0


def _escalate(s: Session, signal: str) -> None:
    """A turn where the student did not move forward. Decide the next teaching move."""
    s.struggle += 1
    if signal == "confused":
        s.confusion_streak += 1
    elif signal == "wrong":
        s.wrong_streak += 1
    if s.strategy == "socratic":
        # Repeating hints louder does not help a student who keeps saying "I don't get it".
        if s.confusion_streak >= 2 or s.hint_level >= 3:
            _switch(s, signal)
        else:
            s.hint_level += 1
            s.log("hint", f"Hint ladder -> L{s.hint_level}.")
    else:
        _switch(s, signal)


def _strategy_instruction(s: Session, base: str) -> tuple[str, bool]:
    """Instruction for the current strategy. Returns (instruction, allow_step)."""
    d = s.diagnosis
    hints = d.get("hints") or ["", "", ""]
    n = (s.error_index or 0) + 1
    offer_lang = (" Since they are still unsure, also offer (in one short sentence) to explain in Hindi or "
                  "Hinglish if that is easier." if s.language == "en" else "")
    if s.strategy == "socratic":
        if s.hint_level <= 0:
            return base + f" Ask them, gently, to look again at line {n} compared to the line before.", False
        h = hints[min(s.hint_level, 3) - 1]
        return base + f" Give hint level {s.hint_level} (adapt it, don't copy blindly): \"{h}\"", False
    if s.strategy == "number_check":
        return base + (" Create cognitive conflict with this number test. The arithmetic is already verified, so "
                       f"use exactly these numbers: \"{d.get('number_check', '')}\". Walk them through it briefly, "
                       "then ask what that tells them about their line."), False
    if s.strategy == "concept_reset":
        return base + (f" Step away from this problem. Explain the underlying idea ({d.get('prerequisite', '')}) "
                       "in the simplest possible words with an everyday example (money, sweets, cricket), then "
                       "ask ONE tiny warm-up question that tests exactly that idea, using small numbers that are "
                       "NOT from their problem." + offer_lang), False
    if s.strategy == "micro_steps":
        return base + (f" Break line {n} into the smallest possible pieces. Ask a single yes/no or one-number "
                       f"question about the very first piece only. You may use this scaffold: \"{hints[2]}\""), False
    if s.strategy == "worked_parallel":
        return base + (" Show a COMPLETE worked example of the same kind of step with different, simple numbers "
                       "(3-4 short lines, each with a reason). Then ask them to do exactly the same to their line "
                       f"{n}."), False
    # reveal_step
    return base + (f" The student has tried many times; do not leave them stuck. Show the corrected line "
                   f"\"{d.get('correct_step', '')}\" and explain in one sentence why, connecting it to what they "
                   "believed. Do NOT give the final answer - ask them to finish the rest from this line."), True


def chat(s: Session, message: str) -> str:
    s.turns += 1
    if s.phase == "new":
        return "Please upload your work first."
    info = _interpret(s, message)
    intent = info.get("intent", "other")
    if info.get("language") == "hi" and message.isascii():
        info["language"] = "hinglish"  # Hindi typed in English letters ("samajh nahi aaya")
    if s.language_pref == "auto" and info.get("language") in ("hi", "hinglish"):
        if s.language != info["language"]:
            s.log("language", f"Student wrote in {info['language']} - switching replies to match.")
        s.language = info["language"]
    if info.get("emotion") in ("frustrated", "anxious"):
        s.log("emotion", f"Student seems {info['emotion']}.")
    math_line = (info.get("math") or "").strip()
    emotion_note = (" They sound " + info["emotion"] + " - acknowledge it in a few words first."
                    if info.get("emotion") in ("frustrated", "anxious") else "")

    if s.phase == "fix_step":
        return _turn_fix_step(s, message, intent, math_line, info, emotion_note)
    if s.phase == "finish":
        return _turn_finish(s, message, intent, math_line, info, emotion_note)
    if s.phase == "practice":
        return _turn_practice(s, message, intent, math_line, info, emotion_note)
    return _respond(s, "The work is complete. Answer their message briefly and kindly; if they want, suggest "
                       "they upload another question." + emotion_note, message, allow_step=True, allow_final=True)


def _verify(s: Session, math_line: str, info: dict, question: str | None = None, task: str | None = None,
            variables: list[str] | None = None) -> tuple[str, str]:
    """Returns (verdict, source) where verdict is correct_final | correct_fix | incorrect | unknown."""
    if not math_line:
        return "unknown", ""
    q = question if question is not None else s.question_math
    t = task or s.task
    vs = variables if variables is not None else s.variables
    v = mathcheck.verify_line(q, t, vs, math_line)
    if not (v.parsed and v.final):
        # "2x(x-4) = 0, so x = 0 or x = 4": judge the student's last claim too.
        parts = [p for p in re.split(r"\n|\b(?:so|then|therefore|hence|thus)\b|=>|⇒|∴|,\s*(?=[a-zA-Z]\s*=)", math_line)
                 if p and "=" in p]
        if len(parts) > 1:
            tail = mathcheck.verify_line(q, t, vs, parts[-1])
            if tail.parsed and (tail.final or not v.parsed):
                v = tail
    if v.parsed:
        return ("correct_final" if v.final else "correct_fix" if v.correct else "incorrect"), "sympy"
    lv = info.get("llm_verdict", "na")
    if lv in ("correct_final", "correct_fix", "incorrect") and question is None:
        return lv, "llm"
    return "unknown", ""


def _is_old_line(s: Session, math_line: str) -> bool:
    n = _norm(math_line)
    upto = s.error_index if s.error_index is not None else len(s.steps)
    return n in {_norm(x) for x in s.steps[:upto]} or n == _norm(s.question_math)


def _turn_fix_step(s, message, intent, math_line, info, emotion_note) -> str:
    verdict, source = _verify(s, math_line, info)
    if math_line:
        s.student_lines.append(math_line)
        s.log("attempt", f"Student wrote: {math_line}  ->  {verdict} ({source or 'n/a'})")

    if verdict in ("correct_fix", "correct_final") and _is_old_line(s, math_line):
        return _respond(s, "They rewrote a line that was already correct. Say yes, that line was fine, and ask "
                           f"what the NEXT line (their line {s.error_index + 1}) should be instead." + emotion_note,
                        message)

    if verdict == "correct_final":
        s.fixed_with_hint_level = s.hint_level if not s.revealed_step else 99
        s.phase = "practice" if _practice_ok(s.diagnosis) else "done"
        s.log("success", f"Correct final answer reached (hint level {s.hint_level}, strategy {s.strategy}).")
        return _respond(s, _celebrate_instruction(s), message, allow_step=True, allow_final=True)

    if verdict == "correct_fix":
        s.fixed_with_hint_level = s.hint_level if not s.revealed_step else 99
        s.phase = "finish"
        s.log("success", f"Broken line fixed (hint level {s.hint_level}, strategy {s.strategy}).")
        return _respond(s, "Their corrected line is RIGHT (verified). Tell them so warmly and name the rule they "
                           "just used correctly, in one sentence. Then ask them to carry on from this corrected "
                           "line to the final answer and send it." + emotion_note, message, allow_step=True)

    if verdict == "incorrect":
        base = (f"They tried \"{math_line}\" but it is still not right (verified). Say what IS good about the "
                "attempt, then point to the part that still doesn't hold - without giving the fix." + emotion_note)
        _escalate(s, "wrong")
        instr, allow = _strategy_instruction(s, base)
        return _finish_strategy_turn(s, instr, message, allow)

    if intent == "explanation":
        q = info.get("explanation_quality", "none")
        belief = info.get("belief_revealed") or ""
        if q == "correct":
            s.log("reasoning", "Student explained the right idea in words.")
            return _respond(s, "Their reasoning is right! Tell them exactly which part of their explanation is "
                               "spot on, and ask them to now write the corrected line using it." + emotion_note,
                            message)
        s.log("belief", f"Student revealed belief: {belief or 'unclear'}")
        base = ("They explained their thinking - this is valuable. Thank them for explaining. Their reasoning "
                f"shows the belief: \"{belief or s.diagnosis.get('likely_belief', '')}\". Do not just say it's "
                "wrong." + emotion_note)
        if "number_check" not in s.strategy_path and s.strategy == "socratic":
            _switch(s, "wrong")
        else:
            _escalate(s, "wrong")
        instr, allow = _strategy_instruction(s, base)
        return _finish_strategy_turn(s, instr, message, allow)

    if intent == "says_understood":
        return _respond(s, "They say they understand. Great - but ask them to prove it by writing the corrected "
                           f"line {s.error_index + 1} themselves." + emotion_note, message)

    if intent in ("greeting", "off_topic"):
        return _respond(s, "Reply briefly and kindly, then bring them back to their circled line with one easy "
                           "question." + emotion_note, message)

    if intent == "asks_answer":
        s.log("request", "Student asked for the answer - declined, gave next hint instead.")
        _escalate(s, "confused")
        if s.strategy == "reveal_step":
            base = ("They asked for the answer. They have tried hard, so you will show them one line - but the "
                    "final answer stays theirs to find." + emotion_note)
        else:
            base = ("They asked for the answer. Kindly say you won't hand it over because they are close and will "
                    "remember it better if they find it - and give the next nudge." + emotion_note)
        instr, allow = _strategy_instruction(s, base)
        return _finish_strategy_turn(s, instr, message, allow)

    # confused / asks_hint / other / unparseable attempt
    base = ("They are stuck." if intent in ("confused", "asks_hint") else "Respond to what they said.") + emotion_note
    _escalate(s, "confused" if intent == "confused" else "hint")
    instr, allow = _strategy_instruction(s, base)
    return _finish_strategy_turn(s, instr, message, allow)


def _finish_strategy_turn(s: Session, instr: str, message: str, allow_step: bool) -> str:
    if allow_step:
        s.revealed_step = True
        s.phase = "finish"
        s.log("reveal", "Corrected line shown with its reason; student must finish the rest alone.")
    return _respond(s, instr, message, allow_step=allow_step)


def _celebrate_instruction(s: Session) -> str:
    d = s.diagnosis
    practice = d.get("practice_question", "")
    tail = (f" Then give ONE practice question with the same trap to lock it in: \"{practice}\" - ask them to "
            "send just the final answer." if practice else "")
    return ("They reached the correct final answer - verified. Celebrate briefly and specifically. In one "
            f"sentence, contrast what they believed at first (\"{d.get('likely_belief', '')}\") with the rule they "
            f"now used ({d.get('concept', '')})." + tail)


def _turn_finish(s, message, intent, math_line, info, emotion_note) -> str:
    verdict, source = _verify(s, math_line, info)
    if math_line:
        s.log("attempt", f"Student wrote: {math_line}  ->  {verdict} ({source or 'n/a'})")
    if verdict == "correct_final":
        s.phase = "practice" if _practice_ok(s.diagnosis) else "done"
        if s.fixed_with_hint_level is None:
            s.fixed_with_hint_level = s.hint_level
        s.log("success", "Correct final answer reached.")
        return _respond(s, _celebrate_instruction(s), message, allow_step=True, allow_final=True)
    if verdict == "correct_fix":
        return _respond(s, "That line is correct (verified) but not the end yet. Say so in a few words and ask "
                           "for the next line." + emotion_note, message, allow_step=True)
    if verdict == "incorrect":
        s.struggle += 1
        return _respond(s, f"Their new line \"{math_line}\" has a slip (verified). Point at it - which operation "
                           "to re-check - without giving the corrected line or the answer." + emotion_note,
                        message, allow_step=True)
    if intent == "asks_answer":
        return _respond(s, "They asked for the answer. Decline kindly - they already fixed the hard part - and "
                           "tell them the single next operation to do." + emotion_note, message, allow_step=True)
    return _respond(s, "Help them take just the next step from their corrected line, with a question, no answer."
                    + emotion_note, message, allow_step=True)


def _turn_practice(s, message, intent, math_line, info, emotion_note) -> str:
    d = s.diagnosis
    pq = d.get("practice_question", "")
    ptask = str(d.get("practice_task") or "solve").lower()
    pvars = [str(v) for v in (d.get("practice_variables") or [])]
    if not math_line:
        if intent in ("confused", "asks_hint", "asks_answer"):
            return _respond(s, f"They are unsure about the practice question \"{pq}\". Remind them it's the same "
                               "idea they just fixed - ask what the first step is. No answer." + emotion_note,
                            message, allow_step=True, allow_final=True)
        return _respond(s, f"Reply briefly. Remind them of the practice question \"{pq}\" and ask for their answer."
                        + emotion_note, message, allow_step=True, allow_final=True)
    v = mathcheck.verify_line(pq, ptask, pvars, math_line)
    if v.parsed and v.final:
        s.practice_result = "passed"
        s.phase = "done"
        s.log("transfer", f"Practice question solved correctly ({math_line}) - the fix transferred.")
        return _respond(s, f"They solved the practice question correctly (verified: {math_line}). Celebrate - this "
                           "proves they understood rather than copied. Give a one-line takeaway they can write in "
                           "their notebook margin.", message, allow_step=True, allow_final=True)
    if v.parsed and v.correct:
        return _respond(s, "Their practice line is correct but not finished. Ask them to finish it.",
                        message, allow_step=True, allow_final=True)
    s.practice_result = "struggled"
    s.log("transfer", f"Practice answer {math_line} is not right - the same misconception may still be there.")
    return _respond(s, f"Their practice answer \"{math_line}\" is not right. Without giving the answer, ask them "
                       f"to check it against the rule they just learned ({d.get('concept', '')}) - which step "
                       "could have the same trap as before? Do NOT expand, rearrange or solve any part of the "
                       "practice question for them." + emotion_note, message,
                    allow_step=True, allow_final=True)


# --------------------------------------------------------------------------- teacher view

def outcome(s: Session) -> str:
    if s.practice_result == "passed":
        return "Understood - fixed it and solved a new question with the same trap"
    if s.practice_result == "struggled":
        return "Fixed this one, but stumbled on the practice question - revisit the concept"
    if s.fixed_with_hint_level is not None:
        if s.fixed_with_hint_level == 99 or s.revealed_step:
            return "Needed the corrected line shown - flag concept for the teacher"
        if s.fixed_with_hint_level <= 1:
            return "Fixed it almost independently"
        return "Fixed it with scaffolding"
    if s.phase == "fix_step":
        return "Working on the broken line"
    return "In progress"


def teacher_view(s: Session) -> dict:
    d = s.diagnosis
    return {
        "phase": s.phase,
        "first_error_line": (s.error_index + 1) if s.error_index is not None else None,
        "error_type": d.get("error_type"),
        "likely_belief": d.get("likely_belief"),
        "concept": d.get("concept"),
        "hint_level": s.hint_level,
        "strategy": s.strategy,
        "strategy_label": STRATEGY_INFO.get(s.strategy, ""),
        "strategy_path": s.strategy_path,
        "struggle": s.struggle,
        "turns": s.turns,
        "language": s.language,
        "outcome": outcome(s),
        "events": s.events[-30:],
        "checker_mode": s.check.mode if s.check else None,
    }
