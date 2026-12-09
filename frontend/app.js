const $ = (id) => document.getElementById(id);
const state = { sessionId: null, reading: null, check: null, errorIndex: null, busy: false };

// ------------------------------------------------------------------ helpers
async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  let body = null;
  try { body = await res.json(); } catch { /* non-JSON */ }
  if (!res.ok) throw new Error((body && body.detail) || `Request failed (${res.status})`);
  return body;
}
const jsonPost = (path, data) => api(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
});

function toast(text, ms = 7000) {
  const t = $("toast");
  t.textContent = text;
  t.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), ms);
}
function busy(on, text) {
  state.busy = on;
  $("busy").classList.toggle("hidden", !on);
  if (text) $("busy-text").textContent = text;
}
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function renderMath(el) {
  if (window.renderMathInElement) {
    try {
      window.renderMathInElement(el, { delimiters: [{ left: "$$", right: "$$", display: true }, { left: "$", right: "$", display: false }], throwOnError: false });
    } catch { /* leave as text */ }
  }
}
function formatReply(text) {
  return esc(text).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/\n/g, "<br>");
}
const language = () => $("language").value;

// ------------------------------------------------------------------ start
async function init() {
  try {
    const s = await api("/api/status");
    const p = s.providers;
    $("provider").textContent = p.length ? `AI: ${p.map((x) => x.name).join(" → ")}` : "no AI key set";
    $("provider").classList.toggle("warn", !p.length);
    if (!p.length) toast("No AI provider key found. Copy .env.example to .env and add a free GITHUB_TOKEN or GROQ_API_KEY.", 12000);
  } catch { $("provider").textContent = "server offline"; }

  try {
    const samples = await api("/api/samples");
    $("samples").innerHTML = samples.map((s) => `
      <button class="sample" data-id="${esc(s.id)}">
        <img src="${esc(s.image)}" alt="">
        <div><strong>${esc(s.title)}</strong><span>${esc(s.subtitle)}</span></div>
      </button>`).join("");
    document.querySelectorAll(".sample").forEach((b) => b.addEventListener("click", () => startRead({ sample: b.dataset.id })));
  } catch { /* samples optional */ }

  const drop = $("drop");
  $("file").addEventListener("change", (e) => e.target.files[0] && startRead({ file: e.target.files[0] }));
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => e.dataTransfer.files[0] && startRead({ file: e.dataTransfer.files[0] }));

  $("add-line").addEventListener("click", () => addLine(""));
  $("check").addEventListener("click", runDiagnosis);
  $("composer").addEventListener("submit", (e) => { e.preventDefault(); send($("msg").value); });
  document.querySelectorAll("#quick button").forEach((b) => b.addEventListener("click", () => send(b.dataset.q)));
  $("restart").addEventListener("click", () => location.reload());
}

// ------------------------------------------------------------------ 1. read the photo
async function startRead({ file, sample }) {
  const fd = new FormData();
  if (file) fd.append("file", file);
  if (sample) fd.append("sample", sample);
  busy(true, "Reading your handwriting…");
  try {
    const r = await api("/api/read", { method: "POST", body: fd });
    state.sessionId = r.session_id;
    state.reading = r.reading;
    $("photo").src = r.image;
    $("stage-upload").classList.add("hidden");
    $("stage-work").classList.remove("hidden");
    $("restart").classList.remove("hidden");
    showConfirm(r.reading, r.source);
    drawOverlay();
  } catch (e) {
    toast(e.message);
  } finally { busy(false); }
}

function showConfirm(reading, source) {
  $("confirm").classList.remove("hidden");
  $("read-source").textContent = source === "bundled" ? "AI unavailable - using the sample's reference reading" :
    (reading.legibility !== "good" ? `handwriting: ${reading.legibility}` : "");
  $("q-math").value = reading.question_math || reading.question_text || "";
  $("lines").innerHTML = "";
  reading.steps.forEach((s) => addLine(s.text));
  if (reading.unclear) toast(`I wasn't sure about: ${reading.unclear}. Please check those lines.`);
}

function addLine(text) {
  const li = document.createElement("li");
  li.innerHTML = `<div class="lrow"><input spellcheck="false" value="${esc(text)}"><button title="Remove line">×</button></div>`;
  li.querySelector("button").addEventListener("click", () => li.remove());
  $("lines").appendChild(li);
  if (!text) li.querySelector("input").focus();
}

// ------------------------------------------------------------------ 2. diagnose
async function runDiagnosis() {
  const steps = [...document.querySelectorAll("#lines input")].map((i) => i.value.trim()).filter(Boolean);
  if (!steps.length) return toast("Add at least one line of working.");
  const r = state.reading;
  // keep boxes aligned with lines the student kept
  r.steps = steps.map((t, i) => ({ ...(r.steps[i] || {}), text: t }));
  busy(true, "Finding where your thinking changed…");
  try {
    const out = await jsonPost("/api/diagnose", {
      session_id: state.sessionId, question_text: r.question_text, question_math: $("q-math").value.trim(),
      task: r.task, variables: r.variables, steps, language: language(),
    });
    state.check = out.check;
    state.errorIndex = out.error_index;
    $("confirm").classList.add("hidden");
    $("messages").innerHTML = "";
    addMessage("tutor", out.reply);
    $("composer").classList.remove("hidden");
    $("quick").classList.remove("hidden");
    $("legend").classList.remove("hidden");
    drawOverlay();
    renderTeacher(out.teacher);
    $("msg").focus();
  } catch (e) { toast(e.message); } finally { busy(false); }
}

// ------------------------------------------------------------------ red pen overlay
function wobblyEllipse(cx, cy, rx, ry) {
  // a hand-drawn loop: slightly more than one turn with a wobbly radius
  const pts = [];
  for (let i = 0; i <= 46; i++) {
    const t = (i / 40) * Math.PI * 2 - 0.4;
    const k = 1 + 0.035 * Math.sin(i * 1.7) + (i > 40 ? 0.06 : 0);
    pts.push([cx + rx * k * Math.cos(t), cy + ry * k * Math.sin(t)]);
  }
  return "M" + pts.map((p) => p.map((v) => v.toFixed(1)).join(",")).join(" L");
}

function drawOverlay() {
  const svg = $("overlay");
  svg.innerHTML = "";
  const steps = state.reading?.steps || [];
  const checkSteps = state.check?.steps || [];
  steps.forEach((s, i) => {
    const b = s.bbox;
    if (!b) return;
    const [x0, y0, x1, y1] = b;
    const st = checkSteps[i]?.status;
    const isErr = state.errorIndex === i;
    if (isErr) {
      const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
      const rx = (x1 - x0) / 2 + 22, ry = (y1 - y0) / 2 + 14;
      svg.insertAdjacentHTML("beforeend",
        `<rect class="focus" x="${x0 - 10}" y="${y0 - 6}" width="${x1 - x0 + 20}" height="${y1 - y0 + 12}" rx="8"/>
         <path class="pen" d="${wobblyEllipse(cx, cy, rx, ry)}"/>
         <path class="pen" style="animation-delay:.9s" d="M${x1 + 40},${cy - 6} q 8,-16 18,-4 q 6,10 -8,16 l 0,8 M${x1 + 50},${cy + 26} l 0,1"/>`);
    } else if (st === "ok" || st === "arith_ok") {
      const x = Math.min(x1 + 20, 975), y = (y0 + y1) / 2;
      svg.insertAdjacentHTML("beforeend", `<path class="tick" d="M${x},${y} l 8,10 l 16,-22"/>`);
    } else if (st === "follows" || (state.errorIndex != null && i > state.errorIndex && st !== "wrong")) {
      svg.insertAdjacentHTML("beforeend", `<path class="soft-tick" d="M${x0},${y1 + 4} L${x1},${y1 + 4}"/>`);
    }
  });
}

// ------------------------------------------------------------------ 3. chat
function addMessage(who, text) {
  const div = document.createElement("div");
  div.className = `msg ${who}`;
  div.innerHTML = who === "tutor" ? formatReply(text) : esc(text);
  $("messages").appendChild(div);
  renderMath(div);
  $("messages").scrollTop = $("messages").scrollHeight;
  return div;
}

async function send(text) {
  text = (text || "").trim();
  if (!text || state.busy || !state.sessionId) return;
  $("msg").value = "";
  addMessage("student", text);
  const typing = addMessage("tutor typing", "thinking about your line…");
  state.busy = true;
  try {
    const out = await jsonPost("/api/chat", { session_id: state.sessionId, message: text, language: language() });
    typing.remove();
    addMessage("tutor", out.reply);
    renderTeacher(out.teacher);
  } catch (e) {
    typing.remove();
    toast(e.message);
  } finally {
    state.busy = false;
    $("msg").focus();
  }
}

const PHASES = { fix_step: "fixing the circled line", finish: "finishing the question", practice: "practice question", done: "done ✓" };
const TYPES = {
  sign_error_transposition: "Sign error when moving a term", distribution_error: "Opening brackets (distribution)",
  illegal_division_by_variable: "Divided by a variable (lost a root)", cancelling_terms_not_factors: "Cancelled terms, not factors",
  exponent_rule: "Exponent rule", fraction_operation: "Fraction operation", arithmetic_slip: "Arithmetic slip",
  formula_misrecall: "Formula recalled wrongly", lost_root_or_incomplete: "Lost a root / incomplete",
  misread_question: "Misread the question", concept_gap: "Concept gap", other: "Other",
};

function renderTeacher(t) {
  if (!t) return;
  $("teacher").classList.remove("hidden");
  $("phase").textContent = PHASES[t.phase] || t.phase;
  const ladder = [1, 2, 3].map((l) => `<i class="${l <= t.hint_level ? "on" : ""}"></i>`).join("");
  const path = t.strategy_path.map((s) => `<span class="chip ${s === t.strategy ? "now" : ""}">${esc(s.replace("_", " "))}</span>`).join("→");
  const cls = /Understood|independently/.test(t.outcome) ? "good" : /flag|revisit|stumbled/.test(t.outcome) ? "flag" : "";
  $("teacher-body").innerHTML = `
    <dl class="grid">
      <dt>Broke at</dt><dd>${t.first_error_line ? `line ${t.first_error_line}` : "no broken line"} <span class="muted small">(${esc(t.checker_mode === "arith" ? "AI-judged" : "verified by SymPy")})</span></dd>
      <dt>Mistake type</dt><dd>${esc(TYPES[t.error_type] || t.error_type || "-")}</dd>
      <dt>Likely belief</dt><dd class="quote">“${esc(t.likely_belief || "-")}”</dd>
      <dt>Concept</dt><dd>${esc(t.concept || "-")}</dd>
      <dt>Hint ladder</dt><dd class="ladder">${ladder}<span class="muted small">&nbsp;${t.hint_level ? `hint L${t.hint_level} of 3` : "no hints yet"}</span></dd>
      <dt>Strategy</dt><dd><div class="chips">${path}</div><div class="muted small">${esc(t.strategy_label)}</div></dd>
      <dt>Struggle</dt><dd>${t.struggle} turn${t.struggle === 1 ? "" : "s"} without progress · ${t.turns} total · replies in ${esc(t.language)}</dd>
    </dl>
    <div class="outcome ${cls}">${esc(t.outcome)}</div>
    <ul class="events">${t.events.slice().reverse().map((e) => `<li><b>${esc(e.kind)}</b>${esc(e.text)}</li>`).join("")}</ul>`;
}

document.addEventListener("DOMContentLoaded", init);
