"""Refused uploads, the screen that counts them, and the addresses shut out for them.

Two things here are worth more than the rest, and both are about restraint rather than
enforcement:

  * a visitor who uploaded the wrong thing must not be recorded as an attacker, and
  * an address a super admin blocks must not lose signed-in staff their app.

The second one is the reason the block is scoped to the anonymous surface at all, and it
is the assertion most likely to be quietly broken by somebody widening the scope later.
"""

import io

import pytest
from PIL import Image

from app.models import AuditLog, BlockedIP

PROBE_IP = "203.0.113.44"
OTHER_IP = "198.51.100.7"


def png_bytes(size=(64, 64)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (120, 90, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


def sent_from(ip: str) -> dict:
    """Headers that make ratelimit.client_ip report `ip`.

    The rightmost entry, because that is the one it reads -- see the long docstring there
    on why the leftmost is the caller's to choose and therefore worthless.
    """
    return {"x-forwarded-for": f"10.0.0.1, {ip}"}


async def upload(client, data: bytes, name: str, ip: str = PROBE_IP, content_type="image/png"):
    return await client.post(
        "/public/files", files={"file": (name, data, content_type)}, headers=sent_from(ip)
    )


async def refusals() -> list[AuditLog]:
    return await AuditLog.find({"action": "upload_refused"}).to_list()


# --- what gets written down ---------------------------------------------------------


async def test_a_renamed_script_is_recorded_with_the_callers_address(public, seeded):
    """The reported case: `image.php.jpg`, refused before but forgotten afterwards."""
    response = await upload(public, png_bytes(), "image.php.jpg")
    assert response.status_code == 415

    rows = await refusals()
    assert len(rows) == 1
    assert rows[0].ip == PROBE_IP
    assert rows[0].meta["reason"] == "script_extension:php"
    assert rows[0].meta["filename"] == "image.php.jpg"


async def test_a_runnable_extension_anywhere_in_the_name_is_refused(public, seeded):
    """Not just the last segment -- the double extension is the entire technique."""
    for name in ("shell.php.jpg", "x.jsp.png", "a.asp.b.jpg", "run.exe", "go.sh.jpeg"):
        assert (await upload(public, png_bytes(), name)).status_code == 415, name
    assert len(await refusals()) == 5


async def test_a_real_photo_with_an_ordinary_name_is_untouched(public, seeded):
    """The check reads dot-segments, so it must not trip on a name that merely contains
    one of those words."""
    for name in ("photo.jpg", "my.holiday.snap.png", "phpotograph.png", "shell.png"):
        response = await upload(public, png_bytes(), name)
        assert response.status_code == 201, f"{name}: {response.text}"
    assert await refusals() == []


async def test_bytes_that_are_not_any_known_format_are_recorded(public, seeded):
    response = await upload(public, b"#!/bin/sh\nrm -rf /\n", "photo.jpg", content_type="image/jpeg")
    assert response.status_code == 415
    rows = await refusals()
    assert len(rows) == 1 and rows[0].meta["reason"] == "unknown_format"


async def test_a_header_with_something_else_behind_it_is_recorded(public, seeded):
    """Passes the byte sniff, fails the decode. That gap is what the sniff cannot see."""
    response = await upload(public, b"\xff\xd8\xff" + b"php://input" * 40, "photo.jpg", content_type="image/jpeg")
    assert response.status_code == 415
    rows = await refusals()
    assert len(rows) == 1 and rows[0].meta["reason"] == "malformed_image"


async def test_a_visitor_who_photographed_a_wall_is_not_recorded(public, seeded, real_face_check):
    """The restraint that makes the screen worth having. If honest mistakes land on it,
    every real signal is buried and nobody reads it."""
    buffer = io.BytesIO()
    Image.new("RGB", (400, 400), (190, 188, 182)).save(buffer, format="JPEG")
    response = await upload(public, buffer.getvalue(), "wall.jpg", content_type="image/jpeg")

    assert response.status_code == 415
    assert "face" in response.json()["detail"].lower()
    assert await refusals() == []


async def test_an_oversized_photo_is_not_recorded(public, seeded, admin):
    """Nor is any other ordinary misuse of the form."""
    await admin.patch("/photo-policy", json={"max_photo_kb": 32})
    import os

    noisy = Image.frombytes("RGB", (900, 900), os.urandom(900 * 900 * 3))
    buffer = io.BytesIO()
    noisy.save(buffer, format="JPEG", quality=95)

    assert (await upload(public, buffer.getvalue(), "big.jpg", content_type="image/jpeg")).status_code in (413, 415)
    assert await refusals() == []


async def test_the_recorded_filename_is_sanitised(public, seeded):
    """It is about to be rendered in a table on the settings screen."""
    await upload(public, png_bytes(), "../../etc/pass\r\nwd.php.jpg")
    rows = await refusals()
    assert ".." not in rows[0].meta["filename"]
    assert "/" not in rows[0].meta["filename"]
    assert "\r" not in rows[0].meta["filename"] and "\n" not in rows[0].meta["filename"]


# --- the screen ---------------------------------------------------------------------


async def test_refusals_are_grouped_by_address(public, seeded, admin):
    for _ in range(3):
        await upload(public, png_bytes(), "a.php.jpg", ip=PROBE_IP)
    await upload(public, png_bytes(), "b.exe", ip=OTHER_IP)

    body = (await admin.get("/security/upload-refusals")).json()
    assert body["window_days"] == 7
    assert body["truncated"] is False

    by_ip = {item["ip"]: item for item in body["items"]}
    assert by_ip[PROBE_IP]["attempts"] == 3
    assert by_ip[PROBE_IP]["reasons"] == {"script_extension:php": 3}
    assert by_ip[PROBE_IP]["filenames"] == ["a.php.jpg"]
    assert by_ip[PROBE_IP]["blocked"] is False
    assert by_ip[OTHER_IP]["attempts"] == 1

    # Busiest first: the screen exists to answer "who is doing this the most".
    assert body["items"][0]["ip"] == PROBE_IP


async def test_the_screen_says_which_addresses_are_already_blocked(public, seeded, admin):
    await upload(public, png_bytes(), "a.php.jpg")
    await admin.post("/security/blocked-ips", json={"ip": PROBE_IP, "reason": "probing"})

    body = (await admin.get("/security/upload-refusals")).json()
    assert body["items"][0]["blocked"] is True


# --- blocking -----------------------------------------------------------------------


async def test_a_blocked_address_cannot_reach_the_portal(public, seeded, admin):
    assert (await upload(public, png_bytes(), "ok.png")).status_code == 201

    blocked = await admin.post("/security/blocked-ips", json={"ip": PROBE_IP, "reason": "probing"})
    assert blocked.status_code == 201

    assert (await upload(public, png_bytes(), "ok.png")).status_code == 403
    listed = await public.get("/public/departments", headers=sent_from(PROBE_IP))
    assert listed.status_code == 403


async def test_blocking_one_address_leaves_every_other_alone(public, seeded, admin):
    await admin.post("/security/blocked-ips", json={"ip": PROBE_IP, "reason": "probing"})
    assert (await upload(public, png_bytes(), "ok.png", ip=OTHER_IP)).status_code == 201


async def test_a_blocked_address_does_not_lock_out_signed_in_staff(public, seeded, admin, desk):
    """The guarantee the narrow scope is buying, and the one to defend if anybody ever
    widens it: an office behind a single NAT address must not lose reception's app
    because somebody on the guest wifi was probing the visitor form.
    """
    uploaded = await desk.post(
        "/files", params={"kind": "photos"}, files={"file": ("me.png", png_bytes(), "image/png")}
    )
    blob_path = uploaded.json()["blob_path"]

    await admin.post("/security/blocked-ips", json={"ip": PROBE_IP, "reason": "probing"})

    # Everything a receptionist does, from the blocked address, still works.
    assert (await desk.get("/submissions", headers=sent_from(PROBE_IP))).status_code == 200
    assert (await desk.get("/files/view", params={"path": blob_path}, headers=sent_from(PROBE_IP))).status_code in (200, 307)
    assert (await desk.get("/auth/me", headers=sent_from(PROBE_IP))).status_code == 200
    # Including the super admin's own way back to undo the block.
    assert (await admin.get("/security/blocked-ips", headers=sent_from(PROBE_IP))).status_code == 200


async def test_unblocking_lets_them_back_in(public, seeded, admin):
    created = await admin.post("/security/blocked-ips", json={"ip": PROBE_IP, "reason": "probing"})
    assert (await upload(public, png_bytes(), "ok.png")).status_code == 403

    removed = await admin.delete(f"/security/blocked-ips/{created.json()['id']}")
    assert removed.status_code == 204
    assert (await upload(public, png_bytes(), "ok.png")).status_code == 201


async def test_blocking_the_same_address_twice_is_refused(seeded, admin):
    assert (await admin.post("/security/blocked-ips", json={"ip": PROBE_IP})).status_code == 201
    again = await admin.post("/security/blocked-ips", json={"ip": PROBE_IP})
    assert again.status_code == 409


async def test_the_address_has_to_be_an_address(seeded, admin):
    for bad in ("not-an-ip", "999.1.1.1", "10.0.0.1/24", ""):
        assert (await admin.post("/security/blocked-ips", json={"ip": bad})).status_code == 422, bad


async def test_an_address_is_normalised_before_it_is_stored(seeded, admin):
    """Two spellings of one IPv6 address must not become two rows that each fail to
    match what client_ip reports."""
    created = await admin.post("/security/blocked-ips", json={"ip": "2001:DB8::0001"})
    assert created.status_code == 201
    assert created.json()["ip"] == "2001:db8::1"


async def test_unblocking_something_that_is_not_there_is_a_404(seeded, admin):
    assert (await admin.delete("/security/blocked-ips/not-an-object-id")).status_code == 404
    assert (await admin.delete("/security/blocked-ips/507f1f77bcf86cd799439011")).status_code == 404


# --- who may look -------------------------------------------------------------------


@pytest.mark.parametrize("method,path", [
    ("get", "/security/upload-refusals"),
    ("get", "/security/blocked-ips"),
])
async def test_a_department_admin_cannot_read_the_security_screen(hr, method, path):
    assert (await getattr(hr, method)(path)).status_code == 403


async def test_a_department_admin_cannot_block_or_unblock(hr, admin):
    created = await admin.post("/security/blocked-ips", json={"ip": PROBE_IP})
    assert (await hr.post("/security/blocked-ips", json={"ip": OTHER_IP})).status_code == 403
    assert (await hr.delete(f"/security/blocked-ips/{created.json()['id']}")).status_code == 403


async def test_a_receptionist_cannot_either(desk):
    assert (await desk.get("/security/upload-refusals")).status_code == 403
    assert (await desk.post("/security/blocked-ips", json={"ip": PROBE_IP})).status_code == 403


async def test_the_security_screen_needs_a_session(anon):
    assert (await anon.get("/security/upload-refusals")).status_code == 401
    assert (await anon.get("/security/blocked-ips")).status_code == 401


# --- the cache ----------------------------------------------------------------------


async def test_a_block_takes_effect_without_waiting_for_the_poll(public, seeded, admin):
    """The write path invalidates directly, so a super admin who has just clicked Block
    does not spend half a minute watching the old answer. Without that call this test
    fails for thirty seconds and then passes, which is the worst kind of flake."""
    assert (await upload(public, png_bytes(), "ok.png")).status_code == 201
    await admin.post("/security/blocked-ips", json={"ip": PROBE_IP})
    assert (await upload(public, png_bytes(), "ok.png")).status_code == 403


async def test_a_database_that_is_not_answering_does_not_shut_the_door(monkeypatch, seeded):
    """Fail open. Refusing every visitor at the door because a query timed out is a worse
    outage than a blocked address getting through for another thirty seconds.

    The cached set is written directly rather than left to whatever ran before: this is a
    test about process-global state, so its starting state has to be visible in the test
    rather than inherited from test ordering.
    """
    from app.services import blocklist

    def explode(*args, **kwargs):
        raise RuntimeError("no database")

    monkeypatch.setattr(BlockedIP, "find_all", explode)
    monkeypatch.setattr(blocklist, "_blocked", frozenset())
    blocklist.invalidate()

    assert await blocklist.is_blocked(PROBE_IP) is False


async def test_a_database_that_is_not_answering_keeps_the_blocks_it_already_had(monkeypatch, seeded):
    """The other half: failing open means "do not start refusing people", not "forget who
    was blocked". An outage must not be a way to get back in."""
    from app.services import blocklist

    def explode(*args, **kwargs):
        raise RuntimeError("no database")

    monkeypatch.setattr(BlockedIP, "find_all", explode)
    monkeypatch.setattr(blocklist, "_blocked", frozenset({PROBE_IP}))
    blocklist.invalidate()

    assert await blocklist.is_blocked(PROBE_IP) is True
    assert await blocklist.is_blocked(OTHER_IP) is False
