"""The face check on visitor photographs.

Read this before adding to it: **there is no real-face fixture in this suite, and there
should not be one.** Committing a photograph of a person to this repository is exactly the
personal data services/photos.py exists to delete on a schedule, and a permanent copy of
somebody's face in git history is worse than the thing the retention policy was written to
prevent.

What that costs is real and worth stating: the false-*rejection* rate is not tested here.
These tests prove the detector refuses things that are not people, that the size floor and
the fail-open path behave, and that the model actually loads. They cannot prove a real
visitor gets through. That was measured by hand against public-domain portraits while the
thresholds in services/faces.py were chosen -- the numbers are recorded in that module's
docstring -- and if it ever becomes a live question the answer is to measure it against
real uploads, not to invent a fixture.
"""

import io
import os

import numpy as np
import pytest
from PIL import Image, ImageDraw

from app.services import faces, photos

pytestmark = pytest.mark.usefixtures("real_face_check")


def wall(size=(800, 600)) -> Image.Image:
    """Flat paint, which is what a visitor photographs when they mean to photograph
    nothing."""
    return Image.new("RGB", size, (190, 188, 182))


def skin_tone(size=(800, 600)) -> Image.Image:
    """The negative that a naive skin-ratio heuristic would have accepted."""
    return Image.new("RGB", size, (222, 180, 150))


def noise(size=(800, 600)) -> Image.Image:
    return Image.frombytes("RGB", size, os.urandom(size[0] * size[1] * 3))


def screenshot(size=(900, 600)) -> Image.Image:
    page = Image.new("RGB", size, (255, 255, 255))
    draw = ImageDraw.Draw(page)
    for row in range(22):
        draw.text((30, 25 * row + 15), "def handler(request): return JSONResponse(200)", fill=(20, 20, 20))
    return page


def an_object(size=(800, 600)) -> Image.Image:
    laptop = Image.new("RGB", size, (240, 240, 240))
    draw = ImageDraw.Draw(laptop)
    draw.rectangle([150, 200, 650, 450], fill=(60, 60, 70))
    draw.rectangle([120, 450, 680, 480], fill=(140, 140, 150))
    return laptop


def a_drawn_face(size=(600, 600)) -> Image.Image:
    """A cartoon, which is a face to a person and not to the detector. Included because
    'it has two eyes and a mouth' is the intuition somebody will bring to this."""
    drawing = Image.new("RGB", size, (250, 220, 200))
    draw = ImageDraw.Draw(drawing)
    draw.ellipse([150, 120, 450, 480], fill=(240, 200, 170))
    draw.ellipse([215, 240, 255, 280], fill=(0, 0, 0))
    draw.ellipse([345, 240, 385, 280], fill=(0, 0, 0))
    draw.arc([250, 330, 350, 420], 0, 180, fill=(0, 0, 0), width=6)
    return drawing


def jpeg_of(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


# --- the model is actually there ----------------------------------------------------


def test_the_model_ships_with_the_build():
    """The failure this guards is a packaging one, which otherwise shows up as every
    photograph being silently accepted in production and nowhere else."""
    assert faces.MODEL_PATH.exists(), f"no face detection model at {faces.MODEL_PATH}"
    # A git-lfs pointer is 131 bytes of text and loads as nothing. Check it is the model.
    assert faces.MODEL_PATH.stat().st_size > 100_000


def test_the_model_loads():
    detector = faces._detector(320, 320)
    assert detector is not None, "the vendored model exists but OpenCV would not load it"


# --- what is refused ----------------------------------------------------------------


@pytest.mark.parametrize(
    "name,image",
    [
        ("flat wall", wall()),
        ("flat skin tone", skin_tone()),
        ("noise", noise()),
        ("screenshot of text", screenshot()),
        ("an object", an_object()),
        ("a drawn face", a_drawn_face()),
    ],
)
def test_a_picture_with_no_person_in_it_is_refused(name, image):
    with pytest.raises(faces.NoFaceDetected):
        faces.detect_face_or_refuse(image)


def test_the_refusal_says_what_to_do_instead():
    """The message is the whole user-facing half of this feature -- it reaches the visitor
    verbatim through PhotoRejected -> 415 detail -> the field's inline error."""
    with pytest.raises(faces.NoFaceDetected) as refused:
        faces.detect_face_or_refuse(wall())
    message = str(refused.value)
    assert "face" in message.lower()
    assert "screenshot" in message.lower()


# --- the size floor -----------------------------------------------------------------


class _FakeDetector:
    """Stands in for YuNet so the width-fraction rule can be tested on its own. Faking the
    detector rather than finding an image that lands on the boundary keeps this test about
    the arithmetic, which is the part that can be got wrong silently."""

    def __init__(self, face_width: float):
        self.face_width = face_width

    def setInputSize(self, size):  # noqa: N802 -- matches OpenCV's own spelling
        pass

    def detect(self, _image):
        # YuNet's row: x, y, w, h, ten landmark coordinates, score.
        return 1, np.array([[0.0, 0.0, self.face_width, self.face_width] + [0.0] * 10 + [0.99]])


def test_a_face_too_small_to_identify_is_refused(monkeypatch):
    """A group photographed across a lobby has faces in it and is not a badge photo."""
    below = faces.DETECT_EDGE_PX * faces.MIN_FACE_WIDTH_FRACTION * 0.5
    monkeypatch.setattr(faces, "_detector", lambda w, h: _FakeDetector(below))
    with pytest.raises(faces.NoFaceDetected, match="too small"):
        faces.detect_face_or_refuse(wall((faces.DETECT_EDGE_PX, faces.DETECT_EDGE_PX)))


def test_a_face_that_fills_enough_of_the_frame_is_accepted(monkeypatch):
    above = faces.DETECT_EDGE_PX * faces.MIN_FACE_WIDTH_FRACTION * 2
    monkeypatch.setattr(faces, "_detector", lambda w, h: _FakeDetector(above))
    faces.detect_face_or_refuse(wall((faces.DETECT_EDGE_PX, faces.DETECT_EDGE_PX)))


def test_the_widest_face_decides(monkeypatch):
    """Several people in shot: one of them being close enough is enough. Refusing a photo
    because a colleague walked past in the background would turn real visitors away."""

    class TwoFaces(_FakeDetector):
        def detect(self, _image):
            big = faces.DETECT_EDGE_PX * faces.MIN_FACE_WIDTH_FRACTION * 2
            small = 4.0
            row = lambda w: [0.0, 0.0, w, w] + [0.0] * 10 + [0.99]  # noqa: E731
            return 1, np.array([row(small), row(big)])

    monkeypatch.setattr(faces, "_detector", lambda w, h: TwoFaces(0))
    faces.detect_face_or_refuse(wall((faces.DETECT_EDGE_PX, faces.DETECT_EDGE_PX)))


# --- failing open -------------------------------------------------------------------


def test_a_missing_model_accepts_the_photo_rather_than_refusing_everyone(monkeypatch, tmp_path):
    """The deployment failure mode. Face detection is data quality, not security -- the
    security controls are the byte sniff and the re-encode, and neither depends on this.
    Failing closed would turn a packaging mistake into a portal that refuses every
    visitor."""
    monkeypatch.setattr(faces, "MODEL_PATH", tmp_path / "not-here.onnx")
    monkeypatch.setattr(faces, "_local", type("Local", (), {})())
    faces.detect_face_or_refuse(wall())  # no exception


# --- through the upload path --------------------------------------------------------


def test_the_decoder_refuses_a_photo_with_no_face_when_asked():
    with pytest.raises(photos.PhotoRejected, match="face"):
        photos.decode_and_reencode(jpeg_of(wall()), 200_000, require_face=True)


def test_the_decoder_leaves_the_check_off_by_default():
    """Attachments and every existing caller keep their behaviour; the one route that
    wants this passes require_face explicitly. See routers/files.save_upload."""
    data, content_type, _ = photos.decode_and_reencode(jpeg_of(wall()), 200_000)
    assert content_type == "image/jpeg" and data


def test_a_faceless_photo_is_not_treated_as_an_attack():
    """The line this whole feature depends on getting right: a visitor who photographed a
    wall is using the form wrong, not probing it, and must never appear on the security
    screen. routers/files.py reads exactly this flag."""
    with pytest.raises(photos.PhotoRejected) as refused:
        photos.decode_and_reencode(jpeg_of(wall()), 200_000, require_face=True)
    assert refused.value.suspicious is False


def test_a_crafted_file_is():
    """The other side of the same flag -- a JPEG header with something that is not a JPEG
    behind it got past the byte sniff, which is what the sniff cannot see."""
    with pytest.raises(photos.PhotoRejected) as refused:
        photos.decode_and_reencode(b"\xff\xd8\xff" + b"not an image" * 50, 200_000)
    assert refused.value.suspicious is True


async def test_the_portal_refuses_a_faceless_photo(public, seeded):
    """End to end on the anonymous route the visitor actually uses."""
    response = await public.post(
        "/public/files", files={"file": ("wall.jpg", jpeg_of(wall()), "image/jpeg")}
    )
    assert response.status_code == 415
    assert "face" in response.json()["detail"].lower()
