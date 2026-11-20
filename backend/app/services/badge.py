"""Visitor badge as a PNG. Pillow + qrcode, no browser, no native deps.

The QR encodes a check-in URL carrying an HMAC-signed submission id, so the badge
is a bearer token for one thing only: "reception may look this visitor up and
stamp them in". Signing matters -- without it anyone who guesses an ObjectId
walks in. Encoding a URL rather than a bare id means the phone camera app on any
platform opens the check-in screen directly, which is why no QR-decoding
dependency is needed in the browser.
"""

import hmac
import io
import logging
from datetime import date
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote

import qrcode
from PIL import Image, ImageDraw, ImageFont

from app.config import settings
from app.models import FieldDef, FormSubmission, site
from app.services import storage, visits
from app.validation import first_value, first_value_in_groups

log = logging.getLogger(__name__)

# Fixed size, so a print template can rely on it. The height is set by the tallest
# badge the row cap allows, not by the built-in form -- which uses three rows and so
# carries some deliberate whitespace above the code block.
W, H = 620, 940
# The vertical budget, named rather than computed inline, because every one of these
# is load-bearing: the photo, the pill, the name and the detail rows are measured off
# each other in sequence, and the row loop stops dead at QR_TOP. Grow anything above
# and the last row silently falls off the bottom -- or worse, lands on the QR. The
# layout test reads these rather than hardcoding pixels, so a deliberate change here
# moves the test with it and an accidental one still fails.
HEADER_H = 116
PHOTO_TOP = HEADER_H + 26
PHOTO_W, PHOTO_H = 190, 220
PILL_TOP = PHOTO_TOP + PHOTO_H + 16
# Set at the ID line's size, not a caption's: VISITOR and the code are the two things
# read at a distance -- one across a room, one across a desk.
PILL_FONT_SIZE = 34
PILL_H = 52
NAME_TOP = PILL_TOP + PILL_H + 30
NAME_LINE_H = 44
# Divider-to-first-row gap, and the height of each labelled row.
ROWS_GAP = 18
ROW_H = 32
# The floor. Extras drop rather than collide with the code block.
QR_TOP = H - 268
PURPLE = (109, 40, 217)
INK = (31, 18, 53)
MUTED = (107, 114, 128)
PALE = (245, 243, 255)
# thinkbridge brand, taken from the live site: navy for text bands, orange for the
# accent rule and validity label. The wordmark itself is drawn in INK, not this --
# see _draw_header.
NAVY = (5, 28, 44)
ORANGE = (223, 100, 4)

# The company mark, committed alongside the code rather than fetched at render
# time -- an approval must not depend on a CDN being up.
#
# ponytail: the wordmark next to it is drawn as text, not rasterised from the
# official SVG. Pillow cannot read SVG and the only fix is a new dependency
# (cairosvg) plus a build step. Replace assets/logo.png with a pixel-exact
# lockup PNG to override, or add cairosvg if brand review rejects the text.
LOGO_PATH = Path(__file__).resolve().parent.parent / "assets" / "logo.png"


def sign(submission_id: str) -> str:
    """`<id>.<sig>` -- the string a scanner hands back to POST /submissions/verify."""
    digest = hmac.new(
        settings.badge_key.encode(), submission_id.encode(), sha256
    ).hexdigest()[:20]
    return f"{submission_id}.{digest}"


def verify(code: str) -> str | None:
    """Submission id if the code is authentic, else None. Comparison is constant
    time so the signature cannot be brute-forced a character at a time."""
    submission_id, _, digest = code.strip().partition(".")
    if not submission_id or not digest:
        return None
    expected = sign(submission_id).partition(".")[2]
    return submission_id if hmac.compare_digest(digest, expected) else None


def checkin_url(submission_id: str) -> str:
    return f"{settings.public_app_url.rstrip('/')}/checkin?code={quote(sign(submission_id))}"


def _duration_label(submission: FormSubmission) -> str | None:
    """What this badge is worth, in the line under the code.

    A multiple-entry badge has no minute budget -- it is good until the site closes,
    however many times the visitor comes and goes -- and reception has to be able to
    read that off the lanyard, or a legitimate re-entry gets turned away at the door.
    """
    if visits.is_multi_entry(submission):
        return f"MULTIPLE ENTRY  ·  valid until {site().site_close_time} today"

    minutes = submission.allowed_minutes
    if not minutes:
        return None
    hours, rest = divmod(minutes, 60)
    if hours and rest:
        return f"Valid {hours}h {rest}m from check-in"
    if hours:
        return f"Valid {hours} hour{'s' if hours > 1 else ''} from check-in"
    return f"Valid {rest} minutes from check-in"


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


def _draw_header(img: Image.Image, draw: ImageDraw.ImageDraw) -> None:
    """Orange accent rule, then the company lockup centred and nothing else.

    The mark and the wordmark are measured as one group and centred together, rather
    than pinned to the left margin, so the badge reads as the company's before it
    reads as anybody's record. There is no band naming the form or the department:
    reception gets those off the screen, and on a print they only crowded the page.
    """
    draw.rectangle([0, 0, W, 6], fill=ORANGE)

    wordmark = _font(40, bold=True)
    org_name = site().org_name
    text_width = draw.textlength(org_name, font=wordmark)
    mark = None
    try:
        mark = Image.open(LOGO_PATH).convert("RGBA").resize((58, 58), Image.Resampling.LANCZOS)
    except Exception as exc:  # noqa: BLE001 -- a missing or corrupt asset must not fail an approval
        # The badge still prints, without the mark -- that fallback is the point. Logged
        # because a missing or corrupt logo is a deployment defect that was otherwise
        # completely silent: every badge came out unbranded and nothing said why.
        log.warning("badge logo unavailable at %s: %s", LOGO_PATH, exc)

    gap = 16 if mark else 0
    x = (W - ((58 + gap if mark else 0) + text_width)) / 2
    middle = HEADER_H // 2 + 4
    if mark:
        img.paste(mark, (round(x), round(middle - 29)), mark)
        x += 58 + gap
    draw.text((x, middle), org_name, font=wordmark, fill=INK, anchor="lm")


def _readable_date(value: str | None) -> str | None:
    """`2026-08-05` -> `05 Aug 2026`. A badge is read by a person under a bit of time
    pressure, and an ISO date is the machine's format, not theirs. Date fields are
    user-defined, so anything that does not parse is printed exactly as answered."""
    if not value:
        return None
    try:
        return date.fromisoformat(value).strftime("%d %b %Y")
    except ValueError:
        return value


def detail_rows(fields: list[FieldDef], data: dict) -> list[tuple[str, str]]:
    """The `Label: value` rows printed under the divider.

    Every row is labelled. The visit date and time used to be drawn as a bare string
    under the name with nothing to say what it was, which read as a stray number on a
    printed badge -- and as nothing at all when the answer was missing, since an empty
    string and an absent label look identical. Now it is the first row, and a visit
    with no date says so out loud rather than leaving a gap.

    After that: who the visitor is with and why they are here. Deliberately no email,
    no phone and no host -- none of the three is read off a lanyard at the door, and
    printing a visitor's contact details on something worn round the neck publishes
    them to every room they walk through. Reception has all of it on screen, behind a
    login.

    The text rows are selected by type rather than by key, so a Contractor or Interview
    template gets its own most important answers with no code change. Capped so the
    total stays at three: the canvas is a fixed height and a fourth row would collide
    with the code block.
    """
    date = _readable_date(first_value(fields, data, "date"))
    time = first_value(fields, data, "time")
    when = f"{date}  ·  {time}" if date and time else (date or time or "Not given")

    chosen = [
        f
        for f in sorted(fields, key=lambda f: f.order)
        if f.type in ("text", "dropdown") and data.get(f.key)
    ][1:3]  # skip the first text field -- it is the headline name
    return [("Date and Time", when), *((f.label, str(data[f.key])) for f in chosen)]


def render(submission: FormSubmission) -> bytes:
    fields: list[FieldDef] = submission.template_snapshot
    data = submission.data

    name = first_value(fields, data, "text") or "Visitor"
    # Group-aware, unlike first_value above: a template can put its photo field
    # inside a group (e.g. an "identity" section), and a photo is always the one
    # thing on a badge with no second meaning to protect -- unlike email, which
    # first_value deliberately leaves alone. See first_value_in_groups' docstring.
    photo_path = first_value_in_groups(fields, data, "image")

    rows = detail_rows(fields, data)

    img = Image.new("RGB", (W, H), "white")
    draw = ImageDraw.Draw(img)
    _draw_header(img, draw)

    # Photo. Height is budgeted, not chosen: the detail rows have to clear QR_TOP
    # below, and every pixel here pushes them down.
    box = (W // 2 - PHOTO_W // 2, PHOTO_TOP, W // 2 + PHOTO_W // 2, PHOTO_TOP + PHOTO_H)
    draw.rectangle(box, fill=PALE, outline=(196, 181, 253), width=2)
    if photo_path:
        try:
            photo = Image.open(io.BytesIO(storage.download(photo_path))).convert("RGB")
            img.paste(_cover(photo, PHOTO_W - 4, PHOTO_H - 4), (box[0] + 2, box[1] + 2))
        except Exception:  # noqa: BLE001
            # Never fail an approval over a bad photo -- but silently doing so left no
            # trace to diagnose "the photo doesn't show" reports with. Now there's one.
            log.exception(
                "badge: could not render photo for submission %s (path=%s)",
                submission.id, photo_path,
            )
            draw.text((W // 2, PHOTO_TOP + PHOTO_H // 2), "photo unavailable",
                      font=_font(15), fill=MUTED, anchor="mm")
    else:
        draw.text((W // 2, PHOTO_TOP + PHOTO_H // 2), "no photo",
                  font=_font(15), fill=MUTED, anchor="mm")

    # The designation, between the photo and the name. A badge has to say what somebody
    # *is* from across a room, before anyone is close enough to read a name -- that is
    # the whole job of the word VISITOR, and it is why it gets a solid navy pill rather
    # than another line of text competing with the name below it, and why it is set at
    # the same size as the ID rather than at caption size.
    pill_font = _font(PILL_FONT_SIZE, bold=True)
    pill_w = draw.textlength("VISITOR", font=pill_font) + 52
    draw.rounded_rectangle(
        [W / 2 - pill_w / 2, PILL_TOP, W / 2 + pill_w / 2, PILL_TOP + PILL_H],
        radius=PILL_H / 2,
        fill=NAVY,
    )
    draw.text((W // 2, PILL_TOP + PILL_H / 2), "VISITOR", font=pill_font, fill="white", anchor="mm")

    # The visitor's name. The one thing somebody glancing at a lanyard should be able
    # to read from a step away.
    y = NAME_TOP
    name_font = _font(36, bold=True)
    for line in _wrap(draw, name, name_font, W - 80)[:2]:
        draw.text((W // 2, y), line, font=name_font, fill=INK, anchor="mm")
        y += NAME_LINE_H

    # Divider, then the labelled rows -- "Company: Analytical Engines Ltd" on one line,
    # rather than a small-caps caption stacked above its value. Two lines per fact was
    # what pushed the visit date off the badge in the first place, and a printed badge
    # is read at a glance: the label and the thing it names belong on the same line.
    #
    # Each row is centred as one unit -- label and value measured together, then the
    # pair placed so their combined width sits in the middle of the canvas -- rather
    # than pinned to the left margin like the name and pill above it.
    draw.line([50, y, W - 50, y], fill=(229, 231, 235), width=1)
    y += ROWS_GAP
    label_font, value_font = _font(17, bold=True), _font(19)
    for label, value in rows:
        if y + ROW_H > QR_TOP:
            break
        prefix = f"{label}: "
        middle = y + ROW_H / 2 - 4
        prefix_w = draw.textlength(prefix, font=label_font)
        line = _wrap(draw, value, value_font, W - 110 - prefix_w)[0]
        value_w = draw.textlength(line, font=value_font)
        start_x = (W - (prefix_w + value_w)) / 2
        draw.text((start_x, middle), prefix, font=label_font, fill=MUTED, anchor="lm")
        draw.text((start_x + prefix_w, middle), line, font=value_font, fill=INK, anchor="lm")
        y += ROW_H

    # QR + the code, the two ways in. Scanning opens the portal's check-in screen with
    # the signed code already filled in; typing the short ID does the same thing by
    # hand, which is why it is set big and bold rather than tucked into a footer --
    # a visitor reads it off their own phone and types it, and reception reads it
    # across a desk.
    #
    # NEAREST, not the default bicubic: interpolating a QR blurs the module edges and
    # a blurred QR is a QR that does not scan off a printed badge.
    qr = (
        qrcode.make(checkin_url(str(submission.id)), border=1)
        .convert("RGB")
        .resize((150, 150), Image.Resampling.NEAREST)
    )
    img.paste(qr, (W // 2 - 75, H - 254))

    draw.text(
        (W // 2, H - 68),
        # visits.reference, not a second copy of the derivation: the printed code and
        # the code the portal accepts have to be the same string, and a duplicated
        # one-liner is what silently drifts apart.
        f"ID {visits.reference(submission)}",
        font=_font(34, bold=True),
        fill=INK,
        anchor="mm",
    )
    if label := _duration_label(submission):
        draw.text((W // 2, H - 30), label, font=_font(15, bold=True), fill=ORANGE, anchor="mm")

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


def render_pdf(png: bytes) -> bytes:
    """The same badge as a PDF, which is what the approval email attaches.

    Pillow writes PDF natively, so this is the PNG canvas re-saved into a one-page
    document -- no reportlab, no wkhtmltopdf, no headless browser to install. At 150
    DPI the 620x940 canvas lands at about 105x159mm, which prints on A4 without
    anybody reaching for the scale control.

    PDF for the email and PNG for the portal is deliberate: a phone opens an image
    faster at the door, and a PDF is what survives being forwarded and printed.

    Takes the rendered bytes rather than the submission. It used to call render() again,
    which meant an approval drew the whole badge twice and downloaded the visitor's
    photograph from blob storage twice to do it. Re-rendering was there so the desk's
    copy and the visitor's could not disagree; passing the same bytes to both is a
    stronger version of that guarantee, not a weaker one.
    """
    img = Image.open(io.BytesIO(png)).convert("RGB")
    out = io.BytesIO()
    img.save(out, format="PDF", resolution=150.0)
    return out.getvalue()


def render_and_store(submission: FormSubmission) -> tuple[str, bytes]:
    """The stored blob path, and the same PNG bytes for render_pdf to reuse."""
    png = render(submission)
    blob_path = storage.build_path("badges", ".png")
    storage.upload(blob_path, png, "image/png")
    return blob_path, png
