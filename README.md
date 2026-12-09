# Margin: an AI maths tutor that points at the line where your thinking broke

A Class 10 student uploads a photo of a maths question and their handwritten attempt. Margin does **not** print a
perfect solution. Like a good teacher with a red pen, it:

1. **reads the handwriting** and asks the student to confirm the reading,
2. **circles the one line where the thinking broke**, on the student's own photo (proved with SymPy, not guessed),
3. works out **why** they wrote that line (the belief in their head), and
4. **guides them to fix it themselves**. It changes its approach when a student stays confused, and never gives
   away the answer.

> 🎥 **Demo video (≤ 5 min):** [Watch on Google Drive](https://drive.google.com/file/d/1J3fFFWjLhYM51Ddbkzj8fR1lUpdD967p/view?usp=sharing)

| Diagnosis on the student's own page | The conversation and the teacher's view |
|---|---|
| ![Margin circles the broken line](docs/screenshot-diagnosis.png) | ![Tutor conversation](docs/screenshot-conversation.png) |

---

## Table of contents

- [Run it locally (5 minutes)](#run-it-locally-5-minutes)
- [Using the app](#using-the-app)
- [The two demo students](#the-two-demo-students)
- [Approach](#approach)
- [Project layout](#project-layout)
- [Configuration](#configuration)
- [Troubleshooting](#troubleshooting)
- [Limitations and next steps](#limitations-and-next-steps)
- [Credits](#credits)

---

## Run it locally (5 minutes)

### 1. What you need

- **Python 3.10 or newer**. Check with `python --version` (on macOS/Linux, `python3 --version`).
- **Git**
- **One free API key.** [Groq](https://console.groq.com/keys) is recommended: it's free and needs no credit card.
  Sign up, open **API Keys**, then **Create API Key**, and copy the key (it starts with `gsk_`).

### 2. Get the code

```bash
git clone https://github.com/shivamrai009/Mathematics-tutor-agent.git
cd Mathematics-tutor-agent
```

### 3. Create a virtual environment and install the dependencies

**Windows (PowerShell)**

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

> If PowerShell blocks the activate script, run
> `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, or use **Command Prompt** with `.venv\Scripts\activate.bat`.

**macOS / Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

### 4. Add your API key

Copy the example settings file:

```bash
# Windows
copy .env.example .env
# macOS / Linux
cp .env.example .env
```

Open `.env` in any editor and paste your key after the `=`, with no quotes or spaces:

```env
GROQ_API_KEY=gsk_your_key_here
```

`.env` is listed in `.gitignore`, so your key is never committed.

### 5. Start the app

```bash
python -m uvicorn main:app --app-dir backend --port 8000
```

Open **http://localhost:8000** in your browser. The badge in the top-right corner should read **"AI: groq"**.
If it reads "no AI key set", see [Troubleshooting](#troubleshooting).

### 6. (Optional) Run the tests

No API key is needed, because the tests use a scripted fake LLM:

```bash
python -m pytest -q
```

---

## Using the app

1. **Pick a demo student** (Riya or Aman) or **upload a photo** of your own notebook. On a phone, the upload
   button opens the camera.
2. **"Here's what I read":** check the transcription and correct any line the AI misread. Your mistakes are kept
   exactly as you wrote them. Click **Yes, check my work**.
3. The broken line gets a **red-pen circle**, correct lines get **green ticks**, and lines that are good algebra
   built on the slip get a **grey underline**.
4. **Chat with Margin.** Type your thinking or a corrected line (e.g. `3x - 6 = 2x + 5`), or use the quick
   buttons: *I don't get it*, *Give me a hint*, *Just tell me the answer*, *Samajh nahi aaya*.
5. Use **Reply in** (top right) to switch between English, Hinglish and Hindi. With **Auto**, Margin replies in
   the student's language.
6. The **Teacher's view** panel shows what the AI is doing: the broken line, the student's likely belief, the
   hint level, the approaches it has tried, and the outcome.

**Tips for your own photos:** write the question at the top and one step per line, top to bottom, in dark ink,
and photograph the page straight on in good light.

---

## The two demo students

Both pages are in [`samples/`](samples/).

| | 🟢 Riya: gets it quickly | 🔴 Aman: stays confused |
|---|---|---|
| Question | `3(x − 2) = 2x + 5` | `2x² = 8x` |
| Their slip | Line 1: `3x − 2 = 2x + 5` (the 3 multiplied only the x) | Line 2: `2x = 8` "dividing both sides by x", which loses `x = 0` |
| What Margin does | Circles line 1 and asks how she opened the bracket. Runs a number check with **her own answer**: x = 7 fits her line 1 but not the question. She writes `3x − 6 = 2x + 5` (checked by SymPy), finishes with `x = 11`, then gets a practice question with the same trap. | Number check (x = 0 fits line 1 but not line 2) → "I don't get it" → **concept reset** (zero-product idea, with an offer to switch to Hinglish) → **micro-steps** → **worked example with different numbers** → as a last resort, shows **only** `2x(x − 4) = 0`. He finishes alone, and the teacher's view flags the concept for revision. |
| Teacher's view outcome | *Understood: fixed it and solved a new question with the same trap* | *Needed the corrected line shown. Flag the concept for the teacher.* |

**Script for trying them yourself**

- **Riya:** `I multiplied 3 with x and then wrote -2`, then `3x - 6 = 2x + 5`, then `x = 11`.
- **Aman:** `I divided both sides by x`, then `I don't get it`, then `still don't understand`, then `x = 4`,
  then `just tell me the answer`, then `samajh nahi aaya yaar`, then `2x(x-4) = 0, so x = 0 or x = 4`.

**More questions that work well** (each has a known trap the checker catches):
`5x − 7 = 3x + 9` (sign when moving terms), `x/2 + x/3 = 10` (adding fractions), `x² = 49` (forgetting −7),
`x² − 7x + 12 = 0` (factor signs), `2x² − 5x + 3 = 0` (quadratic formula), `x + y = 7, x − y = 1`
(pair of linear equations), and *simplify* `(x + 3)² − x²` (writing (a + b)² as a² + b²).

---

## Approach

> 📐 The full design rationale, including why SymPy, the scope of work left, upgrade paths and **cost per
> student**, is in **[ARCHITECTURE.md](ARCHITECTURE.md)**.

### The core idea: the AI that reads and talks is not the one that judges the maths

LLMs are good at reading handwriting and at talking. They are unreliable at deciding whether a line of algebra is
correct, and at not blurting out the answer. Margin uses each tool only for what it is good at:

```mermaid
flowchart LR
    A[Photo] --> B[Vision LLM<br/>reads the lines]
    B --> C[Student confirms<br/>the reading]
    C --> D[SymPy checker<br/>finds the first broken line]
    A --> L[Image processing<br/>finds where each line sits]
    D --> E[LLM diagnosis<br/>the belief behind it + hint ladder]
    E --> F{Teaching policy<br/>in plain code}
    F --> G[Chat LLM writes<br/>one short message]
    G --> H[Answer-leak guard]
    H --> S[Student replies]
    S --> V[SymPy checks<br/>their fix]
    V --> F
```

| Job | Done by |
|---|---|
| Read the handwritten page into separate lines | Vision LLM. The student confirms the reading, so a misread digit can't send the tutor the wrong way. |
| Find the **first** broken line | **SymPy.** Every correct line of a *solve* problem must keep the same solution set as the question. The first line that changes it is where the thinking broke. For *simplify* problems, every line must stay equal to the original expression. For pairs of equations, every line must still hold at the true solution. |
| Find where that line sits on the photo | **Image processing** (`backend/lines.py`). Vision models give unreliable coordinates, so Margin finds the ink lines itself and uses the model's boxes only for their relative spacing. |
| Explain *why* the student wrote it | LLM diagnosis: the misconception type, the student's likely belief, a 3-step hint ladder, and a practice question with the same trap |
| Decide *how* to teach this turn | **A teaching policy in plain code** (`backend/tutor.py`), so the behaviour is predictable and testable |
| Write the message | Chat LLM, following the policy's instruction for that turn |
| Check every fix the student types | **SymPy:** "is `3x − 6 = 2x + 5` a valid line for this question? Is it the final answer?" |

### The teaching policy

- **The student explains first.** The first message praises something specific, says "I've circled line *n*",
  and asks how they got there. The student explains their thinking before getting any hint.
- **Hint ladder:** L1 is a pointed question, L2 is a tiny example with *different* numbers, and L3 is a
  fill-in-the-blank version of the line.
- **Changing approach instead of repeating hints.** After two "I don't get it"s in a row, or once the ladder runs
  out, Margin switches approach. The order depends on the signal:
  - **number check:** SymPy computes a value that makes one line true and the other false. It prefers the
    student's *own* wrong answer, so the test never reveals the correct one.
  - **concept reset:** the underlying idea with an everyday example and a tiny warm-up question, plus an offer to
    switch to Hindi or Hinglish.
  - **micro-steps:** yes/no questions, one piece at a time.
  - **worked parallel example:** the same kind of step, fully worked with different numbers.
  - **last resort:** show **only** the corrected line with its reason. The student still has to finish alone.
- **The answer is never given away.** Every reply is checked for the final answer and the corrected line before
  the student sees it, and a reply that reveals either is rewritten. Numbers the student wrote themselves, and the
  number-check value, are allowed. "Just tell me the answer" gets a kind no and the next hint.
- **Proof of understanding.** After the fix, the student gets a new question with the same trap. Solving it shows
  they understood rather than copied.
- **Language and mood.** Replies follow the student's language (English, Hindi, or Hinglish typed in English
  letters). When the student sounds frustrated, Margin acknowledges it first.
- **Teacher's view.** A live log of the diagnosis, the hint levels, the approaches tried, and the outcome, such
  as *"Needed the corrected line shown. Flag the concept for the teacher."*

---

## Project layout

```
backend/
  main.py        FastAPI app: /api/read, /api/diagnose, /api/chat; serves the frontend
  mathcheck.py   SymPy checker: parses handwriting-style maths, finds the first broken line,
                 checks fixes, builds the number test
  lines.py       finds the handwritten lines on the photo so the red pen circles the right one
  tutor.py       sessions, diagnosis, the teaching policy, the answer-leak guard, the teacher's view
  prompts.py     every prompt in one place
  llm.py         one OpenAI-compatible client with provider fallback and a disk cache
frontend/        plain HTML/CSS/JS, no build step: red-pen overlay, confirm step, chat, teacher's view
samples/         the two demo students' pages + reference transcriptions
tests/           checker, line placement, and both student journeys against a scripted fake LLM
tools/           make_samples.py: regenerates the sample pages (uses Windows handwriting fonts)
docs/            screenshots
```

---

## Configuration

Everything is set in `.env` (see [`.env.example`](.env.example)).

| Variable | Purpose |
|---|---|
| `GROQ_API_KEY` | **Recommended.** Free Groq key. Models: Qwen 3.8 27B (vision), gpt-oss-120b (diagnosis + tutor), gpt-oss-20b (classifying messages) |
| `GITHUB_TOKEN` | Optional. GitHub Models (fine-grained token with the **Models** permission) |
| `OPENROUTER_API_KEY` | Optional. OpenRouter `:free` models |
| `CUSTOM_API_KEY`, `CUSTOM_BASE_URL`, `CUSTOM_VISION_MODEL`, `CUSTOM_CHAT_MODEL` | Any OpenAI-compatible server, e.g. a local [Ollama](https://ollama.com) running `qwen2.5vl` |
| `LLM_PROVIDERS` | The order providers are tried in (default `groq,github,openrouter,custom`). If one fails or is rate-limited, the next is used. |
| `GROQ_VISION_MODEL`, `GROQ_CHAT_MODEL`, `GROQ_FAST_MODEL` (and `GITHUB_…`, `OPENROUTER_…`) | Override a provider's models |
| `LLM_CACHE` | `1` (default) caches identical LLM calls in `.cache/`, which helps with rate limits and repeated demo takes. `0` turns it off. |
| `REASONING_EFFORT` | Reasoning effort for gpt-oss models (`low` by default, for speed) |

---

## Troubleshooting

| Problem | Fix |
|---|---|
| Badge says **"no AI key set"** | `.env` is missing or the key line is empty. The file must be named exactly `.env`, sit in the project root, and contain `GROQ_API_KEY=gsk_...`. Save it and restart the server. |
| Error **"All providers failed"** | The message names each provider's error. `401` means a wrong key. `404 model … does not exist` means the provider renamed a model: set e.g. `GROQ_VISION_MODEL=` to a current one from `https://api.groq.com/openai/v1/models`. |
| **429 / rate limit** | Groq's free tier allows about 1,000 requests a day and a few thousand tokens a minute per model. Wait a minute, or add a second provider key. |
| GitHub Models replies with just "OK" | Some networks intercept `models.github.ai`. Use Groq instead. |
| `python` not found on Windows | Install Python from python.org and tick **"Add python.exe to PATH"**, or use `py -m venv .venv`. |
| Port 8000 already in use | Run with `--port 8001` and open http://localhost:8001. |
| The red circle is on the wrong line | Retake the photo with one step per line and the question at the top. The broken line is also named in the chat and in the teacher's view. |

---

## Limitations and next steps

- SymPy verifies **solve**, **simplify** and **evaluate** problems: linear equations, quadratics, pairs of
  linear equations, and pure arithmetic slips anywhere. For other problems (AP formulas, geometry, word problems)
  the LLM judges the lines, and the teacher's view marks the result as *AI-judged*.
- Line placement assumes one line of working per row, top to bottom.
- Sessions are kept in memory. A real product would keep each student's misconception history across questions
  and adapt future practice to it.
- Next: voice replies in regional languages, and a misconception profile that follows the student from question
  to question.

---

## Credits

- [FastAPI](https://fastapi.tiangolo.com/), [Uvicorn](https://www.uvicorn.org/), [SymPy](https://www.sympy.org/),
  [Pillow](https://python-pillow.org/), [OpenAI Python SDK](https://github.com/openai/openai-python) (used as a
  generic OpenAI-compatible client), [python-dotenv](https://github.com/theskumar/python-dotenv),
  [pytest](https://pytest.org/)
- [KaTeX](https://katex.org/) renders maths in the chat. Fonts: [Inter](https://rsms.me/inter/) and
  [Kalam](https://fonts.google.com/specimen/Kalam) (Google Fonts)
- Models via [Groq](https://groq.com/): Qwen 3.8 27B (Alibaba Cloud), gpt-oss-120b / gpt-oss-20b (OpenAI)
- Built with help from Claude Code (an AI coding assistant), as allowed by the brief. All design and code are
  original to this project.
