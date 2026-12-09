"""Find where each handwritten line sits on the photo, so the red pen circles the right line.

Vision models are good at reading text but unreliable at coordinates (some answer in 0-1000,
some in pixels, some just guess). So we find the ink lines ourselves with a horizontal
projection profile and use the model's boxes only as a hint for which line is which.
"""

from __future__ import annotations

from PIL import Image


def ink_bands(img: Image.Image) -> list[tuple[int, int, int, int]]:
    """Return text-line bands as (x0, y0, x1, y1) in the image's pixel coordinates, top to bottom."""
    W, H = img.size
    scale = 800 / W if W > 800 else 1.0
    small = img.convert("L").resize((max(1, int(W * scale)), max(1, int(H * scale))))
    w, h = small.size
    px = small.load()
    values = sorted(small.getdata())
    paper = values[len(values) // 2]  # median brightness ~ paper
    threshold = min(paper - 70, 150)

    rows: list[list[int]] = []
    for y in range(h):
        xs = [x for x in range(w) if px[x, y] < threshold]
        # a row that is dark almost all the way across is a ruled line or a shadow, not writing
        rows.append([] if len(xs) > 0.6 * w else xs)

    min_ink = max(2, int(0.004 * w))
    text_rows = [len(r) >= min_ink for r in rows]
    bands = []
    y = 0
    gap = max(2, int(0.008 * h))
    while y < h:
        if not text_rows[y]:
            y += 1
            continue
        start, end, misses = y, y, 0
        while y < h and misses <= gap:
            if text_rows[y]:
                end, misses = y, 0
            else:
                misses += 1
            y += 1
        if end - start + 1 >= max(4, int(0.012 * h)):
            xs = sorted(x for r in rows[start:end + 1] for x in r)
            x0, x1 = xs[int(0.01 * len(xs))], xs[int(0.99 * len(xs)) - 1]
            bands.append((int(x0 / scale), int(start / scale), int(x1 / scale), int((end + 1) / scale)))
    return bands


def _center_y(b):
    return (b[1] + b[3]) / 2


def place_steps(img: Image.Image, steps: list[dict]) -> list[list[int] | None]:
    """Return a 0-1000 normalised box for each step (or None), snapped to real ink lines."""
    W, H = img.size
    n = len(steps)
    if not n:
        return []
    bands = ink_bands(img)
    if not bands:
        return [s.get("bbox") for s in steps]

    def norm(b):
        return [round(b[0] * 1000 / W), round(b[1] * 1000 / H), round(b[2] * 1000 / W), round(b[3] * 1000 / H)]

    if len(bands) < n:
        return [s.get("bbox") for s in steps]
    if len(bands) == n:
        return [norm(b) for b in bands]

    # More ink lines than steps (the question, notes...). Model coordinates come in unknown units
    # (0-1000, pixels, or the model's own resized image), so we only trust their RELATIVE spacing:
    # fit every run of n consecutive bands with any scale+shift and keep the best fit. Equal fits go
    # to the lowest run on the page, because the question is normally written above the working.
    model = [s.get("bbox") for s in steps]
    best_k, best_err = len(bands) - n, None
    if all(model) and n >= 2:
        ys = [(m[1] + m[3]) / 2 for m in model]
        for k in range(len(bands) - n + 1):
            cs = [_center_y(b) for b in bands[k:k + n]]
            my, mc = sum(ys) / n, sum(cs) / n
            var = sum((y - my) ** 2 for y in ys)
            a = sum((y - my) * (c - mc) for y, c in zip(ys, cs)) / var if var else 0
            if a <= 0:
                continue
            err = sum((a * (y - my) + mc - c) ** 2 for y, c in zip(ys, cs)) / n
            if best_err is None or err < best_err * 0.7 or (err <= best_err * 1.3 and k > best_k):
                best_k, best_err = k, err
    return [norm(b) for b in bands[best_k:best_k + n]]
