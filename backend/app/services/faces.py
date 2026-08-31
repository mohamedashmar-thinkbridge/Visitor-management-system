"""Is there actually a person in this photograph?

The visitor photo exists to be looked at: reception matches it to the person standing at
the desk, and it is printed on the badge. A screenshot, a photo of a wall, or a picture of
a laptop satisfies every check the upload path had -- it decodes, it is small enough, it is
a real JPEG -- and is still useless for the one job the image has. This module is the check
that closes that gap.

**This is a data-quality control, not a security boundary.** The security boundaries are
the magic-byte sniff in routers/files.py and the Pillow decode-and-re-encode in
services/photos.py, and neither depends on anything here. That distinction decides the
failure mode: a missing or unreadable model file logs loudly and *skips* the check, exactly
as reputation._load_bundled does with the disposable-domain list. Failing closed would turn
a packaging mistake into a portal that refuses every visitor -- a self-inflicted outage in
exchange for no security at all.

YuNet rather than a Haar cascade. The cascade ships inside the cv2 package and needs no
vendored file, which is the only argument for it; it is frontal-and-well-lit only, and the
photographs this sees are taken on a reception tablet under office lighting by people
wearing glasses and looking slightly away. Refusing a real visitor is the expensive failure
here, and Haar's false-negative rate on that input is the reason it was not chosen.

Measured on this model before the thresholds below were picked:

    official upper-body portrait   1 face, score 0.93, face width 0.166 of the frame
    person photographed at range   1 face, score 0.92, face width 0.057
    flat wall / flat skin tone     0 faces
    RGB noise / blurred noise      0 faces
    screenshot of code             0 faces
    a dark rectangle on grey       0 faces
    a drawn cartoon face           0 faces

So detection alone does nearly all the work -- every object-shaped negative returns nothing
at any threshold -- and the width floor below only has to separate "a face" from "a face
somewhere across the lobby".

ponytail: detection, not liveness. Someone holding up a printed photograph, or a phone
showing someone else's face, passes this and would pass any check short of a depth or
challenge-response model. That is a much larger feature and the desk is staffed; add it
only if unattended kiosk registration is ever a real deployment.
"""

import logging
import threading
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

log = logging.getLogger(__name__)

# Alongside assets/logo.png and assets/disposable_domains.txt, loaded the same way, so
# packaging stays a solved problem rather than a new one -- see services/badge.LOGO_PATH
# and services/reputation.BLOCKLIST_PATH.
#
# Vendored from opencv/opencv_zoo (models/face_detection_yunet). The file is stored there
# under git-lfs, so a plain raw.githubusercontent.com fetch returns a 131-byte pointer, not
# the model -- use the media.githubusercontent.com/media/... path if it ever needs
# refreshing, and check that what landed starts with a protobuf header rather than the text
# "version https://git-lfs...".
MODEL_PATH = Path(__file__).resolve().parent.parent / "assets" / "face_detection_yunet_2023mar.onnx"

# YuNet's own confidence, below which a detection is discarded. Both real photographs
# measured above scored past 0.91, and no negative produced a box at all, so this sits in
# open space rather than on a boundary.
MIN_SCORE = 0.6

# The largest face must span at least this much of the image width. This is the half of the
# check that means "show your face", not "be somewhere in the picture": a group shot taken
# across a lobby has faces in it and is still not a badge photograph.
#
# 0.08, not the 0.12 this was first drafted at. A formal upper-body portrait measured 0.166
# -- only 1.4x clear of 0.12, and a visitor framing themselves a little wider than that is
# not doing anything wrong. Refusing a real person is the expensive failure and the
# generous number still rejects the across-the-room case (measured 0.057).
MIN_FACE_WIDTH_FRACTION = 0.08

# Detect on a copy no larger than this. Roughly four times cheaper than running on the
# full MAX_EDGE_PX image, with no measured difference in what it finds.
DETECT_EDGE_PX = 640


class NoFaceDetected(Exception):
    """No usable face in the picture. Carries the sentence shown to the visitor.

    Raised as itself rather than as a photos.PhotoRejected so that routers/files.py can
    tell an honest mistake from a probe: a visitor who photographed a wall must never
    appear on the security screen next to someone uploading a renamed webshell.
    services/photos.py re-raises it as a PhotoRejected subclass for the callers that only
    care that the photo was refused.
    """


NO_FACE_MESSAGE = (
    "No face was found in this picture. Upload or take a clear, front-facing photo of "
    "the visitor -- not a screenshot, a document, or a photo of an object."
)

FACE_TOO_SMALL_MESSAGE = (
    "The face in this picture is too small to identify. Move closer to the camera so "
    "the visitor's face fills more of the frame."
)


# One detector per worker thread. cv2.FaceDetectorYN is not documented as thread-safe and
# holds per-instance input-size state, while detection runs inside asyncio.to_thread where
# threads are reused -- so a threading.local caches at most photo_decode_slots of them (4 by
# default) and create() stops being paid per upload.
_local = threading.local()


def _detector(width: int, height: int) -> cv2.FaceDetectorYN | None:
    """This thread's detector, sized for this image. None when the model is unavailable."""
    detector = getattr(_local, "detector", None)
    if detector is None:
        if not MODEL_PATH.exists():
            # Loud, and once per thread rather than once per upload. A missing model is a
            # packaging failure, not a reason to refuse every visitor -- see the module
            # docstring.
            log.error(
                "face detection model missing at %s -- photos will be accepted without a "
                "face check until it is restored",
                MODEL_PATH,
            )
            _local.detector = False
            return None
        try:
            detector = cv2.FaceDetectorYN.create(
                str(MODEL_PATH), "", (width, height), MIN_SCORE, 0.3, 5000
            )
        except cv2.error as exc:
            log.error("face detection model at %s could not be loaded (%s)", MODEL_PATH, exc)
            _local.detector = False
            return None
        _local.detector = detector
    elif detector is False:
        return None

    detector.setInputSize((width, height))
    return detector


def detect_face_or_refuse(image: Image.Image) -> None:
    """Return quietly if `image` holds a usable face; raise NoFaceDetected if not.

    Called from photos.decode_and_reencode on the already-oriented, already-downscaled
    image, so it runs inside a slot the decode semaphore has accounted for and costs one
    array conversion rather than a second decode.

    Deliberately does not refuse an image with more than one face. A colleague walking
    behind the visitor is not a reason to turn a real person away, and the width floor
    above is the control that actually distinguishes a portrait from a room.
    """
    working = image.convert("RGB")
    if max(working.size) > DETECT_EDGE_PX:
        working.thumbnail((DETECT_EDGE_PX, DETECT_EDGE_PX), Image.LANCZOS)

    width, height = working.size
    detector = _detector(width, height)
    if detector is None:
        return

    try:
        # OpenCV wants BGR; Pillow hands over RGB.
        _, faces = detector.detect(cv2.cvtColor(np.asarray(working), cv2.COLOR_RGB2BGR))
    except cv2.error as exc:
        # Same direction as a missing model: an inference failure on a valid image is our
        # problem, not the visitor's, and the photo has already survived every check that
        # is actually a security control.
        log.error("face detection failed on a %dx%d image (%s)", width, height, exc)
        return

    if faces is None or len(faces) == 0:
        raise NoFaceDetected(NO_FACE_MESSAGE)

    # Column 2 of YuNet's output is the box width; the trailing column is the score, which
    # MIN_SCORE has already filtered on.
    widest = max(float(face[2]) for face in faces)
    if widest / width < MIN_FACE_WIDTH_FRACTION:
        raise NoFaceDetected(FACE_TOO_SMALL_MESSAGE)
