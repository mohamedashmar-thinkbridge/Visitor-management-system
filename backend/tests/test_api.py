"""End-to-end over the real ASGI app: auth, RBAC, submit -> approve -> badge,
and the snapshot guarantee."""

import asyncio
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException
from PIL import Image

from app.auth import hash_password
from app.config import settings
from app.main import app
from app.models import (
    AuditLog,
    Department,
    FieldDef,
    FormSubmission,
    FormTemplate,
    HostRule,
    NotificationSettings,
    ShowIf,
    User,
    as_utc,
    site_zone,
    utcnow,
)
from app.seed import (
    ELECTRONICS_PAIRS,
    PUBLIC_FORM_DESCRIPTION,
    VISITOR_FIELDS,
    _migrate_public_form,
    _ROUTED_BY_DEPARTMENT_DESCRIPTION,
)
from app.services import badge as badge_service
from app.services import routing, storage, visits
from app.validation import ValidationFailed

from .conftest import DESK, NEW_ACCOUNT_PASSWORD, VALID_VISITOR


def _png(size=(400, 500)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (120, 90, 200)).save(buf, format="PNG")
    return buf.getvalue()


def test_new_unlisted_host_fields_default_safely(db):
    """Both new fields must default to "feature not turned on yet" so an existing
    deployment behaves exactly as it did before this migration-free field addition."""
    prefs = NotificationSettings()
    assert prefs.office_admin_user_id is None
    assert prefs.allowed_host_email_domains == ["thinkbridge.in", "thinkbridge.com"]
    assert prefs.notify_host_email_on_request is True

    submission = FormSubmission(template_id="x", template_name="x", template_snapshot=[], data={})
    assert submission.requested_host_email is None


# --- auth ---


async def test_anonymous_is_rejected(anon):
    for path in ["/auth/me", "/forms", "/submissions", "/users"]:
        assert (await anon.get(path)).status_code == 401, path


async def test_login_bad_password_and_audit_trail(anon, seeded):
    response = await anon.post(
        "/auth/login", json={"email": "admin@example.com", "password": "wrong"}
    )
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid email or password"
    assert await AuditLog.find(AuditLog.action == "login_failed").count() == 1


async def test_login_sets_httponly_cookie(anon, seeded):
    response = await anon.post(
        "/auth/login", json={"email": DESK[0], "password": DESK[1]}
    )
    assert response.status_code == 200
    assert response.json()["role"] == "receptionist"
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie.replace("samesite", "SameSite")


async def test_logout_clears_session(desk):
    assert (await desk.get("/auth/me")).status_code == 200
    await desk.post("/auth/logout")
    desk.cookies.clear()
    assert (await desk.get("/auth/me")).status_code == 401


# --- RBAC ---


async def test_receptionist_cannot_reach_admin_surfaces(desk, seeded):
    assert (await desk.get("/users")).status_code == 403
    assert (await desk.post("/forms", json={"name": "X", "slug": "x", "fields": []})).status_code == 403
    assert (await desk.post(f"/forms/{seeded.id}/archive")).status_code == 403


async def test_receptionist_sees_only_published_forms(desk, admin, seeded):
    draft = await admin.post("/forms", json={"name": "Draft Form", "slug": "draft-form", "fields": []})
    assert draft.status_code == 201

    slugs = {f["slug"] for f in (await desk.get("/forms")).json()}
    assert slugs == {"visitor-registration"}
    # ...and cannot reach the draft directly either.
    assert (await desk.get(f"/forms/{draft.json()['id']}")).status_code == 404


async def test_receptionist_sees_but_cannot_approve_others_submissions(desk, admin, seeded):
    """Visibility is uniform -- a receptionist sees a request they did not type,
    same as everyone else. Approving one is still out of reach regardless."""
    mine = await desk.post("/submissions", json={"template_id": str(seeded.id), "data": VALID_VISITOR})
    assert mine.status_code == 201
    submission_id = mine.json()["id"]

    # Another receptionist's submission, created via the admin account.
    theirs = await admin.post(
        "/submissions", json={"template_id": str(seeded.id), "data": VALID_VISITOR}
    )
    theirs_id = theirs.json()["id"]

    listing = (await desk.get("/submissions")).json()
    assert listing["total"] == 2
    assert {item["id"] for item in listing["items"]} == {submission_id, theirs_id}

    assert (await desk.get(f"/submissions/{theirs_id}")).status_code == 200
    assert (await desk.post(f"/submissions/{submission_id}/approve", json={})).status_code == 403


# --- submissions ---


async def test_submit_validates_server_side(desk, seeded):
    response = await desk.post(
        "/submissions",
        json={"template_id": str(seeded.id), "data": {**VALID_VISITOR, "email": "bad", "purpose": "Party"}},
    )
    assert response.status_code == 422
    errors = response.json()["errors"]
    assert set(errors) == {"email", "purpose"}


async def test_submit_stores_snapshot_and_drops_unknown_keys(desk, seeded):
    response = await desk.post(
        "/submissions",
        json={"template_id": str(seeded.id), "data": {**VALID_VISITOR, "injected": "x"}},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "pending"
    assert len(body["template_snapshot"]) == len(seeded.fields)
    assert "injected" not in body["data"]
    assert body["data"]["gadgets"][1]["model_name"] == "Apple MacBook Air"
    # Answered "yes" with rows, so storage_devices is stored with its one entry.
    assert body["data"]["storage_devices"][0]["type_capacity"] == "Pen drive, 64 GB"
    assert body["submitted_by_email"] == "desk@example.com"


async def test_cannot_submit_to_unpublished_form(desk, admin, seeded):
    await admin.post(f"/forms/{seeded.id}/archive")
    response = await desk.post(
        "/submissions", json={"template_id": str(seeded.id), "data": VALID_VISITOR}
    )
    assert response.status_code == 409


async def test_search_and_status_filter(desk, seeded):
    await desk.post("/submissions", json={"template_id": str(seeded.id), "data": VALID_VISITOR})
    await desk.post(
        "/submissions",
        json={
            "template_id": str(seeded.id),
            "data": {**VALID_VISITOR, "visitor_name": "Grace Hopper", "email": "grace@example.com"},
        },
    )
    assert (await desk.get("/submissions", params={"q": "Grace"})).json()["total"] == 1
    assert (await desk.get("/submissions", params={"q": "grace@"})).json()["total"] == 1
    assert (await desk.get("/submissions", params={"status": "approved"})).json()["total"] == 0
    assert (await desk.get("/submissions", params={"status": "pending"})).json()["total"] == 2

    # The table row is derived from the snapshot, not from hardcoded field names.
    row = (await desk.get("/submissions", params={"q": "Ada"})).json()["items"][0]
    assert row["summary"] == {"primary": "Ada Lovelace", "secondary": "ada@example.com"}


# --- approval + badge ---


async def test_approve_generates_badge_and_transitions_once(desk, admin, seeded):
    created = await desk.post(
        "/submissions", json={"template_id": str(seeded.id), "data": VALID_VISITOR}
    )
    submission_id = created.json()["id"]

    approved = await admin.post(
        f"/submissions/{submission_id}/approve", json={"note": "Cleared by security"}
    )
    assert approved.status_code == 200
    body = approved.json()
    assert body["status"] == "approved"
    assert body["reviewed_by_email"] == "admin@example.com"
    assert body["review_note"] == "Cleared by security"
    assert body["badge_blob_path"].startswith("badges/")
    assert body["badge_blob_path"].endswith(".png")

    # The badge is a real, openable PNG at the module's own declared size -- read from
    # badge.W/H rather than hardcoded, so a deliberate layout change touches one place.
    image = Image.open(io.BytesIO(storage.download(body["badge_blob_path"])))
    assert image.format == "PNG"
    assert image.size == (badge_service.W, badge_service.H)

    # Badge URL is available and time-limited.
    badge = (await admin.get(f"/submissions/{submission_id}/badge")).json()
    assert badge["expires_minutes"] > 0

    # Second approval is refused.
    assert (await admin.post(f"/submissions/{submission_id}/approve", json={})).status_code == 409
    assert (await admin.post(f"/submissions/{submission_id}/reject", json={})).status_code == 409


async def test_badge_renders_with_a_real_photo(desk, admin, seeded):
    upload = await desk.post(
        "/files", params={"kind": "photos"}, files={"file": ("me.png", _png(), "image/png")}
    )
    assert upload.status_code == 201
    blob_path = upload.json()["blob_path"]

    created = await desk.post(
        "/submissions",
        json={
            "template_id": str(seeded.id),
            "data": {**VALID_VISITOR, "visitor_photo": blob_path},
            "files": [
                {"field_key": "visitor_photo", "blob_path": blob_path,
                 "filename": "me.png", "size": upload.json()["size"], "content_type": "image/png"}
            ],
        },
    )
    assert created.status_code == 201

    approved = await admin.post(f"/submissions/{created.json()['id']}/approve", json={})
    assert approved.status_code == 200
    image = Image.open(io.BytesIO(storage.download(approved.json()["badge_blob_path"])))
    assert image.size == (badge_service.W, badge_service.H)


async def test_badge_finds_a_photo_nested_inside_a_group(desk, admin):
    """A template can put its photo field inside a group -- an "identity" section, say
    -- and the badge must still find it. Regression: first_value only scans top-level
    fields, so a group-nested photo used to always render as "no photo"."""
    upload = await desk.post(
        "/files", params={"kind": "photos"}, files={"file": ("me.png", _png(), "image/png")}
    )
    blob_path = upload.json()["blob_path"]

    created_form = await admin.post(
        "/forms",
        json={
            "name": "Grouped Photo Form",
            "slug": "grouped-photo-form",
            "fields": [
                {"key": "visitor_name", "type": "text", "label": "Visitor Name", "order": 1},
                {
                    "key": "identity", "type": "group", "label": "Identity", "order": 2,
                    "fields": [{"key": "photo", "type": "image", "label": "Photo", "order": 1}],
                },
            ],
        },
    )
    assert created_form.status_code == 201, created_form.text
    template_id = created_form.json()["id"]
    assert (await admin.post(f"/forms/{template_id}/publish")).status_code == 200

    created = await desk.post(
        "/submissions",
        json={
            "template_id": template_id,
            "data": {"visitor_name": "Ada Lovelace", "identity": [{"photo": blob_path}]},
        },
    )
    assert created.status_code == 201, created.text

    approved = await admin.post(f"/submissions/{created.json()['id']}/approve", json={})
    assert approved.status_code == 200
    image = Image.open(io.BytesIO(storage.download(approved.json()["badge_blob_path"]))).convert("RGB")
    center = (badge_service.W // 2, badge_service.PHOTO_TOP + badge_service.PHOTO_H // 2)
    # Real photo pixels, not the pale placeholder box left behind by "no photo".
    assert image.getpixel(center) != badge_service.PALE


async def test_badge_logs_when_the_photo_cannot_be_fetched(desk, admin, seeded, monkeypatch, caplog):
    """A storage failure must not block an approval, but it must leave a trace --
    silently falling back to "photo unavailable" left nobody able to diagnose it."""
    upload = await desk.post(
        "/files", params={"kind": "photos"}, files={"file": ("me.png", _png(), "image/png")}
    )
    blob_path = upload.json()["blob_path"]
    created = await desk.post(
        "/submissions",
        json={
            "template_id": str(seeded.id),
            "data": {**VALID_VISITOR, "visitor_photo": blob_path},
        },
    )
    assert created.status_code == 201

    def _broken_download(path):
        raise RuntimeError("blob not found")

    monkeypatch.setattr(storage, "download", _broken_download)
    with caplog.at_level("ERROR"):
        approved = await admin.post(f"/submissions/{created.json()['id']}/approve", json={})
    assert approved.status_code == 200
    assert any("could not render photo" in message for message in caplog.messages)


async def test_reject_records_note_and_no_badge(desk, admin, seeded):
    created = await desk.post(
        "/submissions", json={"template_id": str(seeded.id), "data": VALID_VISITOR}
    )
    rejected = await admin.post(
        f"/submissions/{created.json()['id']}/reject", json={"note": "No appointment on file"}
    )
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "rejected"
    assert rejected.json()["badge_blob_path"] is None
    assert await AuditLog.find(AuditLog.action == "submission_rejected").count() == 1


# --- the architecture guarantee ---


async def test_template_edit_does_not_corrupt_existing_submissions(desk, admin, seeded):
    created = await desk.post(
        "/submissions", json={"template_id": str(seeded.id), "data": VALID_VISITOR}
    )
    submission_id = created.json()["id"]
    original_field_count = len(created.json()["template_snapshot"])

    # Admin rewrites the published template: rename a label, delete fields.
    edit = await admin.patch(
        f"/forms/{seeded.id}",
        json={
            "fields": [
                {"key": "visitor_name", "type": "text", "label": "Guest Full Name",
                 "required": True, "order": 1},
                {"key": "badge_colour", "type": "dropdown", "label": "Badge Colour",
                 "options": ["Red", "Blue"], "order": 2},
                # Kept because this is the public template and may not lose it -- see
                # forms._check_public_email. The point of the test is that the *snapshot*
                # survives an edit, and deleting `purpose` below proves that either way.
                {"key": "email", "type": "email", "label": "Email", "required": True,
                 "order": 3},
            ]
        },
    )
    assert edit.status_code == 200, edit.text
    assert len(edit.json()["fields"]) == 3

    # The old submission still renders exactly as it was captured.
    fetched = (await admin.get(f"/submissions/{submission_id}")).json()
    assert len(fetched["template_snapshot"]) == original_field_count
    labels = {f["key"]: f["label"] for f in fetched["template_snapshot"]}
    assert labels["visitor_name"] == "Visitor Name"  # not "Guest Full Name"
    assert "purpose" in labels  # deleted from the template, still on the record
    assert fetched["data"]["purpose"] == "Meeting"

    # And it can still be approved, using its own snapshot to build the badge.
    approved = await admin.post(f"/submissions/{submission_id}/approve", json={})
    assert approved.status_code == 200
    assert approved.json()["badge_blob_path"]


# --- form builder guards ---


async def test_builder_rejects_malformed_templates(admin):
    bad_payloads = [
        # duplicate keys would silently overwrite answers
        {"name": "D", "slug": "dup", "fields": [
            {"key": "a", "type": "text", "label": "A"}, {"key": "a", "type": "text", "label": "A2"}]},
        # dropdown with no options is unfillable
        {"name": "E", "slug": "empty-dd", "fields": [
            {"key": "a", "type": "dropdown", "label": "A", "options": []}]},
        # group with no children
        {"name": "G", "slug": "empty-grp", "fields": [
            {"key": "g", "type": "group", "label": "G", "fields": []}]},
        # nested groups
        {"name": "N", "slug": "nested", "fields": [
            {"key": "g", "type": "group", "label": "G", "fields": [
                {"key": "h", "type": "group", "label": "H",
                 "fields": [{"key": "x", "type": "text", "label": "X"}]}]}]},
    ]
    for payload in bad_payloads:
        response = await admin.post("/forms", json=payload)
        assert response.status_code == 400, f"{payload['slug']} -> {response.status_code}"


async def test_cannot_publish_empty_form_and_slug_is_unique(admin):
    created = await admin.post("/forms", json={"name": "Blank", "slug": "blank", "fields": []})
    assert (await admin.post(f"/forms/{created.json()['id']}/publish")).status_code == 400
    assert (await admin.post("/forms", json={"name": "Again", "slug": "blank", "fields": []})).status_code == 409


async def test_invalid_field_key_is_rejected_by_schema(admin):
    response = await admin.post(
        "/forms",
        json={"name": "K", "slug": "keys", "fields": [
            {"key": "Not A Key", "type": "text", "label": "X"}]},
    )
    assert response.status_code == 422


# --- uploads ---


async def test_upload_rejects_non_allowlisted_content(desk):
    # Extension and declared content-type both claim PNG; the bytes do not.
    response = await desk.post(
        "/files", files={"file": ("payload.png", b"<?php system($_GET['c']); ?>", "image/png")}
    )
    assert response.status_code == 415


async def test_upload_ignores_client_filename_and_declared_type(desk):
    """The name used to be `../../evil.exe`, which this route now turns away outright --
    see test_a_runnable_extension_anywhere_in_the_name_is_refused. The traversal half of
    the question is still worth asking on a name that is otherwise allowed."""
    response = await desk.post(
        "/files",
        params={"kind": "photos"},
        files={"file": ("../../evil.png", _png(), "application/x-msdownload")},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["content_type"] == "image/png"  # sniffed, not declared
    assert ".." not in body["blob_path"]
    assert body["blob_path"].startswith("photos/") and body["blob_path"].endswith(".png")
    # And the echoed display name has lost the path it arrived with.
    assert body["filename"] == "evil.png"


async def test_upload_rejects_empty_and_pdf_as_photo(desk):
    assert (await desk.post("/files", files={"file": ("x.png", b"", "image/png")})).status_code == 400
    pdf = await desk.post(
        "/files", params={"kind": "photos"}, files={"file": ("x.pdf", b"%PDF-1.7\nstuff", "application/pdf")}
    )
    assert pdf.status_code == 415
    # ...but a PDF is fine as an attachment.
    ok = await desk.post(
        "/files", params={"kind": "attachments"}, files={"file": ("x.pdf", b"%PDF-1.7\nstuff", "application/pdf")}
    )
    assert ok.status_code == 201


async def test_file_url_rejects_traversal(desk):
    for hostile in ["../../secrets", "photos/../../x.png", "photos/2026/08/short.png"]:
        assert (await desk.get("/files/url", params={"path": hostile})).status_code == 400


async def test_an_uploaded_file_streams_back_through_view_and_local(desk):
    """The local-disk read path, which had no test at all.

    Both routes hand off to _stream_local, and on the dev fallback that is the only way
    an uploaded byte ever comes back out -- signed_url returns /files/local/... rather
    than a SAS. Worth pinning because the handoff is an awaited call now that the disk
    read happens on a worker thread: get that wrong and the route answers with a
    coroutine instead of an image, which no other test would notice.
    """
    uploaded = await desk.post(
        "/files", params={"kind": "photos"}, files={"file": ("me.png", _png(), "image/png")}
    )
    assert uploaded.status_code == 201
    path = uploaded.json()["blob_path"]

    for route in (f"/files/view?path={path}", f"/files/local/{path}"):
        streamed = await desk.get(route)
        assert streamed.status_code == 200, f"{route}: {streamed.text}"
        assert streamed.headers["content-type"] == "image/png"
        assert streamed.content.startswith(b"\x89PNG"), f"{route} did not return the image bytes"

    # A path of the right shape -- 32 hex, as build_path generates -- that was never
    # stored is a 404, not a 500.
    missing = await desk.get(f"/files/local/photos/2026/08/{'ab' * 16}.png")
    assert missing.status_code == 404, missing.text
    # And the traversal guard applies to these two routes as well, not only /files/url.
    assert (await desk.get("/files/view", params={"path": "../../secrets"})).status_code == 400


# --- users ---


async def test_admin_cannot_demote_self(admin, seeded):
    me = (await admin.get("/auth/me")).json()
    response = await admin.patch(f"/users/{me['id']}", json={"role": "receptionist"})
    assert response.status_code == 400


async def test_create_user_and_duplicate_email(admin):
    payload = {"email": "new@example.com", "password": NEW_ACCOUNT_PASSWORD, "full_name": "New",
               "role": "receptionist"}
    assert (await admin.post("/users", json=payload)).status_code == 201
    assert (await admin.post("/users", json=payload)).status_code == 409
    # Password minimum is enforced by the schema.
    assert (await admin.post("/users", json={**payload, "email": "b@example.com",
                                            "password": "short"})).status_code == 422


async def test_disabled_user_cannot_log_in(admin, anon):
    created = await admin.post("/users", json={
        "email": "temp@example.com", "password": NEW_ACCOUNT_PASSWORD, "full_name": "Temp"})
    await admin.patch(f"/users/{created.json()['id']}", json={"is_active": False})
    response = await anon.post(
        "/auth/login", json={"email": "temp@example.com", "password": NEW_ACCOUNT_PASSWORD}
    )
    assert response.status_code == 401


async def test_super_admin_can_delete_any_role(admin, seeded):
    """Whatever the role, including another super admin. `is_active` covers the
    reversible case; this is for an account that should not be in the list at all."""
    for role in ("receptionist", "admin", "super_admin"):
        created = await admin.post(
            "/users",
            json={
                "email": f"gone-{role}@example.com",
                "password": NEW_ACCOUNT_PASSWORD,
                "full_name": f"Temp {role}",
                "role": role,
            },
        )
        assert created.status_code == 201, created.text
        assert (await admin.delete(f"/users/{created.json()['id']}")).status_code == 204

    remaining = {u["email"] for u in (await admin.get("/users")).json()}
    assert not any(e.startswith("gone-") for e in remaining)


async def test_deleting_a_user_ends_their_session_immediately(admin, anon):
    created = await admin.post(
        "/users",
        json={"email": "doomed@example.com", "password": NEW_ACCOUNT_PASSWORD, "full_name": "Doomed"},
    )
    assert (
        await anon.post(
            "/auth/login", json={"email": "doomed@example.com", "password": NEW_ACCOUNT_PASSWORD}
        )
    ).status_code == 200
    assert (await anon.get("/auth/me")).status_code == 200

    assert (await admin.delete(f"/users/{created.json()['id']}")).status_code == 204
    # The cookie is still in the jar and still validly signed. The account is gone.
    assert (await anon.get("/auth/me")).status_code == 401


async def test_delete_user_guards(admin, hr, seeded):
    me = (await admin.get("/auth/me")).json()
    # Deleting yourself is how a platform ends up with no super admin at all.
    assert (await admin.delete(f"/users/{me['id']}")).status_code == 400
    assert (await admin.delete("/users/6a705ec21bd8ab5a64324703")).status_code == 404
    assert (await admin.delete("/users/not-an-object-id")).status_code == 404
    # Managing accounts is the platform owner's, not a department admin's.
    assert (await hr.delete(f"/users/{me['id']}")).status_code == 403


async def test_deleting_an_approver_leaves_the_history_readable(admin, hr, seeded, depts, public):
    """The point of the denormalised names on a submission: a visit reviewed by someone
    who has since left still says who approved it."""
    body = await _request_from_visitor(public, seeded, depts, visit_date=_today_local())
    approved = await hr.post(f"/submissions/{body['id']}/approve", json={})
    assert approved.status_code == 200

    reviewer_id = next(
        u["id"] for u in (await admin.get("/users")).json() if u["email"] == "hr@example.com"
    )
    assert (await admin.delete(f"/users/{reviewer_id}")).status_code == 204

    record = (await admin.get(f"/submissions/{body['id']}")).json()
    assert record["reviewed_by_email"] == "hr@example.com"
    assert record["status"] == "approved"


# --- audit ---


async def test_audit_trail_covers_the_lifecycle(desk, admin, seeded):
    created = await desk.post(
        "/submissions", json={"template_id": str(seeded.id), "data": VALID_VISITOR}
    )
    await admin.post(f"/submissions/{created.json()['id']}/approve", json={})
    await admin.post(f"/forms/{seeded.id}/archive")

    rows = await AuditLog.find_all().to_list()
    actions = {row.action for row in rows}
    assert {"login", "submission_created", "submission_approved", "form_archived"} <= actions
    assert all(row.actor_email for row in rows if row.action != "login_failed")

    # Append-only by construction: the API exposes no route that reads, updates
    # or deletes the trail, so there is nothing to authorise against.
    paths = {r.path for r in app.routes if hasattr(r, "path")}
    assert not any("audit" in p for p in paths)


async def test_submission_count_matches_collection(desk, seeded):
    await desk.post("/submissions", json={"template_id": str(seeded.id), "data": VALID_VISITOR})
    assert await FormSubmission.find_all().count() == 1



# --- badge verification + on-site visit lifecycle ---


async def _approved(desk, admin, seeded, **review) -> str:
    created = await desk.post(
        "/submissions", json={"template_id": str(seeded.id), "data": VALID_VISITOR}
    )
    submission_id = created.json()["id"]
    approved = await admin.post(f"/submissions/{submission_id}/approve", json=review)
    assert approved.status_code == 200, approved.text
    return submission_id


async def test_badge_code_signature_is_required(desk, admin, seeded):
    submission_id = await _approved(desk, admin, seeded)

    # A guessed id without a signature, or with the wrong one, is refused --
    # otherwise the badge is just an ObjectId anyone can type.
    for bad in [submission_id, f"{submission_id}.0000000000000000", "nonsense", ""]:
        response = await desk.post("/submissions/verify", json={"code": bad})
        assert response.status_code in (400, 422), bad

    good = badge_service.sign(submission_id)
    verified = await desk.post("/submissions/verify", json={"code": good})
    assert verified.status_code == 200
    body = verified.json()
    assert body["visitor_name"] == "Ada Lovelace"
    assert body["visit_state"] == "not_checked_in"
    # Narrow payload: holding a badge must not hand over every form answer.
    assert "data" not in body and "template_snapshot" not in body


async def test_desk_verify_also_accepts_the_short_reference_code(public, hr, seeded, depts):
    """The reception desk's manual "type the badge code" box used to only accept the
    long QR/signature format. A visitor's own confirmation email and the homepage
    only ever show the short reference -- typing that here used to fail with the
    same "not valid" error a genuinely bad code gets, on any day, which looked
    exactly like the date-scoping bug this was originally reported as."""
    request = await _request_from_visitor(public, seeded, depts)
    await hr.post(f"/submissions/{request['id']}/approve", json={})

    verified = await hr.post("/submissions/verify", json={"code": request["reference"]})
    assert verified.status_code == 200, verified.text
    assert verified.json()["id"] == request["id"]


async def test_verify_accepts_the_scanned_url(desk, admin, seeded):
    submission_id = await _approved(desk, admin, seeded)
    url = badge_service.checkin_url(submission_id)
    assert (await desk.post("/submissions/verify", json={"code": url})).status_code == 200


async def test_check_in_then_out_is_one_way(desk, admin, seeded):
    submission_id = await _approved(desk, admin, seeded, allowed_minutes=30)

    checked_in = await desk.post(f"/submissions/{submission_id}/check-in")
    assert checked_in.status_code == 200
    body = checked_in.json()
    assert body["visit_state"] == "on_site"
    assert body["checked_in_at"] and body["due_at"]
    assert 28 <= body["minutes_remaining"] <= 30

    # A second scan of the same badge needs a human, not a silent re-entry.
    assert (await desk.post(f"/submissions/{submission_id}/check-in")).status_code == 409

    checked_out = await desk.post(f"/submissions/{submission_id}/check-out")
    assert checked_out.status_code == 200
    assert checked_out.json()["visit_state"] == "checked_out"
    assert (await desk.post(f"/submissions/{submission_id}/check-out")).status_code == 409


async def _race(submission_id: str, transition) -> int:
    """Run `transition` on N copies of the record loaded *before* any of them writes --
    what N simultaneous requests look like -- and count how many claimed success."""
    copies = [await FormSubmission.get(submission_id) for _ in range(8)]

    async def attempt(copy):
        try:
            await transition(copy, by_email="desk@example.com")
            return 1
        except HTTPException as refused:
            assert refused.status_code == 409
            return 0

    return sum(await asyncio.gather(*(attempt(copy) for copy in copies)))


async def test_simultaneous_check_outs_succeed_exactly_once(desk, admin, seeded):
    """Pentest 2026-11-29 #7: the 'already checked out' guard was read-then-write, so
    concurrent requests all passed it and each wrote an audit entry."""
    submission_id = await _approved(desk, admin, seeded)
    await desk.post(f"/submissions/{submission_id}/check-in")
    assert await _race(submission_id, visits.check_out) == 1


async def test_simultaneous_check_ins_succeed_exactly_once(desk, admin, seeded):
    submission_id = await _approved(desk, admin, seeded)
    assert await _race(submission_id, visits.check_in) == 1


async def test_pending_visit_cannot_check_in(desk, seeded):
    created = await desk.post(
        "/submissions", json={"template_id": str(seeded.id), "data": VALID_VISITOR}
    )
    response = await desk.post(f"/submissions/{created.json()['id']}/check-in")
    assert response.status_code == 409
    assert (await desk.post(f"/submissions/{created.json()['id']}/check-out")).status_code == 409


async def test_overdue_lists_only_on_site_visits_past_due(desk, admin, seeded):
    submission_id = await _approved(desk, admin, seeded, allowed_minutes=60)
    await desk.post(f"/submissions/{submission_id}/check-in")

    assert (await desk.get("/submissions/overdue")).json() == []

    # Wind the clock back rather than sleep: due_at is the only input.
    submission = await FormSubmission.get(submission_id)
    submission.due_at = utcnow() - timedelta(minutes=5)
    await submission.save()

    overdue = (await desk.get("/submissions/overdue")).json()
    assert [row["id"] for row in overdue] == [submission_id]
    assert overdue[0]["visit_state"] == "overdue"
    assert overdue[0]["minutes_remaining"] < 0

    # Extending is the "still here, legitimately" answer and clears the alert.
    extended = await desk.post(f"/submissions/{submission_id}/extend", json={"minutes": 30})
    assert extended.status_code == 200
    assert extended.json()["visit_state"] == "on_site"
    assert (await desk.get("/submissions/overdue")).json() == []

    # Checking out is the other answer, and also clears it.
    submission = await FormSubmission.get(submission_id)
    submission.due_at = utcnow() - timedelta(minutes=1)
    await submission.save()
    assert len((await desk.get("/submissions/overdue")).json()) == 1
    await desk.post(f"/submissions/{submission_id}/check-out")
    assert (await desk.get("/submissions/overdue")).json() == []


async def test_reception_can_scan_a_badge_it_did_not_submit(desk, admin, seeded):
    """Visibility is uniform, so the desk can already open the full record; a
    signed badge gets them the visit view and the check-in the same way, without
    needing to know who typed the original request."""
    submission_id = await _approved(admin, admin, seeded)
    assert (await desk.get(f"/submissions/{submission_id}")).status_code == 200
    code = badge_service.sign(submission_id)
    assert (await desk.post("/submissions/verify", json={"code": code})).status_code == 200
    assert (await desk.post(f"/submissions/{submission_id}/check-in")).status_code == 200


async def test_approval_default_duration_is_applied(desk, admin, seeded):
    submission_id = await _approved(desk, admin, seeded)
    submission = await FormSubmission.get(submission_id)
    assert submission.allowed_minutes == settings.default_visit_minutes


# --- phase 2: the public visitor portal ---


async def _request_from_visitor(public, seeded, depts, *, department="hr", approver_name="Hema Rao",
                               expect: int = 201, **overrides) -> dict:
    """Post a request the way the portal does: look the department and approver up
    through the public routes first, so the test exercises the path a visitor takes.

    `expect` is for the portal's abuse limits (see test_public_abuse.py), which are only
    observable as a refusal -- the assertion has to be able to want something else."""
    department_id = str(depts[department].id)
    approvers = (await public.get(f"/public/departments/{department_id}/approvers")).json()
    approver_id = next(a["id"] for a in approvers if a["full_name"] == approver_name)
    response = await public.post(
        "/public/submissions",
        json={
            "template_id": str(seeded.id),
            "department_id": department_id,
            "requested_approver_id": approver_id,
            "data": {**VALID_VISITOR, **overrides},
        },
    )
    assert response.status_code == expect, response.text
    return response.json()


async def test_visitor_portal_is_reachable_without_a_session(public, seeded, depts):
    form = await public.get("/public/form")
    assert form.status_code == 200
    assert form.json()["id"] == str(seeded.id)
    assert [f["key"] for f in form.json()["fields"]][0] == "visitor_name"

    departments = (await public.get("/public/departments")).json()
    assert {d["name"] for d in departments} == {"HR", "ISMS"}

    # Choosing a department reveals who approves for it -- names only. An
    # unauthenticated caller must not be able to harvest staff email addresses.
    approvers = (await public.get(f"/public/departments/{depts['hr'].id}/approvers")).json()
    assert {a["full_name"] for a in approvers} == {"Hema Rao", "Hari Rai"}
    assert all("email" not in a for a in approvers)


async def test_public_request_is_routed_and_scheduled(public, seeded, depts):
    body = await _request_from_visitor(public, seeded, depts)
    # Narrow response: a reference to quote, not the record back.
    assert set(body) == {"id", "reference", "message"}
    # Signed, not derived from the id -- see test_reference_codes_are_not_guessable.
    assert body["reference"] != body["id"][-8:].upper()
    assert "HR" in body["message"] and "Hema Rao" in body["message"]

    submission = await FormSubmission.get(body["id"])
    assert submission.status == "pending"
    assert submission.source == "public"
    assert submission.department_name == "HR"
    assert submission.requested_approver_name == "Hema Rao"
    assert submission.submitted_by is None  # no account behind it
    assert submission.submitted_by_email == "ada@example.com"

    # 14:30 on 2026-08-10 in Asia/Kolkata is 09:00 UTC. Storing the wall clock
    # verbatim would put every calendar block 5h30m out.
    assert as_utc(submission.scheduled_at) == datetime(2026, 8, 10, 9, 0, tzinfo=UTC)


async def test_public_request_cannot_forge_the_department_approver_pair(public, seeded, depts):
    """The one thing a hand-rolled body could get wrong on purpose: naming an HR
    admin against ISMS would route the request to people who cannot see it."""
    hr_id, isms_id = str(depts["hr"].id), str(depts["isms"].id)
    approvers = (await public.get(f"/public/departments/{hr_id}/approvers")).json()

    mismatched = await public.post(
        "/public/submissions",
        json={
            "template_id": str(seeded.id),
            "department_id": isms_id,
            "requested_approver_id": approvers[0]["id"],
            "data": VALID_VISITOR,
        },
    )
    assert mismatched.status_code == 400
    assert "ISMS" in mismatched.json()["detail"]
    assert await FormSubmission.find_all().count() == 0


def test_host_rules_pick_the_first_matching_rule():
    rules = [
        HostRule(field="purpose", equals="Interview", department_ids=["hr"]),
        HostRule(field="purpose", equals="Delivery", department_ids=["it", "ws"]),
    ]
    assert routing.allowed_department_ids(rules, {"purpose": "Interview"}) == {"hr"}
    assert routing.allowed_department_ids(rules, {"purpose": "Delivery"}) == {"it", "ws"}
    assert routing.allowed_department_ids(rules, {"purpose": "Meeting"}) is None  # no rule
    assert routing.allowed_department_ids([], {"purpose": "Interview"}) is None
    assert routing.allowed_department_ids(rules, {}) is None


async def test_host_rules_limit_who_can_host_a_purpose(public, seeded, depts):
    """The picker hides other departments, but a hand-rolled body must be refused too."""
    seeded.host_rules = [
        HostRule(field="purpose", equals="Interview", department_ids=[str(depts["hr"].id)])
    ]
    await seeded.save()

    await _request_from_visitor(public, seeded, depts, purpose="Interview")  # HR: fine
    isms_id = str(depts["isms"].id)
    isms_host = (await public.get(f"/public/departments/{isms_id}/approvers")).json()[0]["id"]

    def body(purpose):
        return {
            "template_id": str(seeded.id),
            "department_id": isms_id,
            "requested_approver_id": isms_host,
            "data": {**VALID_VISITOR, "purpose": purpose},
        }

    refused = await public.post("/public/submissions", json=body("Interview"))
    assert refused.status_code == 422, refused.text
    assert await FormSubmission.find_all().count() == 1

    # A purpose with no rule is unrestricted.
    assert (await public.post("/public/submissions", json=body("Meeting"))).status_code == 201

    # "Someone else" by email would sidestep a rule, so it is refused as well.
    with pytest.raises(ValidationFailed):
        routing.enforce_host_rules(seeded.host_rules, {"purpose": "Interview"}, None, "x@y.in")


async def test_host_rules_are_edited_through_the_form_and_must_make_sense(admin, public, seeded, depts):
    rule = {"field": "purpose", "equals": "Interview", "department_ids": [str(depts["hr"].id)]}
    saved = await admin.patch(f"/forms/{seeded.id}", json={"host_rules": [rule]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["host_rules"] == [rule]
    # The visitor portal gets the rules too -- that is how its picker filters.
    assert (await public.get("/public/form")).json()["host_rules"] == [rule]

    for bad in (
        {**rule, "field": "visitor_name"},  # not a dropdown
        {**rule, "field": "nope"},  # not on the form
        {**rule, "equals": "Moonwalk"},  # not one of its options
    ):
        refused = await admin.patch(f"/forms/{seeded.id}", json={"host_rules": [bad]})
        assert refused.status_code == 422, bad
    assert (await admin.patch(f"/forms/{seeded.id}", json={"host_rules": []})).json()["host_rules"] == []


async def test_show_as_host_controls_who_is_listed(admin, public, seeded, depts):
    hr_id = str(depts["hr"].id)

    async def listed():
        found = await public.get(f"/public/departments/{hr_id}/approvers")
        return {a["full_name"] for a in found.json()}

    owner = await User.find_one(User.full_name == "Owner")
    hema = await User.find_one(User.full_name == "Hema Rao")
    assert await listed() == {"Hema Rao", "Hari Rai"}  # super admins are not hosts by default

    # A super admin opts in, and needs a department to be listed under.
    await admin.patch(f"/users/{owner.id}", json={"departments": [hr_id], "show_as_host": True})
    assert await listed() == {"Hema Rao", "Hari Rai", "Owner"}

    # An admin opts out: gone from the picker, still an approver.
    patched = await admin.patch(f"/users/{hema.id}", json={"show_as_host": False})
    assert patched.json()["show_as_host"] is False
    assert await listed() == {"Hari Rai", "Owner"}
    assert "Hema Rao" in {u.full_name for u in await routing.approvers_for(hr_id)}

    # ...and a hand-rolled request naming the hidden admin is refused, the listed
    # super admin is accepted.
    def body(approver):
        return {
            "template_id": str(seeded.id),
            "department_id": hr_id,
            "requested_approver_id": str(approver.id),
            "data": VALID_VISITOR,
        }

    assert (await public.post("/public/submissions", json=body(hema))).status_code == 400
    assert (await public.post("/public/submissions", json=body(owner))).status_code == 201

    await admin.patch(f"/users/{owner.id}", json={"show_as_host": False})
    assert await listed() == {"Hari Rai"}


async def test_public_departments_hide_what_nobody_can_approve(public, seeded, depts):
    """A department with no active admin would park requests in an unread queue."""
    orphan = await Department(name="Facilities", slug="facilities").insert()
    listed = (await public.get("/public/departments")).json()
    assert "Facilities" not in {d["name"] for d in listed}

    # And it cannot be reached by quoting its id either.
    assert (await public.get(f"/public/departments/{orphan.id}/approvers")).status_code == 404


async def test_public_request_runs_the_same_validator(public, seeded, depts):
    department_id = str(depts["hr"].id)
    approvers = (await public.get(f"/public/departments/{department_id}/approvers")).json()
    response = await public.post(
        "/public/submissions",
        json={
            "template_id": str(seeded.id),
            "department_id": department_id,
            "requested_approver_id": approvers[0]["id"],
            "data": {**VALID_VISITOR, "email": "not-an-email", "visitor_name": ""},
        },
    )
    assert response.status_code == 422
    assert set(response.json()["errors"]) == {"email", "visitor_name"}


async def test_public_upload_accepts_a_photo_but_not_a_pdf(public):
    ok = await public.post("/public/files", files={"file": ("me.png", _png(), "image/png")})
    assert ok.status_code == 201
    assert ok.json()["blob_path"].startswith("photos/")

    pdf = await public.post("/public/files", files={"file": ("x.pdf", b"%PDF-1.4 x", "image/png")})
    assert pdf.status_code == 415


async def test_archived_public_form_stops_accepting_requests(admin, public, seeded, depts):
    await admin.post(f"/forms/{seeded.id}/archive")
    assert (await public.get("/public/form")).status_code == 404
    department_id = str(depts["hr"].id)
    refused = await public.post(
        "/public/submissions",
        json={
            "template_id": str(seeded.id),
            "department_id": department_id,
            "requested_approver_id": department_id,  # never reached
            "data": VALID_VISITOR,
        },
    )
    assert refused.status_code == 409


# --- phase 2: department scoping ---


async def test_department_admins_see_every_department_but_approve_only_their_own(
    public, hr, isms, admin, seeded, depts
):
    hr_request = await _request_from_visitor(public, seeded, depts)
    isms_request = await _request_from_visitor(
        public, seeded, depts, department="isms", approver_name="Iqbal Sen"
    )

    both = {hr_request["id"], isms_request["id"]}
    assert {r["id"] for r in (await hr.get("/submissions")).json()["items"]} == both
    assert {r["id"] for r in (await isms.get("/submissions")).json()["items"]} == both
    assert (await admin.get("/submissions")).json()["total"] == 2

    # Visibility is uniform -- everyone can open the full record...
    assert (await isms.get(f"/submissions/{hr_request['id']}")).status_code == 200
    assert (await hr.get(f"/submissions/{hr_request['id']}")).status_code == 200
    assert (await admin.get(f"/submissions/{hr_request['id']}")).status_code == 200

    # ...but only the requested department's admin (or super admin) may decide it.
    # 404, not 403: an ISMS admin poking at an HR request must not learn it exists
    # in a queue they cannot see into.
    assert (await isms.post(f"/submissions/{hr_request['id']}/approve", json={})).status_code == 404


async def test_admin_with_no_department_sees_but_cannot_approve(public, unassigned, seeded, depts):
    request = await _request_from_visitor(public, seeded, depts)
    assert (await unassigned.get("/submissions")).json()["total"] == 1
    assert (await unassigned.get(f"/submissions/{request['id']}")).status_code == 200
    assert (await unassigned.post(f"/submissions/{request['id']}/approve", json={})).status_code == 404


async def test_any_admin_of_the_department_can_approve(public, hr2, isms, seeded, depts):
    """The visitor asked for Hema Rao. Hari Rai -- same department -- approves it,
    so a request does not stall because one person is on leave. Iqbal Sen, in
    another department, cannot touch it at all."""
    request = await _request_from_visitor(public, seeded, depts, approver_name="Hema Rao")

    assert (await isms.post(f"/submissions/{request['id']}/approve", json={})).status_code == 404

    approved = await hr2.post(f"/submissions/{request['id']}/approve", json={"allowed_minutes": 90})
    assert approved.status_code == 200
    body = approved.json()
    assert body["reviewed_by_email"] == "hr2@example.com"
    assert body["requested_approver_name"] == "Hema Rao"  # who was asked, still recorded
    assert body["allowed_minutes"] == 90
    assert body["badge_blob_path"]


async def test_badge_is_the_company_mark_on_white_with_no_form_band(public, hr, seeded, depts):
    """The header is the centred company lockup and nothing else. The navy band naming
    the form and the department used to sit at y=100; a badge belongs to the company,
    and reception reads the department off the screen."""
    request = await _request_from_visitor(public, seeded, depts)
    approved = await hr.post(f"/submissions/{request['id']}/approve", json={})
    image = Image.open(io.BytesIO(storage.download(approved.json()["badge_blob_path"]))).convert("RGB")
    assert image.size == (badge_service.W, badge_service.H)
    # Orange accent rule along the very top edge, and white where the band was.
    assert image.getpixel((10, 2)) == (223, 100, 4)
    assert image.getpixel((10, 100)) == (255, 255, 255)

    # The lockup is centred, not pinned left: the old layout started it at x=46, so
    # the left margin has to be clear now and the middle has to carry ink.
    def inked(box: tuple[int, int, int, int]) -> int:
        raw = image.crop(box).tobytes()
        return sum(1 for i in range(0, len(raw), 3) if raw[i] + raw[i + 1] + raw[i + 2] < 600)

    assert inked((10, 30, 120, 100)) == 0
    assert inked((160, 30, 460, 100)) > 500


def test_the_badge_prints_no_contact_details():
    """Company and purpose, and nothing that identifies the visitor beyond their name.

    Email, phone and host were all on the badge and are deliberately gone: a lanyard is
    worn through every room in the building, and printing somebody's address on it
    publishes it to all of them.
    """
    rows = badge_service.detail_rows(VISITOR_FIELDS, VALID_VISITOR)
    assert [label for label, _ in rows] == ["Date and Time", "Company", "Purpose of Visit"]
    assert not {"Email", "Phone", "Host"} & {label for label, _ in rows}

    # Every row is labelled, and the date is set for a human rather than a parser.
    assert dict(rows)["Date and Time"] == "10 Aug 2026  ·  14:30"
    assert dict(rows)["Company"] == "Analytical Engines Ltd"


def test_the_badge_says_so_when_the_visit_has_no_date():
    """A blank line under a missing label is what the old layout printed, and it is
    indistinguishable from the row not existing. Reception has to be able to tell."""
    fields = [f for f in VISITOR_FIELDS if f.type not in ("date", "time")]
    rows = dict(badge_service.detail_rows(fields, VALID_VISITOR))
    assert rows["Date and Time"] == "Not given"


def test_the_badge_row_cap_protects_the_code_block():
    """A template with more answers than the canvas allows drops the extras rather than
    running them into the QR. Three rows is the budget."""
    wordy = [
        FieldDef(key="visitor_name", type="text", label="Name", order=1),
        *[FieldDef(key=f"extra_{i}", type="text", label=f"Extra {i}", order=i + 1) for i in range(6)],
    ]
    data = {"visitor_name": "Ada", **{f"extra_{i}": f"value {i}" for i in range(6)}}
    assert len(badge_service.detail_rows(wordy, data)) == 3


async def test_badge_row_and_code_block_do_not_collide(public, hr, seeded, depts):
    """The layout is a fixed pixel budget -- grow the header or the photo and the last
    row silently falls off the bottom, or worse, lands on the QR. Exactly the kind of
    regression nobody notices until a printed badge is useless."""
    request = await _request_from_visitor(public, seeded, depts)
    approved = await hr.post(f"/submissions/{request['id']}/approve", json={})
    image = Image.open(io.BytesIO(storage.download(approved.json()["badge_blob_path"]))).convert("RGB")

    def inked(top: int, height: int) -> int:
        raw = image.crop((50, top, 570, top + height)).tobytes()  # RGB triples
        return sum(1 for i in range(0, len(raw), 3) if raw[i] + raw[i + 1] + raw[i + 2] < 600)

    # Every position is read off badge_service's own constants rather than hardcoded,
    # so a deliberate layout change moves this test with it while an accidental one
    # still fails. The old copy hardcoded five pixel offsets and silently went on
    # passing against a layout it no longer described.
    #
    # The VISITOR designation, between the photo and the name: a solid navy pill, so
    # what somebody *is* reads from across a room before their name is legible, set at
    # the ID line's font size. Counted rather than sampled at a fixed pixel -- the pill
    # is only as wide as the font makes it, and this suite runs on machines with Segoe
    # and machines with DejaVu.
    band = image.crop(
        (0, badge_service.PILL_TOP, image.width, badge_service.PILL_TOP + badge_service.PILL_H)
    ).tobytes()
    navy = sum(
        1
        for i in range(0, len(band), 3)
        if (band[i], band[i + 1], band[i + 2]) == (5, 28, 44)
    )
    assert navy > 2000, navy

    # Three labelled rows under the divider, every one with ink. "Ada Lovelace" fits on
    # one line, so the divider sits one line-height below the name.
    rows_top = badge_service.NAME_TOP + badge_service.NAME_LINE_H + badge_service.ROWS_GAP
    assert all(
        inked(rows_top + index * badge_service.ROW_H, badge_service.ROW_H) > 50
        for index in range(3)
    )

    # Clear air from the last row all the way down to the QR block.
    rows_bottom = rows_top + 3 * badge_service.ROW_H
    qr_top = badge_service.H - 254
    assert rows_bottom < qr_top, "the rows run into the QR"
    assert inked(rows_bottom, qr_top - rows_bottom) == 0

    # And the ID line under the QR is set large and bold, so it carries real ink.
    assert inked(image.height - 88, 40) > 400


async def test_badge_still_renders_without_the_logo_asset(public, hr, seeded, depts, monkeypatch):
    """A missing or corrupt brand asset must degrade to the wordmark, never fail
    somebody's approval."""
    monkeypatch.setattr(badge_service, "LOGO_PATH", Path("does-not-exist.png"))
    request = await _request_from_visitor(public, seeded, depts)
    approved = await hr.post(f"/submissions/{request['id']}/approve", json={})
    assert approved.status_code == 200
    image = Image.open(io.BytesIO(storage.download(approved.json()["badge_blob_path"])))
    assert image.size == (badge_service.W, badge_service.H)


async def test_overdue_alert_is_scoped_to_the_department(public, hr, isms, desk, seeded, depts):
    request = await _request_from_visitor(public, seeded, depts)
    await hr.post(f"/submissions/{request['id']}/approve", json={"allowed_minutes": 60})
    await desk.post(f"/submissions/{request['id']}/check-in")

    submission = await FormSubmission.get(request["id"])
    submission.due_at = utcnow() - timedelta(minutes=5)
    await submission.save()

    # The desk staffs one door for the whole building, so they see every overstay.
    assert [v["id"] for v in (await desk.get("/submissions/overdue")).json()] == [request["id"]]
    assert [v["id"] for v in (await hr.get("/submissions/overdue")).json()] == [request["id"]]
    # ISMS is not nagged about an HR visitor.
    assert (await isms.get("/submissions/overdue")).json() == []


# --- phase 2: departments are super-admin territory ---


async def test_only_a_super_admin_manages_departments(admin, hr, desk, depts):
    for client in (hr, desk):
        assert (await client.get("/departments")).status_code == 403
        assert (await client.post("/departments", json={"name": "X", "slug": "x"})).status_code == 403

    created = await admin.post("/departments", json={"name": "Legal", "slug": "legal"})
    assert created.status_code == 201
    assert created.json()["approvers"] == []  # nobody assigned yet, and it shows

    duplicate = await admin.post("/departments", json={"name": "Legal 2", "slug": "legal"})
    assert duplicate.status_code == 409

    # Deactivated, never orphaned by a toggle: submissions hold a department_id forever
    # until an explicit delete (see the department-deletion tests below) decides what
    # happens to them.
    patched = await admin.patch(f"/departments/{created.json()['id']}", json={"is_active": False})
    assert patched.status_code == 200 and patched.json()["is_active"] is False
    assert (await admin.get("/departments")).json()  # still listed for the owner

    # Name, slug and description are all editable after creation.
    renamed = await admin.patch(
        f"/departments/{created.json()['id']}",
        json={"name": "Legal Affairs", "slug": "legal-affairs", "description": "Contracts and disputes."},
    )
    assert renamed.status_code == 200
    body = renamed.json()
    assert body["name"] == "Legal Affairs"
    assert body["slug"] == "legal-affairs"
    assert body["description"] == "Contracts and disputes."

    # A slug collision on edit is rejected the same way it is on create.
    collide = await admin.patch(
        f"/departments/{created.json()['id']}", json={"slug": "hr"}
    )
    assert collide.status_code == 409


async def test_deleting_a_department_with_no_submissions_just_deletes_it(admin, depts):
    legal = await Department(name="Legal", slug="legal").insert()

    deleted = await admin.delete(f"/departments/{legal.id}")
    assert deleted.status_code == 204

    remaining = {d["slug"] for d in (await admin.get("/departments")).json()}
    assert "legal" not in remaining

    entry = await AuditLog.find_one({"action": "department_deleted", "entity_id": str(legal.id)})
    assert entry is not None
    assert entry.meta["submissions_affected"] == 0
    assert entry.meta["reassigned_to"] is None


async def test_deleting_a_department_can_reassign_its_submissions(public, admin, seeded, depts):
    request = await _request_from_visitor(public, seeded, depts, department="hr")
    hr_id = str(depts["hr"].id)
    isms_id = str(depts["isms"].id)

    deleted = await admin.delete(f"/departments/{hr_id}?reassign_to={isms_id}")
    assert deleted.status_code == 204

    submission = await FormSubmission.get(request["id"])
    assert submission.department_id == isms_id
    assert submission.department_name == "ISMS"

    entry = await AuditLog.find_one({"action": "department_deleted", "entity_id": hr_id})
    assert entry.meta["submissions_affected"] == 1
    assert entry.meta["reassigned_to"] == isms_id


async def test_deleting_a_department_can_orphan_its_submissions(public, admin, seeded, depts):
    request = await _request_from_visitor(public, seeded, depts, department="hr")
    hr_id = str(depts["hr"].id)

    deleted = await admin.delete(f"/departments/{hr_id}")
    assert deleted.status_code == 204

    submission = await FormSubmission.get(request["id"])
    assert submission.department_id is None
    # The name survives the id: the record stays readable, it just belongs to nobody.
    assert submission.department_name == "HR"


async def test_deleting_a_department_rejects_bad_reassignment_targets(admin, depts):
    hr_id = str(depts["hr"].id)

    self_reassign = await admin.delete(f"/departments/{hr_id}?reassign_to={hr_id}")
    assert self_reassign.status_code == 400

    unknown = await admin.delete(f"/departments/{hr_id}?reassign_to=000000000000000000000000")
    assert unknown.status_code == 404

    # Neither attempt actually deleted it.
    assert (await admin.get(f"/departments")).json()


async def test_deleting_a_department_requires_super_admin(hr, depts):
    assert (await hr.delete(f"/departments/{depts['hr'].id}")).status_code == 403


async def test_department_admin_cannot_build_forms_or_users(hr, seeded):
    """Approving visits is not the same job as owning the platform."""
    assert (await hr.get("/users")).status_code == 403
    assert (await hr.post("/forms", json={"name": "X", "slug": "x", "fields": []})).status_code == 403
    assert (await hr.post(f"/forms/{seeded.id}/archive")).status_code == 403
    # But they do fill forms in, so reading published ones still works.
    assert (await hr.get("/forms")).status_code == 200


async def test_assigning_departments_rejects_unknown_ids(admin, depts):
    ok = await admin.post(
        "/users",
        json={
            "email": "new@example.com",
            "password": NEW_ACCOUNT_PASSWORD,
            "full_name": "New Admin",
            "role": "admin",
            "departments": [str(depts["hr"].id)],
        },
    )
    assert ok.status_code == 201
    assert ok.json()["departments"] == [str(depts["hr"].id)]

    bad = await admin.post(
        "/users",
        json={
            "email": "bad@example.com",
            "password": NEW_ACCOUNT_PASSWORD,
            "full_name": "Bad",
            "role": "admin",
            "departments": ["not-an-objectid"],
        },
    )
    assert bad.status_code == 400

    # Departments are meaningless on the other roles, so they are not kept.
    demoted = await admin.patch(f"/users/{ok.json()['id']}", json={"role": "receptionist"})
    assert demoted.json()["departments"] == []


# --- phase 2: the schedule ---


async def test_calendar_shows_approved_visits_uniformly(public, hr, isms, desk, admin, seeded, depts):
    hr_request = await _request_from_visitor(public, seeded, depts)
    isms_request = await _request_from_visitor(
        public, seeded, depts, department="isms", approver_name="Iqbal Sen"
    )
    window = {"from": "2026-08-01", "to": "2026-08-31"}

    # Pending visits are not on the schedule -- only approved ones are real.
    assert (await desk.get("/calendar", params=window)).json() == []

    await hr.post(f"/submissions/{hr_request['id']}/approve", json={"allowed_minutes": 60})
    await isms.post(f"/submissions/{isms_request['id']}/approve", json={})

    entry = next(e for e in (await hr.get("/calendar", params=window)).json() if e["id"] == hr_request["id"])
    assert entry["department_name"] == "HR"
    assert entry["requested_approver_name"] == "Hema Rao"
    assert entry["visitor_name"] == "Ada Lovelace"
    assert entry["visit_state"] == "not_checked_in"
    assert entry["allowed_minutes"] == 60
    assert "data" not in entry  # a schedule is who and when, not form answers

    # Visibility is uniform: everyone -- the desk, any department admin, super
    # admin -- sees both approved visits on the schedule.
    for client in (desk, hr, isms, admin):
        assert len((await client.get("/calendar", params=window)).json()) == 2


async def test_calendar_range_is_bounded(public, hr, seeded, depts):
    request = await _request_from_visitor(public, seeded, depts)
    await hr.post(f"/submissions/{request['id']}/approve", json={})

    # Outside the window: absent, not silently included.
    assert (await hr.get("/calendar", params={"from": "2026-09-01", "to": "2026-09-30"})).json() == []
    assert (
        await hr.get("/calendar", params={"from": "2026-08-31", "to": "2026-08-01"})
    ).status_code == 400
    assert (
        await hr.get("/calendar", params={"from": "2026-01-01", "to": "2026-12-31"})
    ).status_code == 400


async def test_calendar_tracks_the_visit_through_the_day(public, hr, desk, seeded, depts):
    request = await _request_from_visitor(public, seeded, depts)
    await hr.post(f"/submissions/{request['id']}/approve", json={"allowed_minutes": 30})
    window = {"from": "2026-08-01", "to": "2026-08-31"}

    async def state() -> str:
        return (await hr.get("/calendar", params=window)).json()[0]["visit_state"]

    assert await state() == "not_checked_in"
    await desk.post(f"/submissions/{request['id']}/check-in")
    assert await state() == "on_site"

    submission = await FormSubmission.get(request["id"])
    submission.due_at = utcnow() - timedelta(minutes=1)
    await submission.save()
    assert await state() == "overdue"

    await desk.post(f"/submissions/{request['id']}/check-out")
    assert await state() == "checked_out"


async def test_staff_can_route_a_walk_in_to_a_department(desk, hr, seeded, depts):
    """Reception fills the form for someone at the door; it routes exactly the same
    way a self-service request does."""
    created = await desk.post(
        "/submissions",
        json={
            "template_id": str(seeded.id),
            "department_id": str(depts["hr"].id),
            "data": VALID_VISITOR,
        },
    )
    assert created.status_code == 201
    assert created.json()["department_name"] == "HR"
    assert created.json()["source"] == "staff"
    assert created.json()["requested_approver_name"] is None  # nobody named, still routable
    assert (await hr.get(f"/submissions/{created.json()['id']}")).status_code == 200


async def test_builder_rejects_a_broken_condition(admin):
    """A show_if naming a field that is not on the form hides it on every submission.
    Catching it at save time beats an admin discovering it from a visitor complaint."""
    base = {"key": "gate", "type": "boolean", "label": "Gate", "order": 1}
    dangling = {
        "key": "detail", "type": "text", "label": "Detail", "order": 2,
        "show_if": {"field": "not_a_field", "equals": True},
    }
    response = await admin.post(
        "/forms", json={"name": "Broken", "slug": "broken", "fields": [base, dangling]}
    )
    assert response.status_code == 400
    assert "not a field on this form" in response.json()["detail"]

    self_ref = {**dangling, "show_if": {"field": "detail", "equals": True}}
    response = await admin.post(
        "/forms", json={"name": "Loop", "slug": "loop", "fields": [base, self_ref]}
    )
    assert response.status_code == 400
    assert "cannot depend on itself" in response.json()["detail"]

    # The valid version saves, and the condition survives the round trip.
    good = {**dangling, "show_if": {"field": "gate", "equals": True}}
    created = await admin.post(
        "/forms", json={"name": "Gated", "slug": "gated", "fields": [base, good]}
    )
    assert created.status_code == 201
    assert created.json()["fields"][1]["show_if"] == {"field": "gate", "equals": True}


async def test_a_visitor_bringing_nothing_can_still_submit(public, seeded, depts):
    """End to end through the public route: answer "no" to both device questions
    and every group behind them is neither required nor stored."""
    department_id = str(depts["hr"].id)
    approvers = (await public.get(f"/public/departments/{department_id}/approvers")).json()
    groups = {group for _, group in ELECTRONICS_PAIRS}
    payload = {k: v for k, v in VALID_VISITOR.items() if k not in groups}

    response = await public.post(
        "/public/submissions",
        json={
            "template_id": str(seeded.id),
            "department_id": department_id,
            "requested_approver_id": approvers[0]["id"],
            "data": {**payload, **{gate: False for gate, _ in ELECTRONICS_PAIRS}},
        },
    )
    assert response.status_code == 201, response.text
    submission = await FormSubmission.get(response.json()["id"])
    for gate, group in ELECTRONICS_PAIRS:
        assert submission.data[gate] is False, gate
        assert submission.data[group] == [], group


async def test_each_device_question_stands_on_its_own(public, seeded, depts):
    """A gadget and a pen drive, nothing else -- the point of keeping storage as its
    own question. Reception reads the categories, not a list the visitor had to
    classify themselves."""
    body = await _request_from_visitor(public, seeded, depts)
    submission = await FormSubmission.get(body["id"])

    assert [row["model_name"] for row in submission.data["gadgets"]] == [
        "Dell XPS 13", "Apple MacBook Air",
    ]
    assert submission.data["storage_devices"][0]["type_capacity"] == "Pen drive, 64 GB"


async def test_the_host_is_the_approver_the_visitor_picked(public, hr, seeded, depts):
    """No `host` answer exists on the built-in form any more -- the Host dropdown
    writes the choice to requested_approver_name. Everywhere that used to read
    data["host"] has to fall through to it, or reception loses the one line telling
    them who to call."""
    body = await _request_from_visitor(public, seeded, depts, approver_name="Hema Rao")
    submission = await FormSubmission.get(body["id"])
    assert "host" not in submission.data
    assert submission.requested_approver_name == "Hema Rao"

    approved = await hr.post(f"/submissions/{body['id']}/approve", json={})
    assert approved.status_code == 200

    verified = await hr.post("/submissions/verify", json={"code": badge_service.sign(body["id"])})
    assert verified.json()["host"] == "Hema Rao"

    day = submission.scheduled_at.date().isoformat()
    entries = (await hr.get("/calendar", params={"from": day, "to": day})).json()
    assert [e["host"] for e in entries] == ["Hema Rao"]


async def test_a_template_with_its_own_host_field_still_wins(desk, seeded, admin):
    """The fallback is a fallback. A form that genuinely asks "who are you seeing?"
    keeps answering with the answer, not with whoever approves it."""
    await admin.patch(
        f"/forms/{seeded.id}",
        json={
            "fields": [
                {"key": "visitor_name", "type": "text", "label": "Name", "required": True,
                 "order": 1},
                {"key": "host", "type": "text", "label": "Host", "order": 2},
                # This template is the public one, which may not lose its email field --
                # see forms._check_public_email. Irrelevant to what the test proves, and
                # it has to be here for the edit to be allowed at all.
                {"key": "email", "type": "email", "label": "Email", "required": True,
                 "order": 3},
            ]
        },
    )
    created = await desk.post(
        "/submissions",
        json={
            "template_id": str(seeded.id),
            "data": {"visitor_name": "Ada", "host": "R Patel", "email": "ada@example.com"},
        },
    )
    submission_id = created.json()["id"]
    await admin.post(f"/submissions/{submission_id}/approve", json={})
    verified = await admin.post(
        "/submissions/verify", json={"code": badge_service.sign(submission_id)}
    )
    assert verified.json()["host"] == "R Patel"


# --- today at the door: the lobby board, and a visitor stamping themselves in ---


def _today_local() -> str:
    """Today as the site's wall clock sees it -- which is what "planned for today"
    means at the door, and not necessarily today in UTC."""
    return datetime.now(site_zone()).date().isoformat()


async def test_public_today_is_the_days_board_and_nothing_more(public, hr, seeded, depts):
    today = await _request_from_visitor(public, seeded, depts, visit_date=_today_local())
    await _request_from_visitor(public, seeded, depts, visit_date="2026-12-24")

    rows = (await public.get("/public/today")).json()
    assert [r["reference"] for r in rows] == [today["reference"]]

    row = rows[0]
    assert row["visitor_name"] == "Ada Lovelace"
    assert row["company"] == "Analytical Engines Ltd"
    assert row["host"] == "Hema Rao"
    assert row["department_name"] == "HR"
    assert (row["status"], row["visit_state"]) == ("pending", "not_approved")
    # Unauthenticated, so the payload stops at "who is expected". No contact details,
    # no photo, no answers, and no submission id to walk back to the record.
    assert not set(row) & {"id", "contact", "photo_path", "data", "email", "phone"}


async def test_active_and_history_partition_the_register(admin, seeded, depts):
    """The Requests screen defaults to `visit_state=active`, so anything the pair fails
    to cover is a request that has vanished from the product.

    Asserted as a partition rather than as two independent filters on purpose: the bug
    worth fearing is not a mislabelled row, it is a row in neither half. Both are built
    by negating one list in `_settled_clauses`, and this is what pins that property shut
    if somebody edits one branch and not the other.
    """
    now = utcnow()
    past, future = now - timedelta(hours=3), now + timedelta(hours=3)
    cases = {
        "pending_future": dict(status="pending", scheduled_at=future),
        "pending_undated": dict(status="pending", scheduled_at=None),
        "approved_upcoming": dict(status="approved", scheduled_at=future),
        # No date was ever set, so none has passed -- this visitor may still walk in and
        # must stay where somebody can check them in. The `no_show` filter counts a null
        # as passed; active/history deliberately does not. See _settled_clauses.
        "approved_undated": dict(status="approved", scheduled_at=None),
        "no_show": dict(status="approved", scheduled_at=past),
        "on_site": dict(status="approved", scheduled_at=past, checked_in_at=past, due_at=future),
        # Still in the building on the record, however late. Active, or the desk loses
        # sight of someone who never signed out.
        "overdue": dict(status="approved", scheduled_at=past, checked_in_at=past, due_at=past),
        "checked_out": dict(
            status="approved", scheduled_at=past, checked_in_at=past, checked_out_at=past
        ),
        "rejected": dict(status="rejected", scheduled_at=future),
    }
    # Labelled by address rather than by the summary columns: `summary.primary` is
    # derived through the template snapshot, and carrying a whole snapshot per row here
    # would be scaffolding in service of a label. `submitted_by_email` is on the list
    # response directly and is also one of the fields `q` searches, which the last
    # assertion needs.
    for index, (label, fields) in enumerate(cases.items()):
        await FormSubmission(
            template_id=str(seeded.id),
            template_name=seeded.name,
            template_snapshot=[],
            data={},
            source="public",
            submitted_by_email=f"{label}@example.com",
            reference=f"PART{index:03d}",
            department_id=str(depts["hr"].id),
            **fields,
        ).insert()

    async def names(**params):
        body = (await admin.get("/submissions", params={"page_size": 100, **params})).json()
        return {
            (row["submitted_by_email"] or "").partition("@")[0] for row in body["items"]
        } & set(cases)

    active = await names(visit_state="active")
    history = await names(visit_state="history")

    assert active == {
        "pending_future",
        "pending_undated",
        "approved_upcoming",
        "approved_undated",
        "on_site",
        "overdue",
    }
    assert history == {"no_show", "checked_out", "rejected"}
    assert not active & history, "a request cannot be both settled and outstanding"
    assert active | history == set(cases), "every request must land in one of the two"

    # And the split has to survive the search box, which owns Mongo's `$or` -- assigning
    # a second one would silently drop whichever went first.
    found = await names(visit_state="history", q="checked_out")
    assert found == {"checked_out"}


async def test_a_rejected_visit_leaves_the_board(public, hr, seeded, depts):
    body = await _request_from_visitor(public, seeded, depts, visit_date=_today_local())
    assert len((await public.get("/public/today")).json()) == 1

    await hr.post(f"/submissions/{body['id']}/reject", json={"note": "Not this week"})
    assert (await public.get("/public/today")).json() == []

    # The code keeps reading. A turned-down visitor should learn that from the portal
    # rather than from a reference that has quietly stopped working -- the same reason the
    # lookup no longer hides a visit booked for another day. The note stays private:
    # PublicVisitOut carries the status and nothing the approver typed.
    turned_down = await public.post("/public/visit", json={"code": body["reference"]})
    assert turned_down.status_code == 200, turned_down.text
    assert turned_down.json()["status"] == "rejected"
    assert "Not this week" not in turned_down.text

    # Reading it is all they can do: there is nothing to stamp into.
    refused = await public.post("/public/visit/check-in", json={"code": body["reference"]})
    assert refused.status_code == 409, refused.text


async def test_a_visitor_can_check_themselves_in_and_out(public, hr, seeded, depts):
    body = await _request_from_visitor(public, seeded, depts, visit_date=_today_local())
    code = body["reference"]
    submission = await FormSubmission.get(body["id"])
    assert visits.reference(submission) == code  # the badge prints this same string

    # Nothing to stamp into until somebody approves it.
    assert (await public.post("/public/visit/check-in", json={"code": code})).status_code == 409
    await hr.post(f"/submissions/{body['id']}/approve", json={"allowed_minutes": 60})

    waiting = await public.post("/public/visit", json={"code": code})
    assert waiting.json()["visit_state"] == "not_checked_in"

    entered = await public.post("/public/visit/check-in", json={"code": code})
    assert entered.status_code == 200, entered.text
    assert entered.json()["visit_state"] == "on_site"
    assert entered.json()["minutes_remaining"] == 60

    # One badge, one entry: the same rule the desk enforces, from the same code.
    assert (await public.post("/public/visit/check-in", json={"code": code})).status_code == 409

    left = await public.post("/public/visit/check-out", json={"code": code})
    assert left.json()["visit_state"] == "checked_out"
    assert (await public.post("/public/visit/check-out", json={"code": code})).status_code == 409

    # The record says the visitor did this, not somebody on the desk.
    stamped = await FormSubmission.get(body["id"])
    assert stamped.checked_in_by_email == "ada@example.com"
    assert stamped.checked_out_by_email == "ada@example.com"
    entry = await AuditLog.find_one({"action": "visit_checked_in", "entity_id": body["id"]})
    assert entry.meta["self_service"] is True


async def test_a_visitor_can_pull_their_own_badge_once_it_is_approved(public, hr, seeded, depts):
    """The status check on the portal: pending means no badge, approved means the PNG."""
    body = await _request_from_visitor(public, seeded, depts, visit_date=_today_local())
    code = body["reference"]

    pending = await public.post("/public/visit", json={"code": code})
    assert pending.json()["badge_ready"] is False
    assert (await public.post("/public/visit/badge", json={"code": code})).status_code == 404

    await hr.post(f"/submissions/{body['id']}/approve", json={})
    assert (await public.post("/public/visit", json={"code": code})).json()["badge_ready"] is True

    badge_response = await public.post("/public/visit/badge", json={"code": code})
    assert badge_response.status_code == 200, badge_response.text
    assert badge_response.headers["content-type"] == "image/png"
    assert badge_response.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert code in badge_response.headers["content-disposition"]

    # Somebody else's code is a 404 here for the same reason it is everywhere else.
    assert (await public.post("/public/visit/badge", json={"code": "ZZZZZZZZ"})).status_code == 404


async def test_a_code_reads_on_any_date_but_only_stamps_today(public, hr, seeded, depts):
    """The read is open on any date, the writes are still today's only.

    Watching `pending` become `approved` is the whole reason the lookup stopped being
    scoped to today -- that happens days before the visitor arrives. Checking in early is
    a different thing, and still refused: it would put somebody on the on-site register
    for a visit nobody is expecting, and leave the overdue sweep chasing them.
    """
    other_day = await _request_from_visitor(public, seeded, depts, visit_date="2026-12-24")
    code = other_day["reference"]

    waiting = await public.post("/public/visit", json={"code": code})
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()["status"] == "pending"
    assert waiting.json()["visit_state"] == "not_approved"
    assert waiting.json()["badge_ready"] is False

    await hr.post(f"/submissions/{other_day['id']}/approve", json={})
    approved = await public.post("/public/visit", json={"code": code})
    assert approved.json()["status"] == "approved"
    assert approved.json()["visit_state"] == "not_checked_in"

    # Approved, readable, and still not a way through the door before the day itself.
    # The refusal names the date, in the visitor's own calendar rather than in UTC.
    early = await public.post("/public/visit/check-in", json={"code": code})
    assert early.status_code == 409, early.text
    assert "2026-12-24" in early.json()["detail"]
    out = await public.post("/public/visit/check-out", json={"code": code})
    assert out.status_code == 409, out.text

    # A code nobody was issued is a 404 whatever the date -- the HMAC is what carries
    # this now that the day no longer narrows the search.
    assert (await public.post("/public/visit", json={"code": "ZZZZZZZZ"})).status_code == 404


async def test_a_code_issued_before_the_reference_was_stored_still_resolves(
    public, seeded, depts
):
    """The start-up backfill.

    Codes are printed on badges and sitting in inboxes, and rows written before
    `reference` became a stored field hold null. Without the sweep those codes stop
    resolving, which looks exactly like the bug this change fixed.
    """
    body = await _request_from_visitor(public, seeded, depts, visit_date=_today_local())
    code = body["reference"]
    collection = FormSubmission.get_pymongo_collection()

    # Put the row back the way a deployment that predates the field left it.
    await collection.update_one(
        {"_id": (await FormSubmission.get(body["id"])).id}, {"$unset": {"reference": ""}}
    )
    assert (await public.post("/public/visit", json={"code": code})).status_code == 404

    assert await visits.backfill_references() == 1
    resolved = await public.post("/public/visit", json={"code": code})
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["reference"] == code

    # Idempotent: every boot after the first has nothing to do.
    assert await visits.backfill_references() == 0


async def test_the_desk_and_the_portal_show_the_same_day(public, hr, isms, desk, seeded, depts):
    """Scoped like the overdue alert: the desk staffs one door and sees the building,
    a department admin sees only their own."""
    hr_request = await _request_from_visitor(public, seeded, depts, visit_date=_today_local())
    isms_request = await _request_from_visitor(
        public, seeded, depts, department="isms", approver_name="Iqbal Sen",
        visit_date=_today_local(),
    )

    assert {v["id"] for v in (await desk.get("/submissions/today")).json()} == {
        hr_request["id"],
        isms_request["id"],
    }
    assert [v["id"] for v in (await hr.get("/submissions/today")).json()] == [hr_request["id"]]
    assert [v["id"] for v in (await isms.get("/submissions/today")).json()] == [isms_request["id"]]

    # The visitor's own board covers the whole day too, by reference rather than id.
    board = {r["reference"] for r in (await public.get("/public/today")).json()}
    assert board == {hr_request["reference"], isms_request["reference"]}


async def test_the_desk_can_still_check_in_a_self_service_visitor(public, hr, desk, seeded, depts):
    """Both paths write the same fields, so whoever gets there first wins and the
    other is told why -- rather than the two disagreeing about the visit's state."""
    body = await _request_from_visitor(public, seeded, depts, visit_date=_today_local())
    await hr.post(f"/submissions/{body['id']}/approve", json={})
    await public.post("/public/visit/check-in", json={"code": body["reference"]})

    refused = await desk.post(f"/submissions/{body['id']}/check-in")
    assert refused.status_code == 409
    assert "already checked in" in refused.json()["detail"]

    # The desk can still see them and close the visit out.
    listed = (await desk.get("/submissions/today")).json()
    assert [v["visit_state"] for v in listed] == ["on_site"]
    assert (await desk.post(f"/submissions/{body['id']}/check-out")).status_code == 200


async def test_the_seed_migrates_an_old_template_once(db):
    """The upgrade path for a platform already running the Phase 2 form: the free-text
    Host goes, the one Electronic Items group becomes the current Gadgets/Storage
    questions, and running it again changes nothing."""
    old = await FormTemplate(
        name="Visitor Registration",
        slug="legacy-visitor-form",
        status="published",
        # The copy written for the two-dropdown version of the portal. A visitor no
        # longer chooses a department, so leaving it would tell them to do something
        # the form does not ask.
        description=_ROUTED_BY_DEPARTMENT_DESCRIPTION,
        fields=[
            FieldDef(key="visitor_name", type="text", label="Visitor Name", order=1),
            FieldDef(key="host", type="text", label="Host", required=True, order=2),
            FieldDef(key="notes", type="textarea", label="Notes", order=3),
            FieldDef(key="has_electronics", type="boolean", label="Any electronics?", order=4),
            FieldDef(
                key="electronic_items", type="group", label="Electronic Items", order=5,
                show_if=ShowIf(field="has_electronics", equals=True),
                fields=[FieldDef(key="brand", type="text", label="Brand", order=1)],
            ),
        ],
    ).insert()

    changes = _migrate_public_form(old)
    assert any("Host removed" in c for c in changes), changes
    assert any("electronics split" in c for c in changes), changes
    assert any("multiple-entry" in c for c in changes), changes
    assert old.description == PUBLIC_FORM_DESCRIPTION
    keys = [f.key for f in sorted(old.fields, key=lambda f: f.order)]
    assert "host" not in keys
    assert "electronic_items" not in keys
    # An admin's own field keeps its place; the new sections land after it, in order.
    # multiple_entry comes last on a migrated template -- the electronics questions
    # inherit the old group's low order numbers, so it sorts behind them. The built-in
    # form has it up beside Purpose; an admin can drag it there in the builder.
    assert keys == [
        "visitor_name",
        "notes",
        *[k for pair in ELECTRONICS_PAIRS for k in pair],
        "multiple_entry",
    ]
    assert all(f.show_if is None for f in old.fields if f.type == "boolean")

    assert _migrate_public_form(old) == []


async def test_the_seed_migrates_the_current_production_shape(db):
    """The upgrade path from the shape this platform is actually running today: four
    device gates, the old four-field Storage details, the old Purpose dropdown with
    no follow-up, and the original multiple-entry wording. All four migrations fire
    exactly once and land on the current shape; running it again changes nothing."""
    old = await FormTemplate(
        name="Visitor Registration",
        slug="prod-shape-visitor-form",
        status="published",
        is_public=True,
        description=PUBLIC_FORM_DESCRIPTION,
        fields=[
            FieldDef(key="visitor_name", type="text", label="Visitor Name", order=1),
            FieldDef(key="email", type="email", label="Email", order=2),
            FieldDef(key="purpose", type="dropdown", label="Purpose of Visit", order=5,
                     options=["Meeting", "Other"]),
            FieldDef(key="multiple_entry", type="boolean",
                     label="Will you need to come and go during the day?", order=6),
            FieldDef(key="has_laptop", type="boolean", label="Do you have a laptop?", order=11),
            FieldDef(
                key="laptops", type="group", label="Laptop details", order=12,
                show_if=ShowIf(field="has_laptop", equals=True),
                fields=[FieldDef(key="brand", type="text", label="Brand", order=1)],
            ),
            FieldDef(key="has_tablet", type="boolean", label="Do you have a tablet?", order=13),
            FieldDef(
                key="tablets", type="group", label="Tablet details", order=14,
                show_if=ShowIf(field="has_tablet", equals=True),
                fields=[FieldDef(key="brand", type="text", label="Brand", order=1)],
            ),
            FieldDef(key="has_storage_device", type="boolean",
                     label="Do you have any storage device?", order=15),
            FieldDef(
                key="storage_devices", type="group", label="Storage device details", order=16,
                show_if=ShowIf(field="has_storage_device", equals=True),
                fields=[
                    FieldDef(key="device_type", type="dropdown", label="Type", order=1,
                             options=["USB stick", "Pen drive"]),
                    FieldDef(key="capacity", type="text", label="Capacity", order=2),
                    FieldDef(key="serial_number", type="text", label="Serial Number", order=3),
                    FieldDef(key="quantity", type="number", label="Quantity", order=90),
                ],
            ),
            FieldDef(key="has_other_electronics", type="boolean",
                     label="Any other electronics?", order=17),
            FieldDef(
                key="other_electronics", type="group", label="Other electronics", order=18,
                show_if=ShowIf(field="has_other_electronics", equals=True),
                fields=[FieldDef(key="item", type="text", label="What is it?", order=1)],
            ),
        ],
    ).insert()

    changes = _migrate_public_form(old)
    assert any("multiple-entry question reworded" in c for c in changes), changes
    assert any("purpose-other follow-up added" in c for c in changes), changes
    assert any("folded into one Gadgets question" in c for c in changes), changes
    assert any("cut down to two fields" in c for c in changes), changes

    by_key = {f.key: f for f in old.fields}
    assert "has_laptop" not in by_key and "laptops" not in by_key
    assert "has_tablet" not in by_key and "tablets" not in by_key
    assert "has_other_electronics" not in by_key and "other_electronics" not in by_key

    gadgets = by_key["gadgets"]
    assert {c.key for c in gadgets.fields} == {"gadget_type", "model_name", "serial_number"}

    storage = by_key["storage_devices"]
    assert {c.key for c in storage.fields} == {"type_capacity", "serial_number"}

    assert by_key["multiple_entry"].label == "Do you need multiple entries today?"

    purpose_other = by_key["purpose_other"]
    assert purpose_other.order == by_key["purpose"].order + 1
    assert purpose_other.show_if == ShowIf(field="purpose", equals="Other")

    # Idempotent: a second run has nothing left to do.
    assert _migrate_public_form(old) == []


async def test_the_seed_migrates_the_merged_gadgets_shape(db):
    """The upgrade path from the shape this platform was running yesterday: gadgets
    already folded into one question, but as a single "Brand & Model" box, plus the
    free-text Description field that predates it. Both migrate in one pass; running
    it again changes nothing."""
    old = await FormTemplate(
        name="Visitor Registration",
        slug="merged-gadgets-visitor-form",
        status="published",
        is_public=True,
        description=PUBLIC_FORM_DESCRIPTION,
        fields=[
            FieldDef(key="visitor_name", type="text", label="Visitor Name", order=1),
            FieldDef(key="description", type="textarea", label="Description", order=2),
            FieldDef(key="has_gadgets", type="boolean", label="Do you carry any gadgets?", order=3),
            FieldDef(
                key="gadgets", type="group", label="Gadgets", order=4,
                show_if=ShowIf(field="has_gadgets", equals=True),
                fields=[
                    FieldDef(key="brand_model", type="text", label="Brand & Model", order=1),
                    FieldDef(key="serial_number", type="text", label="Serial Number", order=2),
                ],
            ),
        ],
    ).insert()

    changes = _migrate_public_form(old)
    assert any("Gadget Type and Model Name" in c for c in changes), changes
    assert any("Description/notes field removed" in c for c in changes), changes

    by_key = {f.key: f for f in old.fields}
    assert "description" not in by_key

    gadgets = by_key["gadgets"]
    assert {c.key for c in gadgets.fields} == {"gadget_type", "model_name", "serial_number"}

    assert _migrate_public_form(old) == []


async def test_the_seed_drops_the_plus_91_from_the_phone_placeholder(db):
    """The Phone field now renders +91 as a fixed prefix beside the box, so a
    placeholder that still spells it out doubles it up on screen -- see
    PhoneControl in frontend/components/field-registry.tsx."""
    old = await FormTemplate(
        name="Visitor Registration",
        slug="pre-fixed-prefix-visitor-form",
        status="published",
        is_public=True,
        description=PUBLIC_FORM_DESCRIPTION,
        fields=[
            FieldDef(key="visitor_name", type="text", label="Visitor Name", order=1),
            FieldDef(key="phone", type="phone", label="Phone", placeholder="+91 98765 43210", order=2),
        ],
    ).insert()

    changes = _migrate_public_form(old)
    assert any("phone placeholder" in c for c in changes), changes
    phone = next(f for f in old.fields if f.key == "phone")
    assert phone.placeholder == "98765 43210"

    assert _migrate_public_form(old) == []


async def test_only_one_form_can_be_the_public_one(admin, public, seeded):
    second = await admin.post(
        "/forms",
        json={
            "name": "Contractor Entry",
            "slug": "contractor-entry",
            # A required email field, because the form that takes its place has to be one
            # the portal can actually run: the badge is emailed, and every per-address
            # abuse limit is keyed on that answer. See forms._check_public_email.
            "fields": [
                {"key": "name", "type": "text", "label": "Name", "order": 1},
                {"key": "email", "type": "email", "label": "Email", "required": True, "order": 2},
            ],
        },
    )
    second_id = second.json()["id"]
    await admin.post(f"/forms/{second_id}/publish")
    assert (
        await admin.patch(f"/forms/{second_id}", json={"is_public": True})
    ).status_code == 200

    # The portal follows the flag, and the old form quietly loses it -- two public
    # forms would make "the visitor form" ambiguous.
    assert (await public.get("/public/form")).json()["id"] == second_id
    assert (await admin.get(f"/forms/{seeded.id}")).json()["is_public"] is False


# --- the mail flow: acknowledgement, approver alert, badge, and the toggles ---
#
# Every test here captures email.send rather than pointing at a mailbox. The
# argument list is the contract: (to, subject, html, text, attachments, visitor, cc).


# The `mailbox` fixture moved to conftest.py when a second file needed it -- an
# approval now happens from a Teams card as well as from this API, and both send the
# visitor the same mail.


async def test_the_acknowledgement_carries_the_reference_and_the_status(
    public, seeded, depts, mailbox
):
    """A thank-you with no reference in it leaves the visitor nothing to hold: the
    code is what the portal's status check and the self check-in both ask for."""
    body = await _request_from_visitor(public, seeded, depts)

    to_visitor = [m for m in mailbox if m["to"] == "ada@example.com"]
    assert len(to_visitor) == 1, "the visitor should get exactly one acknowledgement"
    ack = to_visitor[0]
    assert "Request Received" in ack["subject"]
    assert body["reference"] in ack["html"]
    assert "Thank you" in ack["html"]
    assert "Status: pending approval" in ack["html"]


async def test_a_new_request_emails_the_department_that_has_to_approve_it(
    public, seeded, depts, mailbox
):
    """Routed, not broadcast: HR's request goes to HR's admins. ISMS hears nothing,
    and the super admin is off by default because the dashboard already shows them
    every request in the building."""
    await _request_from_visitor(public, seeded, depts)

    alerted = {m["to"] for m in mailbox if "requested your approval" in m["subject"]}
    assert alerted == {"hr@example.com", "hr2@example.com"}
    assert "isms@example.com" not in alerted
    assert "admin@example.com" not in alerted

    alert = next(m for m in mailbox if m["to"] == "hr@example.com")
    assert "Ada Lovelace" in alert["html"]
    assert "HR" in alert["html"]
    # A nudge to go and look, not a copy of the record: no contact details in a
    # staff inbox.
    assert "ada@example.com" not in alert["html"]


async def test_the_notification_toggles_decide_who_gets_mail(
    public, admin, seeded, depts, mailbox
):
    off = await admin.patch(
        "/notifications/settings",
        json={"notify_department_admins": False, "notify_super_admins": True},
    )
    assert off.status_code == 200, off.text
    assert off.json()["notify_department_admins"] is False
    assert off.json()["updated_by_email"] == "admin@example.com"

    await _request_from_visitor(public, seeded, depts)
    alerted = {m["to"] for m in mailbox if "requested your approval" in m["subject"]}
    assert alerted == {"admin@example.com"}, "the toggles were not honoured"

    # And the visitor's own mail is switchable too.
    mailbox.clear()
    await admin.patch("/notifications/settings", json={"notify_visitor_on_request": False})
    await _request_from_visitor(public, seeded, depts)
    assert "ada@example.com" not in {m["to"] for m in mailbox}


async def test_office_admin_and_domain_list_are_editable_by_a_super_admin(admin):
    saved = await admin.patch(
        "/notifications/settings",
        json={
            "office_admin_user_id": "000000000000000000000000",
            "allowed_host_email_domains": ["thinkbridge.in"],
            "notify_host_email_on_request": False,
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["office_admin_user_id"] == "000000000000000000000000"
    assert body["allowed_host_email_domains"] == ["thinkbridge.in"]
    assert body["notify_host_email_on_request"] is False

    read_back = await admin.get("/notifications/settings")
    assert read_back.json()["office_admin_user_id"] == "000000000000000000000000"


async def test_the_office_admin_can_be_cleared_again(admin):
    """Setting one turns the unlisted-host option on for every visitor, so a super admin
    has to be able to turn it back off. The Settings dropdown offers "Not set" and sends
    null -- and a PATCH that drops nulls answered 200 while changing nothing, which is
    the one failure shape worse than an error: the screen says saved, the feature stays
    on, and it only shows up on a reload."""
    await admin.patch(
        "/notifications/settings", json={"office_admin_user_id": "000000000000000000000000"}
    )
    assert (await admin.get("/notifications/settings")).json()["office_admin_user_id"]

    cleared = await admin.patch("/notifications/settings", json={"office_admin_user_id": None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["office_admin_user_id"] is None

    read_back = await admin.get("/notifications/settings")
    assert read_back.json()["office_admin_user_id"] is None, "the clear did not persist"
    # And the portal stops offering the option, which is the point of clearing it.
    assert (await admin.get("/notifications/settings")).json()["notify_host_email_on_request"] is True


async def test_a_distribution_list_can_stand_in_for_the_office_admin(admin, public):
    """One inbox is one person's leave day away from an unlisted-host request going
    unread, and there is no department queue behind that request to catch it. Naming a
    list instead is the whole feature."""
    saved = await admin.patch(
        "/notifications/settings", json={"office_admin_email": "reception@thinkbridge.in"}
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["office_admin_email"] == "reception@thinkbridge.in"

    # And that alone is enough to offer a visitor the option -- the portal used to gate
    # it on the named user, so a site configured only with a list would have hidden it.
    assert (await public.get("/public/portal-options")).json()["unlisted_host_enabled"] is True

    cleared = await admin.patch("/notifications/settings", json={"office_admin_email": None})
    assert cleared.json()["office_admin_email"] is None
    assert (await public.get("/public/portal-options")).json()["unlisted_host_enabled"] is False


async def test_naming_one_office_admin_destination_clears_the_other(admin):
    """One destination, never two. Both set would leave "who is Cc'd" to a precedence
    rule -- and the screen showing a super admin selected while the mail went to a list
    is the failure that only surfaces when somebody asks why they never heard."""
    await admin.patch(
        "/notifications/settings", json={"office_admin_user_id": "000000000000000000000000"}
    )
    with_list = await admin.patch(
        "/notifications/settings", json={"office_admin_email": "reception@thinkbridge.in"}
    )
    assert with_list.json()["office_admin_user_id"] is None

    back_to_a_person = await admin.patch(
        "/notifications/settings", json={"office_admin_user_id": "000000000000000000000000"}
    )
    assert back_to_a_person.json()["office_admin_email"] is None


async def test_an_office_admin_address_must_look_like_one(admin):
    """It is the only recipient of a notice about a visitor nobody was expecting, so a
    typo here fails silently and forever."""
    rejected = await admin.patch("/notifications/settings", json={"office_admin_email": "not-mail"})
    assert rejected.status_code == 422, rejected.text


async def test_a_toggle_is_never_nulled_by_a_patch(admin):
    """The nullable office admin above is the exception, not the rule. A bool that
    arrives as null is a malformed body, and writing None into it would make
    `if prefs.notify_visitor_on_request` quietly false forever."""
    await admin.patch("/notifications/settings", json={"notify_visitor_on_request": None})
    assert (await admin.get("/notifications/settings")).json()["notify_visitor_on_request"] is True


async def test_teams_toggle_is_editable_and_reports_whether_a_webhook_is_configured(
    admin, monkeypatch
):
    monkeypatch.setattr(settings, "teams_webhook_url", "")
    unconfigured = await admin.get("/notifications/settings")
    assert unconfigured.json()["teams_configured"] is False
    assert unconfigured.json()["teams_enabled"] is False

    saved = await admin.patch("/notifications/settings", json={"teams_enabled": True})
    assert saved.status_code == 200, saved.text
    assert saved.json()["teams_enabled"] is True

    monkeypatch.setattr(settings, "teams_webhook_url", "https://example.com/webhook")
    configured = await admin.get("/notifications/settings")
    assert configured.json()["teams_configured"] is True


async def test_an_approval_sends_the_badge_as_a_pdf_with_the_approvers_note(
    public, hr, seeded, depts, mailbox
):
    body = await _request_from_visitor(public, seeded, depts)
    mailbox.clear()

    approved = await hr.post(
        f"/submissions/{body['id']}/approve",
        json={"allowed_minutes": 90, "note": "Come to the third floor reception."},
    )
    assert approved.status_code == 200, approved.text

    badge_mail = next(m for m in mailbox if m["to"] == "ada@example.com")
    assert "Request Approved" in badge_mail["subject"]
    # Who approved it, and what they said -- both belong in front of the visitor.
    assert "Hema Rao" in badge_mail["html"]
    assert "Come to the third floor reception." in badge_mail["html"]
    assert body["reference"] in badge_mail["html"]

    (filename, data, content_type), = badge_mail["attachments"]
    assert content_type == "application/pdf"
    assert filename.endswith(".pdf") and body["reference"] in filename
    assert data[:5] == b"%PDF-", "the attachment is not a PDF"


async def test_unlisted_host_gets_a_notice_cc_to_the_office_admin(
    public, admin, seeded, depts, mailbox
):
    users = (await admin.get("/users")).json()
    office_admin_id = next(u["id"] for u in users if u["email"] == "admin@example.com")
    await admin.patch("/notifications/settings", json={"office_admin_user_id": office_admin_id})

    from app.services import routing

    submission = await routing.create_submission(
        seeded,
        {**VALID_VISITOR},
        [],
        department=None,
        approver=None,
        submitted_by=None,
        submitted_by_email="ada@example.com",
        source="public",
        requested_host_email="grace.hopper@thinkbridge.in",
    )

    from app.services import notify

    sent_count = await notify.announce_unlisted_host(submission)
    assert sent_count == 1

    notice = next(m for m in mailbox if m["to"] == "grace.hopper@thinkbridge.in")
    assert "Ada Lovelace" in notice["html"]


async def test_unlisted_host_notice_is_cc_to_the_distribution_list_when_one_is_set(
    admin, seeded, mailbox
):
    """The point of the list: everyone on it can act, so the notice has to actually
    reach it -- and the host, who has no account here, is told to contact the list
    rather than a name they have no way to look up."""
    await admin.patch(
        "/notifications/settings", json={"office_admin_email": "reception@thinkbridge.in"}
    )

    from app.services import notify, routing

    submission = await routing.create_submission(
        seeded,
        {**VALID_VISITOR},
        [],
        department=None,
        approver=None,
        submitted_by=None,
        submitted_by_email="ada@example.com",
        source="public",
        requested_host_email="grace.hopper@thinkbridge.in",
    )
    assert await notify.announce_unlisted_host(submission) == 1

    notice = next(m for m in mailbox if m["to"] == "grace.hopper@thinkbridge.in")
    assert notice["cc"] == ["reception@thinkbridge.in"]
    assert "reception@thinkbridge.in" in notice["html"]


@pytest.fixture
def teams_capture(monkeypatch):
    """Captured Teams cards, in post order -- same idea as the `mailbox` fixture,
    for the other channel."""
    posted: list[dict] = []

    def capture(card):
        posted.append(card)

    from app.services import teams

    monkeypatch.setattr(teams, "_post", capture)
    return posted


async def _settle_teams():
    for _ in range(50):
        await asyncio.sleep(0.01)


async def test_new_request_posts_to_teams_when_enabled(
    public, admin, seeded, depts, teams_capture, monkeypatch
):
    monkeypatch.setattr(settings, "teams_webhook_url", "https://example.com/webhook")
    await admin.patch("/notifications/settings", json={"teams_enabled": True})

    await _request_from_visitor(public, seeded, depts)
    await _settle_teams()

    assert any("Ada Lovelace" in json.dumps(card) for card in teams_capture)


async def test_no_teams_post_when_disabled(public, seeded, depts, teams_capture, monkeypatch):
    monkeypatch.setattr(settings, "teams_webhook_url", "https://example.com/webhook")
    # teams_enabled defaults to False -- deliberately not toggled on here.

    await _request_from_visitor(public, seeded, depts)
    await _settle_teams()

    assert teams_capture == []


async def test_teams_is_its_own_channel_not_a_copy_of_the_email(
    public, admin, seeded, depts, mailbox, teams_capture, monkeypatch
):
    """A site that watches the Reception Desk chat and wants no staff mail at all is
    the whole reason this switch is separate from the five email ones. Reading the
    email toggles to decide whether a card posts would silently deny them that, and
    the Settings screen promises the opposite."""
    monkeypatch.setattr(settings, "teams_webhook_url", "https://example.com/webhook")
    off = await admin.patch(
        "/notifications/settings",
        json={
            "notify_department_admins": False,
            "notify_super_admins": False,
            "notify_host_on_checkin": False,
            "teams_enabled": True,
        },
    )
    assert off.status_code == 200, off.text
    mailbox.clear()

    body = await _request_from_visitor(
        public, seeded, depts, approver_name="Hema Rao", visit_date=_today_local()
    )
    await _settle_teams()
    assert any("Ada Lovelace" in json.dumps(card) for card in teams_capture), (
        "no request card posted with every staff email toggle off"
    )
    assert not [m for m in mailbox if "requested your approval" in m["subject"]]

    await admin.post(f"/submissions/{body['id']}/approve", json={"allowed_minutes": 90})
    teams_capture.clear()
    mailbox.clear()

    entered = await public.post("/public/visit/check-in", json={"code": body["reference"]})
    assert entered.status_code == 200, entered.text
    await _settle_teams()

    assert any("Ada Lovelace" in json.dumps(card) for card in teams_capture), (
        "no check-in card posted with notify_host_on_checkin off"
    )
    assert not [m for m in mailbox if "Visitor Checked In" in m["subject"]]


async def test_checkin_posts_to_teams_when_enabled(
    public, hr, admin, seeded, depts, teams_capture, monkeypatch
):
    monkeypatch.setattr(settings, "teams_webhook_url", "https://example.com/webhook")
    await admin.patch("/notifications/settings", json={"teams_enabled": True})

    body = await _request_from_visitor(
        public, seeded, depts, approver_name="Hema Rao", visit_date=_today_local()
    )
    await hr.post(f"/submissions/{body['id']}/approve", json={"allowed_minutes": 90})
    teams_capture.clear()

    await public.post("/public/visit/check-in", json={"code": body["reference"]})
    await _settle_teams()

    assert any("Ada Lovelace" in json.dumps(card) for card in teams_capture)


async def test_unlisted_host_posts_to_teams_when_enabled(
    public, admin, seeded, depts, teams_capture, monkeypatch
):
    monkeypatch.setattr(settings, "teams_webhook_url", "https://example.com/webhook")
    users = (await admin.get("/users")).json()
    office_admin_id = next(u["id"] for u in users if u["email"] == "admin@example.com")
    await admin.patch(
        "/notifications/settings",
        json={"office_admin_user_id": office_admin_id, "teams_enabled": True},
    )

    await public.post(
        "/public/submissions",
        json={
            "template_id": str(seeded.id),
            "requested_host_email": "grace.hopper@thinkbridge.in",
            "data": VALID_VISITOR,
        },
    )
    await _settle_teams()

    assert any("grace.hopper@thinkbridge.in" in json.dumps(card) for card in teams_capture)
    # One card, not two. Both create routes call announce_new_request *and*
    # announce_unlisted_host, and the unlisted-host card carries strictly more than the
    # generic one -- the address that was named, on top of everything the other has. Two
    # cards for one arrival is the chat telling the desk the same thing twice, the first
    # time less usefully.
    assert len(teams_capture) == 1, [c["body"][0]["text"] for c in teams_capture]


async def test_unlisted_host_notice_is_a_noop_with_no_office_admin_configured(
    seeded, mailbox
):
    from app.services import notify, routing

    submission = await routing.create_submission(
        seeded,
        {**VALID_VISITOR},
        [],
        department=None,
        approver=None,
        submitted_by=None,
        submitted_by_email="ada@example.com",
        source="public",
        requested_host_email="grace.hopper@thinkbridge.in",
    )
    assert await notify.announce_unlisted_host(submission) == 0
    assert not mailbox


async def test_checkin_also_emails_an_ad_hoc_host(seeded, mailbox):
    """Check-in parity for the unlisted-host path: the same "your visitor has arrived"
    email an approver gets today, extended to an ad-hoc host email. Built and checked
    in directly through the service layer (as the other two tests in this task do),
    not through the public HTTP routes -- those are wired up in Task 6, and this test
    covers services/notify.py's own contract independently of that."""
    from app.services import notify, routing

    submission = await routing.create_submission(
        seeded,
        {**VALID_VISITOR},
        [],
        department=None,
        approver=None,
        submitted_by=None,
        submitted_by_email="ada@example.com",
        source="public",
        requested_host_email="grace.hopper@thinkbridge.in",
    )
    submission.status = "approved"
    submission.allowed_minutes = 90
    await submission.save()

    sent = await notify.announce_checkin(submission)
    assert sent == 1

    arrival = next(m for m in mailbox if m["to"] == "grace.hopper@thinkbridge.in")
    assert "Ada Lovelace" in arrival["html"]


async def test_portal_options_reflects_whether_an_office_admin_is_set(public, admin):
    off = await public.get("/public/portal-options")
    assert off.status_code == 200
    assert off.json()["unlisted_host_enabled"] is False

    users = (await admin.get("/users")).json()
    office_admin_id = next(u["id"] for u in users if u["email"] == "admin@example.com")
    await admin.patch("/notifications/settings", json={"office_admin_user_id": office_admin_id})

    on = await public.get("/public/portal-options")
    assert on.json()["unlisted_host_enabled"] is True


async def test_public_submit_with_an_unlisted_host_email(public, admin, seeded, depts, mailbox):
    users = (await admin.get("/users")).json()
    office_admin_id = next(u["id"] for u in users if u["email"] == "admin@example.com")
    await admin.patch("/notifications/settings", json={"office_admin_user_id": office_admin_id})

    response = await public.post(
        "/public/submissions",
        json={
            "template_id": str(seeded.id),
            "requested_host_email": "grace.hopper@thinkbridge.in",
            "data": VALID_VISITOR,
        },
    )
    assert response.status_code == 201, response.text

    notice = next(m for m in mailbox if m["to"] == "grace.hopper@thinkbridge.in")
    assert "Ada Lovelace" in notice["html"]


async def test_staff_walkin_accepts_an_unlisted_host_email(desk, admin, seeded, depts, mailbox):
    """Parity with the public portal: reception can register a walk-in for someone
    not on the department list by typing their email, same rule, same notice."""
    users = (await admin.get("/users")).json()
    office_admin_id = next(u["id"] for u in users if u["email"] == "admin@example.com")
    await admin.patch("/notifications/settings", json={"office_admin_user_id": office_admin_id})

    response = await desk.post(
        "/submissions",
        json={
            "template_id": str(seeded.id),
            "requested_host_email": "grace.hopper@thinkbridge.in",
            "data": VALID_VISITOR,
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["department_name"] is None

    notice = next(m for m in mailbox if m["to"] == "grace.hopper@thinkbridge.in")
    assert "Ada Lovelace" in notice["html"]


async def test_staff_walkin_rejects_a_listed_host_and_an_email_together(desk, admin, public, seeded, depts):
    users = (await admin.get("/users")).json()
    office_admin_id = next(u["id"] for u in users if u["email"] == "admin@example.com")
    await admin.patch("/notifications/settings", json={"office_admin_user_id": office_admin_id})
    # No staff-side approvers-by-department route exists -- the walk-in form calls
    # the public one from a signed-in screen, same as the frontend does.
    approvers = (await public.get(f"/public/departments/{depts['hr'].id}/approvers")).json()

    response = await desk.post(
        "/submissions",
        json={
            "template_id": str(seeded.id),
            "department_id": str(depts["hr"].id),
            "requested_approver_id": approvers[0]["id"],
            "requested_host_email": "grace.hopper@thinkbridge.in",
            "data": VALID_VISITOR,
        },
    )
    assert response.status_code == 422
    assert "requested_host_email" in response.json()["errors"]


async def test_staff_walkin_can_still_leave_the_host_unrouted(desk, seeded, depts):
    """Unlike the public portal, a receptionist may name no host at all -- the
    walk-in stays unrouted rather than being refused."""
    response = await desk.post(
        "/submissions",
        json={"template_id": str(seeded.id), "data": VALID_VISITOR},
    )
    assert response.status_code == 201, response.text
    assert response.json()["department_name"] is None


async def test_public_submit_rejects_a_non_thinkbridge_host_email(public, admin, seeded, depts):
    users = (await admin.get("/users")).json()
    office_admin_id = next(u["id"] for u in users if u["email"] == "admin@example.com")
    await admin.patch("/notifications/settings", json={"office_admin_user_id": office_admin_id})

    response = await public.post(
        "/public/submissions",
        json={
            "template_id": str(seeded.id),
            "requested_host_email": "grace.hopper@gmail.com",
            "data": VALID_VISITOR,
        },
    )
    assert response.status_code == 422
    assert "requested_host_email" in response.json()["errors"]


async def test_public_submit_refuses_an_unlisted_host_when_none_is_configured(
    public, seeded, depts
):
    response = await public.post(
        "/public/submissions",
        json={
            "template_id": str(seeded.id),
            "requested_host_email": "grace.hopper@thinkbridge.in",
            "data": VALID_VISITOR,
        },
    )
    assert response.status_code == 422
    assert "requested_host_email" in response.json()["errors"]


async def test_a_department_admin_can_see_but_not_approve_an_unlisted_host_submission(
    public, admin, hr, seeded, depts
):
    """An unlisted-host request is unrouted (no department_id). Visibility is
    uniform -- an `admin`-role user sees it same as anyone -- but `department_id`
    being `None` is never in anyone's `departments`, so `_authorize_decision` still
    blocks a department admin from approving it."""
    users = (await admin.get("/users")).json()
    office_admin_id = next(u["id"] for u in users if u["email"] == "admin@example.com")
    await admin.patch("/notifications/settings", json={"office_admin_user_id": office_admin_id})

    created = await public.post(
        "/public/submissions",
        json={
            "template_id": str(seeded.id),
            "requested_host_email": "grace.hopper@thinkbridge.in",
            "data": VALID_VISITOR,
        },
    )
    assert created.status_code == 201, created.text
    submission_id = created.json()["id"]

    visible = await hr.get(f"/submissions/{submission_id}")
    assert visible.status_code == 200

    denied = await hr.post(f"/submissions/{submission_id}/approve", json={})
    assert denied.status_code == 404

    allowed = await admin.get(f"/submissions/{submission_id}")
    assert allowed.status_code == 200


async def test_checking_in_emails_the_host_who_was_named(public, hr2, seeded, depts, mailbox):
    """The visitor asked for Hema Rao. Hari Rai -- same department -- approves it,
    same as test_any_admin_of_the_department_can_approve -- and the arrival mail still
    goes to the one who was actually asked for, not whoever happened to approve."""
    body = await _request_from_visitor(
        public, seeded, depts, approver_name="Hema Rao", visit_date=_today_local()
    )
    await hr2.post(f"/submissions/{body['id']}/approve", json={"allowed_minutes": 90})
    mailbox.clear()

    entered = await public.post("/public/visit/check-in", json={"code": body["reference"]})
    assert entered.status_code == 200, entered.text

    arrival = next(m for m in mailbox if m["to"] == "hr@example.com")
    assert "Visitor Checked In" in arrival["subject"]
    assert "Ada Lovelace" in arrival["html"]
    assert "hr2@example.com" not in {m["to"] for m in mailbox}


async def test_the_host_checkin_toggle_turns_the_arrival_mail_off(
    public, hr, admin, seeded, depts, mailbox
):
    off = await admin.patch("/notifications/settings", json={"notify_host_on_checkin": False})
    assert off.status_code == 200, off.text

    body = await _request_from_visitor(
        public, seeded, depts, approver_name="Hema Rao", visit_date=_today_local()
    )
    await hr.post(f"/submissions/{body['id']}/approve", json={"allowed_minutes": 90})
    mailbox.clear()

    await public.post("/public/visit/check-in", json={"code": body["reference"]})
    assert "Visitor Checked In" not in " ".join(m["subject"] for m in mailbox)


async def test_only_a_super_admin_can_change_the_notification_settings(hr, admin, seeded):
    """Readable by anyone signed in -- a department admin should be able to see why
    they are not getting alerts -- and writable by the platform owner alone."""
    assert (await hr.get("/notifications/settings")).status_code == 200
    assert (
        await hr.patch("/notifications/settings", json={"notify_super_admins": True})
    ).status_code == 403

    # Defaults are the flow as designed, so an untouched deployment behaves as before.
    defaults = (await admin.get("/notifications/settings")).json()
    assert defaults["notify_visitor_on_request"] is True
    assert defaults["notify_visitor_on_decision"] is True
    assert defaults["notify_department_admins"] is True
    assert defaults["notify_super_admins"] is False
    assert defaults["notify_host_on_checkin"] is True
    # No API key in the test settings, so the screen can warn that nothing will send.
    assert defaults["email_configured"] is False


# --- site settings: the values that used to need a redeploy ---


async def test_the_site_settings_read_for_everyone_and_write_for_the_owner(hr, admin, seeded):
    """Same split as the other two policy screens. A receptionist wondering when the
    site closes should not have to ask the platform owner to read it out."""
    assert (await hr.get("/site-settings")).status_code == 200
    assert (await hr.patch("/site-settings", json={"site_close_time": "18:00"})).status_code == 403

    # Until somebody saves, the row is the .env values -- an existing deployment keeps
    # behaving exactly as its environment describes.
    defaults = (await admin.get("/site-settings")).json()
    assert defaults["site_close_time"] == settings.site_close_time
    assert defaults["site_timezone"] == settings.site_timezone
    assert defaults["default_visit_minutes"] == settings.default_visit_minutes
    assert defaults["org_name"] == settings.org_name

    saved = await admin.patch("/site-settings", json={"site_close_time": "18:15"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["site_close_time"] == "18:15"
    assert saved.json()["updated_by_email"] == "admin@example.com"
    # Audited with the value: "who moved closing time" is asked after somebody was
    # stamped out earlier than expected.
    entry = await AuditLog.find_one({"action": "site_settings_updated"})
    assert entry and entry.meta["site_close_time"] == "18:15"


async def test_a_timezone_the_server_cannot_resolve_is_refused_at_the_write(admin, seeded):
    """The one value on the screen that can take the whole platform down: an
    unresolvable zone turns every submission and the public board into a 500. Refused
    here, because fixing a stored one would need the redeploy this screen exists to
    avoid."""
    bad = await admin.patch("/site-settings", json={"site_timezone": "Not/AZone"})
    assert bad.status_code == 422, bad.text
    assert "Not/AZone" in bad.text

    # Whitespace is the mistake people actually make, pasting from a list.
    trimmed = await admin.patch("/site-settings", json={"site_timezone": "  Europe/London  "})
    assert trimmed.status_code == 200, trimmed.text
    assert trimmed.json()["site_timezone"] == "Europe/London"

    for value in ("7pm", "25:00", ""):
        assert (
            await admin.patch("/site-settings", json={"site_close_time": value})
        ).status_code == 422, f"{value!r} was accepted as a closing time"


async def test_the_default_visit_length_cannot_pass_the_maximum(admin, seeded):
    """The screen saves one card at a time, so this arrives as a PATCH that looks fine
    on its own."""
    lowered = await admin.patch(
        "/site-settings", json={"max_visit_minutes": 60, "default_visit_minutes": 60}
    )
    assert lowered.status_code == 200, lowered.text

    refused = await admin.patch("/site-settings", json={"default_visit_minutes": 120})
    assert refused.status_code == 400, refused.text
    assert "Raise the maximum first" in refused.text
    # And nothing was written, in the database or in the process. The second half is the
    # one that bites: the refused value sat on the cached row the whole app reads from,
    # so every approval until the next read granted the length that was just rejected.
    from app.models import site as live_site

    assert (await admin.get("/site-settings")).json()["default_visit_minutes"] == 60
    assert live_site().default_visit_minutes == 60

    # In the right order it goes through.
    assert (await admin.patch("/site-settings", json={"max_visit_minutes": 120})).status_code == 200
    ok = await admin.patch("/site-settings", json={"default_visit_minutes": 120})
    assert ok.status_code == 200, ok.text


async def test_the_visit_ceiling_bounds_both_an_approval_and_an_extension(
    public, hr, admin, seeded, depts
):
    """MAX_VISIT_MINUTES was configured and never read, so any approver could grant a
    visitor 24 hours. Both paths are bounded now -- an extension too, because "one
    extension at a time, forever" is the same hole with more steps."""
    # Both in one PATCH: the default cannot be left above the ceiling it is being
    # bounded by, which the guard in the route refuses.
    assert (
        await admin.patch(
            "/site-settings", json={"max_visit_minutes": 30, "default_visit_minutes": 30}
        )
    ).status_code == 200

    body = await _request_from_visitor(public, seeded, depts, visit_date=_today_local())
    approved = await hr.post(f"/submissions/{body['id']}/approve", json={"allowed_minutes": 600})
    assert approved.status_code == 200, approved.text
    assert approved.json()["allowed_minutes"] == 30

    checked_in = await hr.post(f"/submissions/{body['id']}/check-in")
    assert checked_in.status_code == 200, checked_in.text
    extended = await hr.post(f"/submissions/{body['id']}/extend", json={"minutes": 600})
    assert extended.status_code == 200, extended.text
    assert extended.json()["minutes_remaining"] <= 30


async def test_a_saved_closing_time_reaches_the_running_app(public, hr, admin, seeded, depts):
    """The point of the whole screen. The settings are cached in-process for the sync
    call sites, so a value that saves but does not take effect until the next restart
    would look identical to one that works."""
    assert (await admin.patch("/site-settings", json={"site_close_time": "23:58"})).status_code == 200

    multi = await _approved_visit(public, hr, seeded, depts, multiple_entry=True)
    label = badge_service._duration_label(await FormSubmission.get(multi["id"]))
    assert "23:58" in label, "the badge is still printing the environment's closing time"


# --- spam & abuse protection: the controls a super admin can now see and edit -----


async def test_only_a_super_admin_can_change_the_abuse_policy(hr, admin, seeded):
    """Same split as every other policy screen: readable by anyone signed in, writable
    by the platform owner alone."""
    assert (await hr.get("/abuse-policy")).status_code == 200
    assert (await hr.patch("/abuse-policy", json={"public_email_quota": 1})).status_code == 403

    defaults = (await admin.get("/abuse-policy")).json()
    assert defaults["public_email_quota"] == settings.public_email_quota
    assert defaults["public_hourly_ceiling"] == settings.public_hourly_ceiling
    assert defaults["block_disposable_email"] == settings.block_disposable_email
    assert defaults["visitor_email_hourly_cap"] > 0


async def test_a_saved_abuse_policy_reaches_the_running_app(public, seeded, depts, admin):
    """Same point as the site-settings equivalent: a value that saves but only takes
    effect on the next restart looks identical, from here, to one that never worked."""
    saved = await admin.patch("/abuse-policy", json={"public_email_quota": 1})
    assert saved.status_code == 200, saved.text
    assert saved.json()["public_email_quota"] == 1
    assert saved.json()["updated_by_email"] == "admin@example.com"

    await _request_from_visitor(public, seeded, depts, email="ada@example.com")
    await _request_from_visitor(
        public, seeded, depts, email="ada@example.com", company="Second", expect=429
    )

    entry = await AuditLog.find_one({"action": "abuse_policy_updated"})
    assert entry and entry.meta["public_email_quota"] == 1


async def test_a_newly_blocked_domain_takes_effect_immediately(public, seeded, depts, admin):
    """The disposable-domain set is cached, not read fresh per request (see
    reputation.DOMAINS) -- a save here has to republish it, not just the database row."""
    body = await _request_from_visitor(public, seeded, depts, email="ada@justaddedtoday.example")
    assert body["reference"]

    saved = await admin.patch(
        "/abuse-policy", json={"blocked_email_domains_extra": ["justaddedtoday.example"]}
    )
    assert saved.status_code == 200, saved.text

    refused = await _request_from_visitor(
        public, seeded, depts, email="bob@justaddedtoday.example", expect=422
    )
    assert "email" in refused["errors"]


async def test_an_abuse_policy_change_notifies_every_other_super_admin(admin, seeded, mailbox):
    """The concession that makes this screen safe: a change made from a compromised
    session is loud, not silent. The actor is not told about their own change."""
    other_owner = await User(
        email="owner2@example.com",
        password_hash=await hash_password("Owner2Pass123!"),
        full_name="Second Owner",
        role="super_admin",
    ).insert()

    saved = await admin.patch("/abuse-policy", json={"public_hourly_ceiling": 50})
    assert saved.status_code == 200, saved.text

    alerted = {m["to"] for m in mailbox if "abuse policy" in m["subject"].lower()}
    assert alerted == {other_owner.email}, "only the other super admin should be notified"


# --- multiple entry, and the closing-time sweep ---


async def _approved_visit(public, hr, seeded, depts, *, multiple_entry: bool) -> dict:
    body = await _request_from_visitor(
        public, seeded, depts, visit_date=_today_local(), multiple_entry=multiple_entry
    )
    approved = await hr.post(f"/submissions/{body['id']}/approve", json={"allowed_minutes": 60})
    assert approved.status_code == 200, approved.text
    return body


def _close_today() -> datetime:
    """The site's closing instant on today's local day."""
    return visits.close_of_day(utcnow())


async def test_the_form_asks_whether_the_visitor_will_come_and_go(public, seeded):
    field = next(
        f for f in (await public.get("/public/form")).json()["fields"]
        if f["key"] == "multiple_entry"
    )
    assert field["type"] == "boolean"
    assert field["required"] is True
    # The consequence, in the visitor's own terms, on the field that decides it.
    assert settings.site_close_time in field["description"]


async def test_a_single_entry_badge_is_still_one_entry(public, hr, seeded, depts):
    body = await _approved_visit(public, hr, seeded, depts, multiple_entry=False)
    code = body["reference"]

    await public.post("/public/visit/check-in", json={"code": code})
    assert (await public.post("/public/visit/check-out", json={"code": code})).status_code == 200
    # Checked out and back in again is exactly the case multiple entry exists for.
    refused = await public.post("/public/visit/check-in", json={"code": code})
    assert refused.status_code == 409
    assert "already checked in" in refused.json()["detail"]


async def test_a_multiple_entry_visitor_can_come_and_go_until_closing(
    public, hr, seeded, depts, late_close
):
    body = await _approved_visit(public, hr, seeded, depts, multiple_entry=True)
    code = body["reference"]

    entered = await public.post("/public/visit/check-in", json={"code": code})
    assert entered.status_code == 200
    first_in = entered.json()["checked_in_at"]

    # Their time is the site's closing hour, not the 60 minutes the approver set.
    stamped = await FormSubmission.get(body["id"])
    assert as_utc(stamped.due_at) == _close_today()

    assert (await public.post("/public/visit/check-out", json={"code": code})).status_code == 200
    back = await public.post("/public/visit/check-in", json={"code": code})
    assert back.status_code == 200, back.text
    assert back.json()["visit_state"] == "on_site"
    # First arrival and latest exit, so the record reads as one span on site rather
    # than only the last leg. Every individual leg is in the audit log.
    assert back.json()["checked_in_at"] == first_in
    assert await AuditLog.find({"action": "visit_checked_in", "entity_id": body["id"]}).count() == 2


async def test_a_multiple_entry_badge_is_refused_once_the_site_has_shut(
    public, hr, seeded, depts, monkeypatch
):
    """The other side of `late_close`: a badge good "until closing" has to stop
    working at closing, or it is good forever."""
    monkeypatch.setattr(settings, "site_close_time", "00:01")
    body = await _approved_visit(public, hr, seeded, depts, multiple_entry=True)

    refused = await public.post("/public/visit/check-in", json={"code": body["reference"]})
    assert refused.status_code == 409
    assert "closed for today" in refused.json()["detail"]


async def test_everyone_still_on_site_is_checked_out_at_closing_time(
    public, hr, desk, seeded, depts, late_close
):
    """An open check-in says a person is in the building. One that is still open the
    next morning makes the whole register untrustworthy."""
    body = await _approved_visit(public, hr, seeded, depts, multiple_entry=True)
    await public.post("/public/visit/check-in", json={"code": body["reference"]})

    # Wind their arrival back to yesterday: the sweep has to close visits by the
    # closing time of *their* day, not of today.
    stamped = await FormSubmission.get(body["id"])
    yesterday = as_utc(stamped.checked_in_at) - timedelta(days=1)
    stamped.checked_in_at = yesterday
    stamped.due_at = visits.close_of_day(yesterday)
    await stamped.save()

    # The desk's overdue poll is what drives the sweep -- no scheduler in the stack.
    assert (await desk.get("/submissions/overdue")).status_code == 200

    closed = await FormSubmission.get(body["id"])
    assert closed.checked_out_at is not None, "the visitor was left on site overnight"
    assert as_utc(closed.checked_out_at) == visits.close_of_day(yesterday)
    # Nobody did this, so no address is invented for the record.
    assert closed.checked_out_by_email is None
    assert await AuditLog.find_one({"action": "visits_closed_at_end_of_day"}) is not None

    # Idempotent: a second poll finds nothing left to close.
    await desk.get("/submissions/overdue")
    assert await AuditLog.find({"action": "visits_closed_at_end_of_day"}).count() == 1


async def test_the_sweep_still_fires_for_a_visit_from_today_once_the_site_has_shut(
    public, hr, desk, seeded, depts, monkeypatch
):
    """The other branch of the sweep's cutoff, and the one it exists for.

    close_out_the_day skips anyone who cannot yet be stamped out, because it runs on the
    /overdue poll every signed-in client makes once a minute. Before closing time that is
    everyone who arrived today; after it, nobody -- and a cutoff that got this the wrong
    way round would leave the sweep quietly never firing, which looks exactly like a
    building where nobody overstays.

    Closing is pinned to 00:01 so it has already passed, and the arrival wound back to
    00:00 so it falls before it. Deterministic in every minute of the local day but the
    first.
    """
    monkeypatch.setattr(settings, "site_close_time", "00:01")
    body = await _approved_visit(public, hr, seeded, depts, multiple_entry=False)
    await public.post("/public/visit/check-in", json={"code": body["reference"]})

    close = _close_today()
    stamped = await FormSubmission.get(body["id"])
    stamped.checked_in_at = close - timedelta(minutes=1)
    await stamped.save()

    assert (await desk.get("/submissions/overdue")).status_code == 200

    closed = await FormSubmission.get(body["id"])
    assert closed.checked_out_at is not None, "the sweep never fired after closing time"
    assert as_utc(closed.checked_out_at) == close


async def test_the_badge_tells_reception_it_is_a_multiple_entry_pass(
    public, hr, seeded, depts
):
    """Reception reads this off the lanyard. Without it a legitimate re-entry gets
    turned away at the door."""
    multi = await _approved_visit(public, hr, seeded, depts, multiple_entry=True)
    single = await _approved_visit(public, hr, seeded, depts, multiple_entry=False)

    label = badge_service._duration_label(await FormSubmission.get(multi["id"]))
    assert "MULTIPLE ENTRY" in label
    assert settings.site_close_time in label
    assert "MULTIPLE" not in badge_service._duration_label(await FormSubmission.get(single["id"]))


async def test_create_submission_stores_the_ad_hoc_host_email(seeded):
    submission = await routing.create_submission(
        seeded,
        {"visitor_name": "Ada Lovelace"},
        [],
        department=None,
        approver=None,
        submitted_by=None,
        submitted_by_email="ada@example.com",
        source="public",
        requested_host_email="grace.hopper@thinkbridge.in",
    )
    assert submission.requested_host_email == "grace.hopper@thinkbridge.in"
    assert submission.department_id is None
    assert submission.requested_approver_id is None
