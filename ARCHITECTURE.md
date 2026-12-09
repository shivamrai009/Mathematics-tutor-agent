# Architecture

This document explains **why** Margin is built the way it is: the design idea, how a request flows through the
system, why SymPy is at its centre, what is left to build, and what better models, more time or more API
access would change, **including what it would cost per student**.

For setup and usage, see [README.md](README.md).

---

## 1. The design idea

The brief has one key insight: *a student who gets a question wrong rarely needs the full answer. They need to
see where their own thinking broke.* That turns into four separate jobs, each with a different reliability need:

| Job | Question it answers | What it needs to be |
|---|---|---|
| **Read** the page | "What did the student actually write?" | Robust to messy handwriting, and *faithful to their mistakes* |
| **Judge** the maths | "Which line is the first one that's wrong?" | **Correct, every time.** A tutor that blames the wrong line destroys trust. |
| **Teach** | "What should I do *this turn* for *this* student?" | Predictable, testable, adaptive |
| **Talk** | "How do I say it to a 15-year-old?" | Warm, short, in the student's language |

Most AI tutors give all four jobs to one LLM call. That is why they print perfect solutions: an LLM asked to
"help" falls back to solving. **Margin gives each job to the tool best at it:**

- **Read:** a vision LLM, plus a **human-in-the-loop confirm step** (the student checks the transcription).
- **Judge:** **SymPy**, a computer algebra system, which proves which line is broken.
- **Teach:** a **deterministic policy in plain Python**: hint ladder, strategy switches, leak guard.
- **Talk:** a chat LLM that receives *one specific instruction* per turn.

The LLM is never trusted with correctness, and never left to decide on its own how much to reveal.

---

## 2. System overview

```mermaid
flowchart TB
    subgraph Browser["Browser (frontend/: plain HTML + JS)"]
        U[Upload photo / pick demo] --> CF[Confirm transcription]
        CF --> CH[Chat + red-pen overlay + teacher's view]
    end

    subgraph Server["FastAPI server (backend/)"]
        R["/api/read"] --> IMG[Normalise image<br/>rotate, resize, JPEG]
        IMG --> VIS[Vision LLM<br/>transcribe lines]
        IMG --> LN["lines.py<br/>find ink lines on the photo"]
        D["/api/diagnose"] --> MC["mathcheck.py (SymPy)<br/>first broken line + number test"]
        MC --> DG[Diagnosis LLM<br/>belief, hints, practice question]
        DG --> POL["tutor.py<br/>teaching policy"]
        C["/api/chat"] --> INT[Fast LLM<br/>classify student message]
        INT --> VER[SymPy<br/>verify any maths they typed]
        VER --> POL
        POL --> RSP[Chat LLM<br/>write one message]
        RSP --> GRD[Answer-leak guard]
    end

    U --> R
    CF --> D
    CH --> C
    LLM[(llm.py<br/>OpenAI-compatible client<br/>provider fallback + disk cache)]
    VIS -.-> LLM
    DG -.-> LLM
    INT -.-> LLM
    RSP -.-> LLM
```

### Request lifecycle

| Step | Endpoint | AI calls | Deterministic work |
|---|---|---|---|
| 1. Read | `POST /api/read` | 1 vision call | Fix EXIF rotation, resize to ≤1600 px, find the ink lines and snap each step to one |
| 2. Confirm | (browser) | none | The student edits any misread line. Their **mistakes are kept**. |
| 3. Diagnose | `POST /api/diagnose` | 1 diagnosis call + 1 opening message | SymPy finds the first broken line, marks later lines as "follows from the slip", computes the number test |
| 4. Each turn | `POST /api/chat` | 1 classify call + 1 reply (+1 retry if the guard fires) | SymPy checks the student's line; the policy picks the next move; the guard scans the reply |

### Modules

| File | Responsibility | Why it is separate |
|---|---|---|
| `backend/mathcheck.py` | Parse handwriting-style maths (`3(x-2)`, `x²`, `±`, `√`, "or", pairs of equations), find the first broken line, check fixes, build number tests | The part that must be *right*. It is pure and fast, needs no network, and is covered by unit tests. |
| `backend/lines.py` | Find the handwritten lines in the image (horizontal ink projection) and map steps to them | Vision models give unreliable coordinates (see §6) |
| `backend/tutor.py` | Sessions, diagnosis, **teaching policy**, leak guard, teacher's view | Teaching behaviour that can be read and tested, not hidden in a prompt |
| `backend/prompts.py` | Every prompt | One place to review and change wording |
| `backend/llm.py` | One OpenAI-compatible client: provider order, fallback on errors and rate limits, JSON repair, disk cache | Swap Groq, GitHub, OpenRouter, Ollama or any compatible API with an env var |
| `frontend/` | Upload, confirm, red-pen SVG overlay, chat, teacher's view | No build step: reviewers can read it directly |

---

## 3. Why SymPy

### The problem with letting an LLM judge maths

LLMs make arithmetic and algebra mistakes in confident, fluent language. For a tutor that is the worst possible
failure. If it tells a student a *correct* line is wrong, or misses the actual slip, the student learns the wrong
lesson and stops trusting the tool. LLM output also changes from run to run, so you can't write a test that
guarantees "line 2 is flagged".

### What SymPy gives us

**1. A proof of which line broke, not an opinion.** The core rule is simple and general:

> A correct step in solving an equation never changes the set of solutions.

So for a *solve* problem, SymPy solves the question and every line the student wrote. The **first line whose
solution set differs from the question's** is exactly where the thinking broke:

| Student's slip | Question's solutions | That line's solutions | Detected |
|---|---|---|---|
| `3(x−2) = 2x+5` → `3x − 2 = 2x + 5` (distribution) | {11} | {7} | ✅ line 1 |
| `2x² = 8x` → `2x = 8` (divided by x) | {0, 4} | {4} | ✅ a root was lost |
| `x² = 49` → `x = 7` | {−7, 7} | {7} | ✅ |
| `x/2 + x/3 = 10` → `2x/5 = 10` (added denominators) | {12} | {25} | ✅ |

The same rule covers the other problem types:
- **Simplify/evaluate problems:** each line must stay *equal to the original expression*, checked symbolically
  with a numeric fallback.
- **Pairs of linear equations**, where a single line can't be solved alone: each line must still *hold at the
  true solution*.
- **Pure arithmetic** anywhere: `3 + 36 = 37` is simply false.

**2. It knows which later lines are fine.** After the first error, each line is compared with the line before
it. If the solution set didn't change again, that line is good algebra on a wrong premise. That lets Margin say
what a good teacher says: *"Only one line broke. Everything after it was correct working."*

**3. It checks the student's fix.** When the student types `3x − 6 = 2x + 5`, SymPy confirms it is a valid line
for this question (`correct_fix`), or the final answer (`correct_final`), with no LLM opinion involved.

**4. It produces the number test with exact arithmetic.** For the "number check" strategy, SymPy finds a value
that makes one line true and the other false. It prefers **the student's own wrong answer**, so the test never
reveals the correct one:
> *Put x = 7: in your line 1 the left side is 19 and the right side is 19 ✓, but in the question the left side is
> 15 and the right side is 19 ✗.*

An LLM asked to invent such a check picked x = 2 in testing, where *both* lines were false, which proves nothing.

**5. It provides ground truth for the leak guard.** Because SymPy knows the correct answer, the guard can reliably
detect a reply that gives it away.

**6. It's free, fast, offline and testable.** It runs in-process in milliseconds, costs nothing per call, and
behaves the same every run, so the checker has unit tests that pass the same way every time.

### Alternatives we considered

| Option | Why not (for this prototype) |
|---|---|
| **LLM as the judge** ("which line is wrong?") | Unreliable and changes between runs (see above). We still use the LLM for the *why*, where its strength lies. |
| **LLM writing Python code to check** | Adds a code-execution sandbox and a second source of LLM error. SymPy does the same job directly. |
| **Wolfram Alpha API** | Strong, but paid, rate-limited, adds a network hop to every check, and is built for solving whole problems rather than comparing a student's lines. A good *addition* for geometry and trigonometry later (§5). |
| **Proof assistants (Lean etc.)** | Far too heavy for Class 10 algebra and for messy, informal student notation. |
| **Comparing the student's lines to an LLM-written solution** | Students take valid routes that differ from the model's. Checking that solution sets are unchanged accepts *any* correct method. |

### SymPy's limits, handled explicitly

- It can't judge geometry proofs, trigonometric reasoning in words, or a misremembered formula in an AP word
  problem (`a₁₀ = 3 + 10×4` is valid arithmetic).
- In those cases the LLM diagnoses alone, and the teacher's view marks the result **"AI-judged"** instead of
  "verified by SymPy", so nobody mistakes an opinion for a proof.
- Every SymPy call runs with a timeout, and an expression it can't parse is marked *unchecked*, never wrongly
  marked as an error.

---

## 4. The teaching policy

The policy lives in code (`tutor.py`), so its behaviour is the same on every model and is covered by tests. The
LLM is told *what* to do each turn ("give hint level 2", "run this number check", "decline and give the next
nudge"). It decides only *how to say it*.

```mermaid
stateDiagram-v2
    [*] --> Opening: diagnosis done
    Opening --> FixStep: praise + "I've circled line n, how did you get here?"
    state FixStep {
        [*] --> Socratic
        Socratic --> Socratic: no progress, hint ladder L1 to L3
        Socratic --> NumberCheck: wrong belief revealed or wrong attempt
        Socratic --> ConceptReset: "I don't get it" twice
        NumberCheck --> ConceptReset
        ConceptReset --> MicroSteps
        MicroSteps --> WorkedExample
        WorkedExample --> RevealLineOnly: last resort
    }
    FixStep --> Finish: SymPy says the fix is correct
    RevealLineOnly --> Finish
    Finish --> Practice: SymPy says the final answer is correct
    Practice --> Done: same-trap question solved
    Practice --> Done: still struggling, flag for the teacher
```

The key decisions, and why:

- **Explain before any hint.** The first move asks the student how they got from the previous line to the
  circled one. Their answer usually reveals the belief directly ("I divided both sides by x"), and naming your
  own mistake is the strongest learning moment.
- **Change approach instead of repeating hints.** A student who says "I don't get it" twice is not helped by a
  louder version of the same hint. The order depends on the signal. A *wrong belief* triggers cognitive conflict
  first (the number check). *Confusion* triggers a concept reset first (simpler idea, everyday example, and an
  offer to switch to Hindi or Hinglish).
- **The last resort still leaves work for the student.** Margin shows only the corrected line with its reason,
  never the final answer. The student finishes the question themselves.
- **Proof of understanding.** A new question with the *same trap* separates understanding from copying.
- **Answer-leak guard.** Every reply is scanned for the final answer and the corrected line, using SymPy's
  ground truth. Values the student wrote themselves, and the number-check value, are allowed. A leaking reply is
  rewritten once, and then replaced with a scripted hint that is itself checked.
- **Teacher's view.** Every decision is logged (strategy switches, revealed beliefs, emotions, the guard firing),
  so a teacher, or a reviewer, can audit *why* the AI did what it did.

---

## 5. Scope of work left

Ordered by impact on real students.

| # | Work | Why it matters |
|---|---|---|
| 1 | **Evaluation set of real student photos** (100–300 pages across chapters, with teacher-labelled broken lines and beliefs) | Today's evidence is generated sample pages plus manual runs. A labelled set measures reading accuracy, correct-line rate and leak rate, and catches regressions when prompts or models change. |
| 2 | **Wider maths coverage** | Trigonometric identities (SymPy can check `sin²θ + cos²θ` steps), AP/GP formula problems (check against the formula, not just the arithmetic), inequalities, surds and rationalising, coordinate geometry (distance and section formula). Geometry proofs need a different approach (§6). |
| 3 | **Student memory** | Store each student's misconceptions across questions ("divides by variables" seen 3 times). Pick practice questions by misconception and start future hints from what worked before. |
| 4 | **Multiple questions per page, crossed-out work, diagrams** | Real notebooks are messy. Needs region detection and crop-before-read. |
| 5 | **Persistence and accounts** | Sessions are kept in memory today. Needs a database, login, and storage of photos with consent. |
| 6 | **Privacy for minors** | Retention limits for photos, no training on student data without consent, and a careful choice of provider region. |
| 7 | **Voice and more languages** | Spoken hints in Hindi, Tamil, Telugu, Kannada, Marathi and Bengali, and reading regional-script handwriting. |
| 8 | **Teacher dashboard** | Group the teacher's-view outcomes by class: "12 students broke on distribution this week". |
| 9 | **Strategy experiments** | A/B test the order of strategies (number check vs concept reset first) against the practice-question pass rate. |
| 10 | **Production hardening** | Rate limiting and queues, retries with backoff, observability (tokens, latency, guard-fire rate), image upload limits, CDN. |

---

## 6. With better models, more time, or more API access

### What would change

| Upgrade | What it enables |
|---|---|
| **A stronger vision model** (e.g. Claude Sonnet/Opus 5.5 or a Gemini Flash/Pro model) | More reliable reading of messy and regional-script handwriting, and of diagrams and fractions. A model with reliable **region localisation** (accurate boxes or points on the image) would replace our ink-line heuristic and allow circling a *single term* inside a line, not just the whole line. |
| **A stronger reasoning model for diagnosis** | A finer misconception taxonomy, spotting *two* interacting misconceptions, and better analogous examples and practice questions. This is the one call per question where quality matters most and volume is lowest. |
| **Specialised OCR (e.g. Mathpix)** | Handwriting to LaTeX with high accuracy, with the LLM used only for structure. Paid per image. |
| **Wolfram Alpha or similar** | Checking geometry and trigonometry steps that SymPy can't easily verify. |
| **Speech (ASR/TTS in Indian languages)** | A student can *say* "I divided both sides by x" and hear the hint, which matters for low-literacy or low-typing users. |
| **Prompt caching** (supported by most frontier APIs) | The tutor's system prompt (question, lines, diagnosis) repeats on every turn and could be cached, cutting the input cost of chat turns substantially. |
| **Batch APIs** | Pre-generate practice questions and analogous examples for common misconceptions at about half price. |
| **More time: fine-tuning** | A small open model fine-tuned on Seekho's own labelled misconception data could handle classification and replies at a fraction of the cost, leaving large models only for reading and diagnosis. |
| **More time: rule-based fast path** | Skip the classify call when a message is plainly maths (`x = 11`) or one of the quick buttons. Classify calls are about 40% of all calls, and many of them are this simple. |

### Cost per student

**How we measured.** We ran both demo students end to end against the live models and recorded every call's
token usage (input + output, including the models' hidden reasoning tokens).

| Measured journey | Chat turns | AI calls | Input tokens | Output tokens |
|---|---|---|---|---|
| Riya (fixes it quickly) | 3 | 9 | 7,409 | 1,994 |
| Aman (stays confused) | 7 | 17 | 14,614 | 3,165 |

Split by job, averaged over the two journeys (per question):

| Job | Calls | Input tokens | Output tokens |
|---|---|---|---|
| Read the photo (vision) | 1 | 1,464 | 322 |
| Diagnosis + opening message | 2 | 1,514 | 730 |
| Tutor replies | 5 | 4,989 | 696 |
| Classifying student messages | 5 | 3,045 | 832 |

**Assumptions.**
- A student asks **10 questions per day**: half go like Riya's, half like Aman's.
- A month is 30 days.
- Prices are per 1M tokens (input / output). Groq's prices come from its API, and the others are as listed on
  the OpenRouter catalogue, both checked on **9 Dec 2026**. Buying directly from a provider can differ slightly.
- Token counts are assumed to be similar across models. In reality, image token counts and reasoning tokens vary
  by model.
- ₹ figures use **₹88 = $1** (an assumption).

| Setup | Models (read / diagnose / reply / classify) | Per question | Per student per day (10 Q) | **Per student per month** | 1,000 students per month |
|---|---|---|---|---|---|
| **A. Current build** | Qwen 3.8 27B / gpt-oss-120b / gpt-oss-120b / gpt-oss-20b (all on Groq) | $0.0064 | $0.064 | **$1.93 (≈ ₹170)** | $1,930 |
| **B. Budget frontier** | Claude Haiku 5.5 everywhere | $0.0024 | $0.024 | **$0.72 (≈ ₹63)** | $717 |
| **C. Balanced** *(recommended next step)* | Sonnet 5.5 / Sonnet 5.5 / Haiku 5.5 / Haiku 5.5 | $0.0180 | $0.180 | **$5.41 (≈ ₹476)** | $5,413 |
| **D. Premium** | Opus 5.5 / Opus 5.5 / Sonnet 5.5 / Haiku 5.5 | $0.0506 | $0.506 | **$15.18 (≈ ₹1,336)** | $15,181 |
| E. All Sonnet 5.5 | Sonnet 5.5 everywhere | $0.0478 | $0.478 | $14.35 (≈ ₹1,262) | $14,345 |
| F. All Gemini 3.8 Flash | Gemini 3.8 Flash everywhere | $0.0197 | $0.197 | $5.92 (≈ ₹521) | $5,917 |

**What the numbers say.**

- **The expensive jobs are the rare ones.** Reading and diagnosis happen *once per question*; replies and
  classification happen *every turn*. The sensible design is a **tiered setup**: the best model for reading and
  diagnosis (where an error derails everything) and a small, cheap model for the many short turns. Setup C
  follows that pattern.
- **Confused students cost about 1.5–1.7× more** (more turns). That is the right place to spend: they are the
  students who need the tutor most.
- **SymPy keeps the cost down.** Verifying answers, finding the broken line, number tests and the leak-guard
  ground truth would otherwise need extra calls to the *most expensive* model.
- **Free-tier reality.** Groq's free tier allows about 1,000 requests per day per account. At about 13 calls per
  question, that is enough for **about 7–8 students** doing 10 questions a day. It is fine for a prototype, but a
  pilot needs a paid tier.

**Levers to cut cost further (in order of effort):**
1. Rule-based fast path for plain maths and quick-button messages: skips many of the classify calls, which are
   about 40% of all calls.
2. Prompt caching of the per-question tutor context: large savings on reply input tokens.
3. Smaller images for the vision call (≤1024 px is usually enough for one page).
4. Cache diagnosis results for identical common mistakes. Many students make the *same* slip on the same
   textbook question.
5. A fine-tuned small model for classification and replies.

With levers 1–3, **setup C should come in at roughly $3–4 per student per month** (an estimate, not measured).
That keeps frontier-quality reading and diagnosis at a price that fits a consumer EdTech subscription.

---

## 7. Known trade-offs in this prototype

| Decision | Trade-off accepted |
|---|---|
| The student confirms the transcription | One extra click, in exchange for never tutoring a misread line |
| Ink-line detection instead of model boxes | Assumes one step per row, top to bottom. Works on typical notebook pages, and fails on cramped or two-column work. |
| A policy in code instead of an "agent" deciding freely | Less flexible, but predictable, testable, and the answer can't leak through clever prompting |
| In-memory sessions | Simple to run anywhere. Lost on restart. |
| OpenAI-compatible client only | Works with Groq, GitHub, OpenRouter, Ollama, vLLM and others without code changes. Provider-specific features (e.g. image pointing) would need an adapter. |
