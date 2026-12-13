"""Letterhead analysis.

Reads the doctor's blank letterhead image once and works out:
  * where its pre-printed fields are (Patient Name, Age/Sex, Date ...) and the underline to write on,
    so the bot can fill them in instead of printing its own duplicate patient strip;
  * where the free body area starts/ends (below the header/form block, above the footer artwork);
  * whether there is a pre-printed Rx symbol on the left (body is then indented to sit beside it).

All coordinates are normalised to 0..1 of the page (y measured from the TOP), because the letterhead
is stretched over the full A4 page when rendered.  The result is cached next to the image as
`<image>.layout.json`.  If anything fails the caller falls back to the HEADER/FOOTER_FRACTION settings.
"""
from __future__ import annotations

import gc
import json
import logging
import re
from pathlib import Path

import numpy as np
from PIL import Image

log = logging.getLogger("rxbot.layout")

VERSION = 2
MAX_SIDE = 1800  # OCR is run on a downscaled copy

# normalised label (letters and '/' only) -> field key.  Order matters (first match wins).
_FIELD_PATTERNS = [
    ("age_sex", r"(age/sex|sex/age|age/gender|gender/age|agesex)"),
    ("patient_name", r"(patientname|patientsname|nameofpatient|nameofthepatient|name)"),
    ("patient_id", r"(patientid(opt)?|uhid|opno|mrno)"),
    ("age", r"age(yrs|years)?"),
    ("sex", r"(sex|gender)"),
    ("date", r"date"),
    ("phone", r"(mobile|phone|contact|mob)(no|number)?"),
]


class _Box:
    __slots__ = ("text", "x0", "y0", "x1", "y1")

    def __init__(self, text, pts):
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        self.text, self.x0, self.y0, self.x1, self.y1 = text, min(xs), min(ys), max(xs), max(ys)

    @property
    def cy(self):
        return (self.y0 + self.y1) / 2


def _ocr(image_path: str) -> list[_Box]:
    from rapidocr_onnxruntime import RapidOCR  # imported lazily: heavy, and optional
    engine = RapidOCR()
    try:
        res, _ = engine(image_path)
    finally:
        del engine
        gc.collect()
    return [_Box(t, b) for b, t, _c in (res or [])]


def _runs(mask_1d: np.ndarray, min_len: int, merge_gap: int) -> list[list[int]]:
    """Runs of True in a 1-D mask, joined across small gaps, dropping runs shorter than min_len."""
    runs, start = [], None
    for i, v in enumerate(mask_1d):
        if v and start is None:
            start = i
        elif not v and start is not None:
            runs.append([start, i - 1])
            start = None
    if start is not None:
        runs.append([start, len(mask_1d) - 1])
    merged: list[list[int]] = []
    for r in runs:
        if merged and r[0] - merged[-1][1] <= merge_gap:
            merged[-1][1] = r[1]
        else:
            merged.append(r)
    return [r for r in merged if r[1] - r[0] + 1 >= min_len]


def _classify(text: str) -> str | None:
    norm = re.sub(r"[^a-z/]", "", text.lower())
    if not norm or len(norm) > 24:
        return None
    for key, pat in _FIELD_PATTERNS:
        if re.fullmatch(pat, norm):
            return key
    return None


def _label_right_edge(b: _Box) -> float:
    """OCR sometimes returns 'Date:_____' as one box; estimate where the label text itself ends."""
    core = re.sub(r"[_\s.\-]+$", "", b.text)
    if not b.text:
        return b.x1
    return b.x0 + (b.x1 - b.x0) * (len(core) / len(b.text))


def analyze(image_path: str | Path) -> dict:
    img = Image.open(image_path).convert("L")
    if max(img.size) > MAX_SIDE:
        s = MAX_SIDE / max(img.size)
        img = img.resize((round(img.width * s), round(img.height * s)), Image.LANCZOS)
    tmp = Path(image_path).with_suffix(".ocr.png")
    img.save(tmp)
    try:
        boxes = _ocr(str(tmp))
    finally:
        tmp.unlink(missing_ok=True)

    W, H = img.size
    arr = np.asarray(img).astype(np.int16)
    paper = float(np.median(arr))
    ink = arr < paper - 70                      # strong marks only: ignores paper texture / watermarks
    ink[:, : int(0.02 * W)] = False             # scan shadows at the edges
    ink[:, int(0.98 * W):] = False
    ink[: int(0.005 * H), :] = False
    ink[int(0.995 * H):, :] = False

    # ---- 1. pre-printed fields -------------------------------------------------------------
    fields: dict[str, dict] = {}
    for b in boxes:
        key = _classify(b.text)
        if not key or key in fields or b.cy > 0.6 * H:
            continue
        right = _label_right_edge(b)
        # next obstacle on the same row (another label) limits the writable width
        limit = 0.97 * W
        for o in boxes:
            if o is b:
                continue
            overlap = min(b.y1, o.y1) - max(b.y0, o.y0)
            if o.x0 >= right and overlap > 0.4 * (b.y1 - b.y0):
                limit = min(limit, o.x0)
        x0, x1 = int(right + 0.006 * W), int(limit - 0.006 * W)
        if x1 - x0 < 0.05 * W:
            continue
        y_lo, y_hi = int(b.cy), min(H - 1, int(b.y1 + 0.012 * H))
        band = ink[y_lo:y_hi, x0:x1]
        base, segs = None, []
        if band.size:
            counts = band.sum(axis=1)
            r = int(counts.argmax())
            if counts[r] >= 0.25 * (x1 - x0):  # a real underline
                base = y_lo + r
                row = band[max(r - 1, 0): r + 2].any(axis=0)
                segs = [[x0 + a, x0 + z] for a, z in _runs(row, max(8, int(0.012 * W)), max(2, int(0.003 * W)))]
        if not segs:
            base = int(b.y1 - 0.15 * (b.y1 - b.y0))   # no underline: write right after the label
            segs = [[x0, x1]]
        fields[key] = {
            "x0": segs[0][0] / W, "x1": segs[-1][1] / W, "y": base / H,
            "label_h": (b.y1 - b.y0) / H,
            "segments": [[a / W, z / W] for a, z in segs],
        }

    # ---- 2. body area from the ink profile -------------------------------------------------
    rows = ink.any(axis=1)
    gap = max(3, int(0.008 * H))
    bands, start, last = [], None, None
    for i, v in enumerate(rows):
        if v:
            if start is None:
                start = i
            elif i - last > gap:
                bands.append((start, last))
                start = i
            last = i
    if start is not None:
        bands.append((start, last))

    def extent(a, z):
        cols = np.where(ink[a: z + 1].any(axis=0))[0]
        return (cols.min(), cols.max()) if cols.size else (0, 0)

    wide_top = [(a, z) for a, z in bands if a < 0.42 * H and extent(a, z)[1] - extent(a, z)[0] > 0.3 * W]
    body_top = max((z for _a, z in wide_top), default=0) / H
    body_bottom = min((a for a, _z in bands if a > 0.70 * H), default=H) / H

    has_rx, body_left = False, 0.0
    for a, z in bands:
        lo, hi = extent(a, z)
        if body_top * H - 0.01 * H <= a <= body_top * H + 0.15 * H and hi < 0.3 * W and hi - lo < 0.25 * W:
            has_rx = True
            body_left = max(body_left, hi / W + 0.03)
    for b in boxes:  # OCR hint for a printed Rx symbol
        if re.sub(r"[^A-Za-z℞/]", "", b.text).lower() in ("r", "rx", "℞", "r/") and b.x1 < 0.3 * W and b.y0 > body_top * H - 0.02 * H:
            has_rx = True
            body_left = max(body_left, b.x1 / W + 0.03)

    ok = 0.0 <= body_top <= 0.55 and (body_bottom - body_top) >= 0.3
    return {
        "version": VERSION,
        "fields": fields,
        "body_top": round(body_top, 4) if ok else None,
        "body_bottom": round(body_bottom, 4) if ok else None,
        "body_left": round(body_left, 4),
        "has_rx": has_rx,
    }


def get_layout(letterhead_path: str | Path | None) -> dict | None:
    """Cached analysis; returns None if it can't be done (caller then uses the fixed fractions)."""
    if not letterhead_path:
        return None
    p = Path(letterhead_path)
    if not p.exists():
        return None
    side = p.with_name(p.name + ".layout.json")
    try:
        if side.exists():
            lay = json.loads(side.read_text())
            if lay.get("version") == VERSION:
                return lay
        lay = analyze(p)
        side.write_text(json.dumps(lay))
        log.info("letterhead layout: fields=%s body_top=%s body_bottom=%s rx=%s",
                 list(lay["fields"]), lay["body_top"], lay["body_bottom"], lay["has_rx"])
        return lay
    except Exception:
        log.exception("letterhead analysis failed; using fixed header/footer fractions")
        return None


def describe(lay: dict | None) -> str:
    if not lay or not lay.get("fields"):
        return ""
    names = {"patient_name": "patient name", "age_sex": "age/sex", "age": "age", "sex": "sex",
             "date": "date", "phone": "phone"}
    found = [names[k] for k in lay["fields"] if k in names]
    return ", ".join(found)
