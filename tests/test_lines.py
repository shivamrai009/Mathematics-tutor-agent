import json
import os
import sys

from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
import lines  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..", "samples")
# Boxes a real vision model (Qwen on Groq) returned for these pages: wrong units, shifted by a line.
MODEL_BOXES = {"riya": [[125, 125, 415, 165], [110, 185, 385, 225], [115, 245, 210, 280]],
               "aman": [[110, 95, 300, 135], [110, 150, 580, 195], [110, 205, 250, 245], [110, 260, 200, 300]]}


def test_steps_snap_to_the_right_handwritten_lines():
    meta = json.load(open(os.path.join(ROOT, "samples.json"), encoding="utf-8"))
    for key, m in meta.items():
        img = Image.open(os.path.join(ROOT, m["image"])).convert("RGB")
        truth = [s["bbox"] for s in m["reading"]["steps"]]
        for hints in (MODEL_BOXES[key], [None] * len(truth)):
            got = lines.place_steps(img, [{"bbox": h} for h in hints])
            for g, t in zip(got, truth):
                assert abs((g[1] + g[3]) / 2 - (t[1] + t[3]) / 2) < 40, (key, g, t)
