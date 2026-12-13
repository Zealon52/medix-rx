"""Render the prescription PDF on the doctor's own letterhead, with their stamp/signature."""
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import (BaseDocTemplate, Frame, Image, KeepTogether, PageTemplate,
                                Paragraph, Spacer, Table, TableStyle)

from . import layout as lh
from .config import settings

W, H = A4
MARGIN_X = 16 * mm

_ss = getSampleStyleSheet()
BODY = ParagraphStyle("body", parent=_ss["Normal"], fontName="Helvetica", fontSize=10, leading=13)
SMALL = ParagraphStyle("small", parent=BODY, fontSize=8, leading=10, textColor=colors.HexColor("#555555"))
H2 = ParagraphStyle("h2", parent=BODY, fontName="Helvetica-Bold", fontSize=10.5, spaceBefore=6, spaceAfter=2,
                    textColor=colors.HexColor("#1f3b5c"))
RX = ParagraphStyle("rx", parent=BODY, fontName="Helvetica-Bold", fontSize=18, leading=20, spaceBefore=4)
RIGHT = ParagraphStyle("right", parent=BODY, alignment=TA_RIGHT)


def make_stamp_transparent(src: str | Path, dest: str | Path) -> Path:
    """Phone photos of a stamp have a white/grey paper background; knock it out so the
    stamp sits naturally on the letterhead."""
    img = PILImage.open(src).convert("RGBA")
    px = img.load()
    for y in range(img.height):
        for x in range(img.width):
            r, g, b, a = px[x, y]
            if r > 200 and g > 200 and b > 200:  # near-white -> transparent
                px[x, y] = (r, g, b, 0)
    bbox = img.getbbox()
    if bbox:
        img = img.crop(bbox)
    dest = Path(dest).with_suffix(".png")
    img.save(dest)
    return dest


def _p(text, style=BODY):
    return Paragraph(escape(str(text)), style)


def _bullets(items):
    return [_p(f"\u2022 {i}") for i in items if str(i).strip()]


INK = colors.HexColor("#14213d")


def _put(c, fld: dict, text: str, parts: list[str] | None = None, size: float = 10.5):
    """Write `text` on a pre-printed field's underline (parts = one string per blank segment)."""
    if not text:
        return
    y = H - fld["y"] * H + 2.2
    c.setFillColor(INK)
    segs = fld["segments"]
    if parts and len(segs) == len(parts):
        c.setFont("Helvetica", size)
        for (a, z), t in zip(segs, parts):
            c.drawCentredString((a + z) / 2 * W, y, t)
        return
    a, z = segs[0][0] * W, segs[-1][1] * W
    while stringWidth(text, "Helvetica", size) > (z - a - 4) and size > 6.5:
        size -= 0.5
    c.setFont("Helvetica", size)
    c.drawString(a + 3, y, text)


def _fill_printed_fields(c, lay: dict, visit: dict, now: datetime):
    f = lay["fields"]
    hs = sorted(v["label_h"] for v in f.values())
    size = max(9.5, min(12.0, hs[len(hs) // 2] * H * 0.62))   # one consistent size for all fields
    if "patient_name" in f:
        _put(c, f["patient_name"], visit.get("patient_name") or "", size=size)
    age, sex = visit.get("patient_age") or "", visit.get("patient_sex") or ""
    if "age_sex" in f:
        _put(c, f["age_sex"], " / ".join(x for x in (age, sex) if x), size=size)
    else:
        if "age" in f:
            _put(c, f["age"], age, size=size)
        if "sex" in f:
            _put(c, f["sex"], sex, size=size)
    if "date" in f:
        _put(c, f["date"], now.strftime("%d/%m/%Y"), [now.strftime("%d"), now.strftime("%m"), now.strftime("%Y")], size)
    if "phone" in f:
        _put(c, f["phone"], visit.get("patient_phone") or "", size=size)


def build_prescription_pdf(doctor: dict, visit: dict, rx: dict, out_path: str | Path) -> Path:
    out_path = Path(out_path)
    letterhead = doctor.get("letterhead_path")
    lay = lh.get_layout(letterhead) if letterhead and settings.LETTERHEAD_AUTODETECT else None
    fields = (lay or {}).get("fields", {})
    now = datetime.now()
    if lay and lay.get("body_top") is not None:
        top_reserved = H * lay["body_top"] + 2 * mm
        bottom_reserved = H * (1 - lay["body_bottom"])
    else:
        top_reserved = H * settings.HEADER_FRACTION if letterhead else 38 * mm
        bottom_reserved = H * settings.FOOTER_FRACTION if letterhead else 12 * mm
    left = max(MARGIN_X, (lay or {}).get("body_left", 0) * W)

    def on_page(c, d):
        if letterhead and Path(letterhead).exists():
            c.drawImage(letterhead, 0, 0, W, H, preserveAspectRatio=False, mask="auto")
            if fields:
                _fill_printed_fields(c, lay, visit, now)
        else:  # fallback text header if no letterhead was uploaded
            c.setFont("Helvetica-Bold", 15)
            c.drawString(MARGIN_X, H - 20 * mm, f"Dr. {doctor.get('name', '')}")
            c.setFont("Helvetica", 9)
            c.drawString(MARGIN_X, H - 26 * mm, f"{doctor.get('qualification', '')}  |  Reg. No. {doctor.get('reg_no', '')}")
            c.drawString(MARGIN_X, H - 31 * mm, doctor.get("clinic", "") or "")
            c.line(MARGIN_X, H - 34 * mm, W - MARGIN_X, H - 34 * mm)
        c.setFont("Helvetica", 7)
        c.setFillColor(colors.HexColor("#777777"))
        c.drawString(MARGIN_X, bottom_reserved + 3 * mm, f"{visit['id']}  \u00b7  Page {d.page}")

    frame = Frame(left, bottom_reserved + 8 * mm, W - left - MARGIN_X,
                  H - top_reserved - bottom_reserved - 10 * mm, id="body", showBoundary=0)
    doc = BaseDocTemplate(str(out_path), pagesize=A4, title=f"Prescription {visit['id']}",
                          author=f"Dr. {doctor.get('name', '')}")
    doc.addPageTemplates([PageTemplate(id="rx", frames=[frame], onPage=on_page)])

    s = []
    # --- patient strip: only for details the letterhead has no pre-printed field for ---
    date = now.strftime("%d %b %Y")
    age_sex = " / ".join(x for x in [visit.get("patient_age") or "", visit.get("patient_sex") or ""] if x)
    cells = []
    if "patient_name" not in fields:
        cells.append(Paragraph(f"<b>Patient:</b> {escape(visit.get('patient_name') or '')}", BODY))
    if "age_sex" not in fields and not ("age" in fields and "sex" in fields):
        cells.append(Paragraph(f"<b>Age/Sex:</b> {escape(age_sex)}", BODY))
    if "date" not in fields:
        cells.append(Paragraph(f"<b>Date:</b> {date}", RIGHT))
    if cells:
        strip = Table([cells], colWidths=[frame._width / len(cells)] * len(cells))
        strip.setStyle(TableStyle([
            ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.HexColor("#1f3b5c")),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4), ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ]))
        s += [strip, Spacer(1, 4)]

    for title, key in (("Chief complaints", "chief_complaints"), ("Findings", "findings")):
        if rx.get(key):
            s += [_p(title, H2), *_bullets(rx[key])]
    if rx.get("diagnosis"):
        s += [_p("Diagnosis", H2), _p("; ".join(rx["diagnosis"]), ParagraphStyle("dx", parent=BODY, fontName="Helvetica-Bold"))]

    # --- medications table ---
    meds = rx.get("medications") or []
    if meds:
        if not (lay or {}).get("has_rx"):   # the letterhead may already carry a printed Rx symbol
            s.append(_p("Rx", RX))
        rows = [[Paragraph(f"<b>{h}</b>", SMALL) for h in ("#", "Medicine", "Dose", "Frequency", "Duration", "Instructions")]]
        for i, m in enumerate(meds, 1):
            name = " ".join(x for x in [m.get("form", "").title() if m.get("form") else "", m.get("name", ""), m.get("strength", "")] if x)
            instr = ", ".join(x for x in [m.get("route", ""), m.get("instructions", "")] if x)
            rows.append([_p(i), Paragraph(f"<b>{escape(name)}</b>", BODY), _p(m.get("dose", "")),
                         _p(m.get("frequency", "")), _p(m.get("duration", "")), _p(instr)])
        fw = frame._width
        t = Table(rows, colWidths=[0.05 * fw, 0.33 * fw, 0.12 * fw, 0.15 * fw, 0.12 * fw, 0.23 * fw], repeatRows=1)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eef5")),
            ("LINEBELOW", (0, 0), (-1, -1), 0.3, colors.HexColor("#c9d3df")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        s.append(t)

    for title, key in (("Investigations advised", "investigations"), ("Advice", "advice")):
        if rx.get(key):
            s += [_p(title, H2), *_bullets(rx[key])]
    if rx.get("follow_up"):
        s += [_p("Follow-up", H2), _p(rx["follow_up"])]

    # --- stamp + signature block (kept together, last page, right-aligned) ---
    sig = []
    stamp = doctor.get("stamp_path")
    if stamp and Path(stamp).exists():
        iw, ih = PILImage.open(stamp).size
        h = 24 * mm
        w = min(h * iw / ih, 60 * mm)
        img = Image(stamp, width=w, height=w * ih / iw)
        img.hAlign = "RIGHT"
        sig.append(img)
    sig += [
        Paragraph(f"<b>Dr. {escape(doctor.get('name') or '')}</b>", RIGHT),
        Paragraph(escape(f"{doctor.get('qualification') or ''}  \u00b7  Reg. No. {doctor.get('reg_no') or ''}"),
                  ParagraphStyle("r2", parent=SMALL, alignment=TA_RIGHT)),
    ]
    s += [Spacer(1, 10), KeepTogether(sig), Spacer(1, 6),
          _p(f"Prepared from the doctor's dictation and reviewed/approved by the doctor on "
             f"{now.strftime('%d %b %Y %H:%M')}. Valid only with the doctor's stamp.", SMALL)]

    doc.build(s)
    return out_path


def rx_summary_text(rx: dict) -> str:
    """Short WhatsApp-friendly text version for quick review."""
    lines = []
    if rx.get("diagnosis"):
        lines.append("*Diagnosis:* " + "; ".join(rx["diagnosis"]))
    for i, m in enumerate(rx.get("medications") or [], 1):
        parts = [m.get("name", ""), m.get("strength", ""), m.get("dose", ""), m.get("frequency", ""),
                 m.get("duration", ""), m.get("instructions", "")]
        lines.append(f"{i}. " + " | ".join(p for p in parts if p))
    if rx.get("investigations"):
        lines.append("*Tests:* " + ", ".join(rx["investigations"]))
    if rx.get("follow_up"):
        lines.append("*Follow-up:* " + rx["follow_up"])
    if rx.get("review_flags"):
        lines.append("\n\u26a0\ufe0f *Please check:*\n" + "\n".join(f"- {f}" for f in rx["review_flags"]))
    return "\n".join(lines) or "(nothing extracted)"
