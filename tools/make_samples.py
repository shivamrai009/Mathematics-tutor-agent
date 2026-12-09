"""Generate the two demo notebook photos (and their reference transcriptions).

Uses Windows' handwriting-style fonts (Segoe Print / Ink Free). The generated files
are committed in samples/, so you only need this script to change the samples.
For the real demo, photograph your own handwritten attempts too.

    python tools/make_samples.py
"""

import json
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "samples"
FONTS = Path("C:/Windows/Fonts")

SAMPLES = {
    "riya": {
        "title": "Riya - gets it quickly",
        "subtitle": "Linear equation, slips while opening a bracket",
        "question": "Q3. Solve for x :  3(x - 2) = 2x + 5",
        "question_math": "3(x - 2) = 2x + 5",
        "task": "solve",
        "variables": ["x"],
        "lines": ["3x - 2 = 2x + 5", "3x - 2x = 5 + 2", "x = 7"],
        "font": "segoepr.ttf",
        "seed": 3,
    },
    "aman": {
        "title": "Aman - stays confused",
        "subtitle": "Quadratic, divides both sides by x",
        "question": "Q5. Solve for x :  2x² = 8x",
        "question_math": "2x^2 = 8x",
        "task": "solve",
        "variables": ["x"],
        "lines": ["2x² = 8x", "2x = 8   (dividing both sides by x)", "x = 8/2", "x = 4"],
        "math_lines": ["2x^2 = 8x", "2x = 8", "x = 8/2", "x = 4"],
        "notes": ["", "dividing both sides by x", "", ""],
        "font": "Inkfree.ttf",
        "seed": 11,
    },
}


def paper(w, h):
    img = Image.new("RGB", (w, h), (250, 248, 240))
    d = ImageDraw.Draw(img)
    for y in range(140, h, 70):
        d.line([(0, y), (w, y)], fill=(178, 205, 230), width=2)
    d.line([(110, 0), (110, h)], fill=(232, 150, 150), width=3)
    return img


def render(key, spec):
    rnd = random.Random(spec["seed"])
    w, h = 1400, 140 + 70 * (len(spec["lines"]) + 2)
    img = paper(w, h)
    d = ImageDraw.Draw(img)
    qfont = ImageFont.truetype(str(FONTS / "segoeui.ttf"), 40)
    d.text((140, 70), spec["question"], font=qfont, fill=(40, 40, 40))
    font = ImageFont.truetype(str(FONTS / spec["font"]), 46)
    boxes = []
    for i, line in enumerate(spec["lines"]):
        y = 140 + 70 * (i + 1) - 58 + rnd.randint(-4, 4)
        x = 160 + rnd.randint(-10, 25)
        layer = Image.new("RGBA", (w, 120), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        ld.text((x, 20), line, font=font, fill=(25, 45, 140, 255))
        bb = ld.textbbox((x, 20), line, font=font)
        layer = layer.rotate(rnd.uniform(-1.2, 1.2), resample=Image.BICUBIC, center=(x, 60))
        img.paste(layer, (0, y - 20), layer)
        boxes.append([bb[0] - 8, y + (bb[1] - 20) - 8, bb[2] + 8, y + (bb[3] - 20) + 8])
    img = img.filter(ImageFilter.GaussianBlur(0.6))
    # slight perspective-ish rotation so it looks like a phone photo
    img = img.rotate(-0.8, resample=Image.BICUBIC, expand=False, fillcolor=(235, 233, 225))
    name = f"{key}.jpg"
    img.save(OUT / name, quality=88)
    math_lines = spec.get("math_lines", spec["lines"])
    notes = spec.get("notes", [""] * len(math_lines))
    reading = {
        "question_text": spec["question"],
        "question_math": spec["question_math"],
        "task": spec["task"],
        "variables": spec["variables"],
        "steps": [{"text": t, "note": n,
                   "bbox": [round(b[0] * 1000 / w), round(b[1] * 1000 / h), round(b[2] * 1000 / w),
                            round(b[3] * 1000 / h)]}
                  for t, n, b in zip(math_lines, notes, boxes)],
        "legibility": "good",
        "unclear": "",
    }
    return {"title": spec["title"], "subtitle": spec["subtitle"], "image": name, "reading": reading}


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    meta = {k: render(k, v) for k, v in SAMPLES.items()}
    (OUT / "samples.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    print("wrote", ", ".join(m["image"] for m in meta.values()))
