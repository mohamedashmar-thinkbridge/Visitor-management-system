"""End-to-end over the real ASGI app: auth, RBAC, submit -> approve -> badge,
and the snapshot guarantee."""

import io

from PIL import Image

from app.main import app
from app.models import AuditLog, FormSubmission
from app.services import storage

from .conftest import VALID_VISITOR


def _png(size=(400, 500)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (120, 90, 200)).save(buf, format="PNG")
    return buf.getvalue()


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
        "/auth/login", json={"email": "desk@example.com", "password": "DeskPass123!"}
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


async def test_receptionist_cannot_see_or_approve_others_submissions(desk, admin, seeded):
    mine = await desk.post("/submissions", json={"template_id": str(seeded.id), "data": VALID_VISITOR})
    assert mine.status_code == 201
    submission_id = mine.json()["id"]

    # Another receptionist's submission, created via the admin account.
    theirs = await admin.post(
        "/submissions", json={"template_id": str(seeded.id), "data": VALID_VISITOR}
    )
    theirs_id = theirs.json()["id"]

    listing = (await desk.get("/submissions")).json()
    assert listing["total"] == 1
    assert listing["items"][0]["id"] == submission_id

    # 404 rather than 403 -- do not confirm that the other record exists.
    assert (await desk.get(f"/submissions/{theirs_id}")).status_code == 404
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
    assert body["data"]["electronic_items"][1]["quantity"] == 2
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

    # The badge is a real, openable PNG of the expected size.
    image = Image.open(io.BytesIO(storage.download(body["badge_blob_path"])))
    assert image.format == "PNG"
    assert image.size == (620, 940)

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
    assert image.size == (620, 940)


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
            ]
        },
    )
    assert edit.status_code == 200
    assert len(edit.json()["fields"]) == 2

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
    response = await desk.post(
        "/files",
        params={"kind": "photos"},
        files={"file": ("../../evil.exe", _png(), "application/x-msdownload")},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["content_type"] == "image/png"  # sniffed, not declared
    assert ".." not in body["blob_path"]
    assert body["blob_path"].startswith("photos/") and body["blob_path"].endswith(".png")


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


# --- users ---


async def test_admin_cannot_demote_self(admin, seeded):
    me = (await admin.get("/auth/me")).json()
    response = await admin.patch(f"/users/{me['id']}", json={"role": "receptionist"})
    assert response.status_code == 400


async def test_create_user_and_duplicate_email(admin):
    payload = {"email": "new@example.com", "password": "SomePass123!", "full_name": "New",
               "role": "receptionist"}
    assert (await admin.post("/users", json=payload)).status_code == 201
    assert (await admin.post("/users", json=payload)).status_code == 409
    # Password minimum is enforced by the schema.
    assert (await admin.post("/users", json={**payload, "email": "b@example.com",
                                            "password": "short"})).status_code == 422


async def test_disabled_user_cannot_log_in(admin, anon):
    created = await admin.post("/users", json={
        "email": "temp@example.com", "password": "SomePass123!", "full_name": "Temp"})
    await admin.patch(f"/users/{created.json()['id']}", json={"is_active": False})
    response = await anon.post(
        "/auth/login", json={"email": "temp@example.com", "password": "SomePass123!"}
    )
    assert response.status_code == 401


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

