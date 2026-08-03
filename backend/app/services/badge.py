"""Visitor badge as a PNG. Pillow + qrcode, no browser, no native deps.

The QR encodes the submission id. Nothing scans it in Phase 1 -- check-in is
roadmap -- but generating it now means the badge layout does not change when a
scanner arrives. ponytail: no signing on the QR payload yet; add an HMAC when
something actually verifies it.
"""

import io

import qrcode
from PIL import Image, ImageDraw, ImageFont

from app.models import FieldDef, FormSubmission
from app.services import storage
from app.validation import first_value

W, H = 620, 940
PURPLE = (109, 40, 217)
INK = (31, 18, 53)
MUTED = (107, 114, 128)
PALE = (245, 243, 255)


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    # Segoe UI ships with Windows, DejaVu with most Linux images. Fall back to the
    # bitmap default rather than crashing on a machine that has neither.
    for name in (("segoeuib.ttf", "DejaVuSans-Bold.ttf") if bold else ("segoeui.ttf", "DejaVuSans.ttf")):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    lines, current = [], ""
    for word in text.split():
        probe = f"{current} {word}".strip()
        if draw.textlength(probe, font=font) <= max_width:
            current = probe
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [""]


def render(submission: FormSubmission, org_name: str = "Visitor Pass") -> bytes:
    fields: list[FieldDef] = submission.template_snapshot
    data = submission.data

    name = first_value(fields, data, "text") or "Visitor"
    photo_path = first_value(fields, data, "image")
    visit_date = first_value(fields, data, "date")
    visit_time = first_value(fields, data, "time")

    # Rows below the photo: every remaining text/dropdown/email/phone field, by
    # template order. Works for Interview or Contractor forms with no code change.
    detail_fields = [
        f
        for f in sorted(fields, key=lambda f: f.order)
        if f.type in ("text", "dropdown", "email", "phone") and data.get(f.key)
    ][1:6]  # skip the name (used as the headline), cap at 5 rows

    img = Image.new("RGB", (W, H), "white")
    draw = ImageDraw.Draw(img)

    # Header
    draw.rectangle([0, 0, W, 110], fill=PURPLE)
    draw.text((W // 2, 42), org_name.upper(), font=_font(30, bold=True), fill="white", anchor="mm")
    draw.text(
        (W // 2, 78),
        submission.template_name,
        font=_font(17),
        fill=(221, 214, 254),
        anchor="mm",
    )

    # Photo
    PH_TOP, PH_H, PH_W = 140, 240, 190
    box = (W // 2 - PH_W // 2, PH_TOP, W // 2 + PH_W // 2, PH_TOP + PH_H)
    draw.rectangle(box, fill=PALE, outline=(196, 181, 253), width=2)
    if photo_path:
        try:
            photo = Image.open(io.BytesIO(storage.download(photo_path))).convert("RGB")
            img.paste(_cover(photo, PH_W - 4, PH_H - 4), (box[0] + 2, box[1] + 2))
        except Exception:  # noqa: BLE001
            draw.text((W // 2, PH_TOP + PH_H // 2), "photo unavailable",
                      font=_font(15), fill=MUTED, anchor="mm")
    else:
        draw.text((W // 2, PH_TOP + PH_H // 2), "no photo", font=_font(15), fill=MUTED, anchor="mm")

    # Name
    y = box[3] + 38
    name_font = _font(32, bold=True)
    for line in _wrap(draw, name, name_font, W - 80)[:2]:
        draw.text((W // 2, y), line, font=name_font, fill=INK, anchor="mm")
        y += 40
    y += 2

    if visit_date:
        when = f"{visit_date}{'  ' + visit_time if visit_time else ''}"
        draw.text((W // 2, y), when, font=_font(19), fill=PURPLE, anchor="mm")
        y += 34

    # Detail rows. QR_TOP is the floor: rows are tight enough that the five
    # fields of the built-in template fit, and any extras drop rather than
    # collide with the QR block.
    QR_TOP = H - 215
    draw.line([50, y, W - 50, y], fill=(229, 231, 235), width=1)
    y += 20
    label_font, value_font = _font(13), _font(17)
    for field in detail_fields:
        if y + 41 > QR_TOP:
            break
        draw.text((55, y), field.label.upper(), font=label_font, fill=MUTED)
        for line in _wrap(draw, str(data[field.key]), value_font, W - 110)[:1]:
            draw.text((55, y + 19), line, font=value_font, fill=INK)
        y += 41

    # QR + footer
    qr = qrcode.make(str(submission.id), border=1).convert("RGB").resize((150, 150))
    img.paste(qr, (W // 2 - 75, H - 205))
    draw.text(
        (W // 2, H - 34),
        f"ID {str(submission.id)[-8:].upper()}",
        font=_font(15),
        fill=MUTED,
        anchor="mm",
    )

    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


def _cover(img: Image.Image, width: int, height: int) -> Image.Image:
    """Scale-and-centre-crop, so a portrait phone photo does not come out squashed."""
    scale = max(width / img.width, height / img.height)
    resized = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))))
    left = (resized.width - width) // 2
    top = (resized.height - height) // 2
    return resized.crop((left, top, left + width, top + height))


def render_and_store(submission: FormSubmission) -> str:
    blob_path = storage.build_path("badges", ".png")
    storage.upload(blob_path, render(submission), "image/png")
    return blob_path
