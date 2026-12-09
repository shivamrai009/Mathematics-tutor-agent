"""Margin - an AI maths tutor that points at the line where your thinking broke.

Run:  uvicorn main:app --app-dir backend --reload   (then open http://localhost:8000)
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

import lines  # noqa: E402
import llm  # noqa: E402  (after load_dotenv so keys are visible)
import tutor  # noqa: E402

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("margin")

SAMPLES_DIR = ROOT / "samples"
FRONTEND_DIR = ROOT / "frontend"

app = FastAPI(title="Margin - AI maths tutor")


def _load_samples() -> dict:
    f = SAMPLES_DIR / "samples.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def _prepare_image(raw: bytes) -> tuple[str, Image.Image]:
    """Fix phone rotation, shrink to <=1600px and re-encode, so every provider accepts it
    and the boxes the model returns line up with the image the browser shows."""
    try:
        img = Image.open(io.BytesIO(raw))
        img = ImageOps.exif_transpose(img).convert("RGB")
    except Exception as exc:
        raise HTTPException(400, f"Could not open that image: {exc}") from exc
    img.thumbnail((1600, 1600))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode(), img


def _get(session_id: str) -> tutor.Session:
    s = tutor.SESSIONS.get(session_id)
    if not s:
        raise HTTPException(404, "Session expired - please upload the photo again.")
    return s


@app.exception_handler(llm.LLMError)
async def _llm_error(_, exc: llm.LLMError):
    log.error("LLM error: %s", exc)
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.get("/api/status")
def status():
    return llm.status()


@app.get("/api/samples")
def samples():
    return [{"id": k, "title": v["title"], "subtitle": v["subtitle"], "image": f"/samples/{v['image']}"}
            for k, v in _load_samples().items()]


@app.post("/api/read")
async def read(file: UploadFile | None = File(None), sample: str | None = Form(None)):
    s = tutor.new_session()
    bundled = None
    if sample:
        meta = _load_samples().get(sample)
        if not meta:
            raise HTTPException(404, "Unknown sample")
        raw = (SAMPLES_DIR / meta["image"]).read_bytes()
        bundled = meta.get("reading")
    elif file is not None:
        raw = await file.read()
        if len(raw) > 15 * 1024 * 1024:
            raise HTTPException(413, "Image too large (max 15 MB)")
    else:
        raise HTTPException(400, "Upload a photo or choose a sample")

    data_url, img = _prepare_image(raw)
    source = "vision"
    try:
        reading = tutor.read_photo(s, data_url)
        if not reading["steps"] and bundled:
            raise llm.LLMError("vision model returned no lines")
    except llm.LLMError:
        if not bundled:
            raise
        # Samples ship with a reference transcription so the demo still runs on a bad network day.
        s.image_data_url = data_url
        reading = tutor.normalise_reading(bundled)
        source = "bundled"
    try:
        for st, box in zip(reading["steps"], lines.place_steps(img, reading["steps"])):
            st["bbox"] = box
    except Exception as exc:  # the overlay is a nicety; never fail the request over it
        log.warning("line placement failed: %s", exc)
    s.reading = reading
    return {"session_id": s.id, "image": data_url, "reading": reading, "source": source}


class DiagnoseIn(BaseModel):
    session_id: str
    question_text: str = ""
    question_math: str = ""
    task: str = "solve"
    variables: list[str] = []
    steps: list[str]
    language: str = "auto"


@app.post("/api/diagnose")
def diagnose(body: DiagnoseIn):
    s = _get(body.session_id)
    s.language_pref = body.language
    s.language = body.language if body.language in ("en", "hi", "hinglish") else "en"
    reply = tutor.diagnose(s, body.question_text, body.question_math, body.task, body.variables, body.steps)
    return {"reply": reply, "check": s.check.to_dict() if s.check else None,
            "error_index": s.error_index, "teacher": tutor.teacher_view(s)}


class ChatIn(BaseModel):
    session_id: str
    message: str
    language: str = "auto"


@app.post("/api/chat")
def chat(body: ChatIn):
    s = _get(body.session_id)
    if body.language != s.language_pref:
        s.language_pref = body.language
        if body.language in ("en", "hi", "hinglish"):
            s.language = body.language
    msg = body.message.strip()[:1000]
    if not msg:
        raise HTTPException(400, "Empty message")
    reply = tutor.chat(s, msg)
    return {"reply": reply, "phase": s.phase, "teacher": tutor.teacher_view(s)}


app.mount("/samples", StaticFiles(directory=SAMPLES_DIR), name="samples")


@app.get("/")
def index():
    return FileResponse(FRONTEND_DIR / "index.html")


app.mount("/", StaticFiles(directory=FRONTEND_DIR), name="frontend")
