"""Editable email copy, and the delivery record that says what became of each message.

Two features, one file, because they answer one complaint: a badge that never arrived
was invisible from inside the product, and the copy that would have gone with it could
only be changed by a redeploy.

The half that matters most here is the escaping. A visitor's name reaches an email whose
recipient the same anonymous caller chose, and making the surrounding words editable adds
a second author to that page. So: a super admin's markup is theirs, and every value
interpolated into it is escaped -- and there is a test below that fails if either half of
that stops being true.
"""

import asyncio

import pytest

from app.config import settings
from app.models import AbusePolicy, MailLog, MailTemplate
from app.services import email, mail_templates, maillog
from tests.conftest import VALID_VISITOR


async def _settle():
    for _ in range(50):
        await asyncio.sleep(0.01)


@pytest.fixture
def provider(monkeypatch):
    """A working Resend, capturing what reached the wire."""
    monkeypatch.setattr(settings, "resend_api_key", "re_test")
    sent: list[dict] = []

    def capture(payload):
        sent.append(payload)
        return 200, "{}"

    monkeypatch.setattr(email, "_post_resend", capture)
    return sent


# --- the built-in copy is what shipped ---------------------------------------------


def test_every_builtin_satisfies_its_own_validator():
    """The defaults are the thing a super admin edits *from*, so a default that could
    not be saved is a template nobody can round-trip."""
    for builtin in mail_templates.BUILTINS:
        assert not mail_templates.problems(
            builtin, builtin.subject, builtin.heading, builtin.body
        ), builtin.key


def test_every_placeholder_a_builtin_uses_is_one_it_declares():
    """The declared list is what the editor offers and what a save is checked against.
    A default using something undeclared would be copy nobody could save back."""
    for builtin in mail_templates.BUILTINS:
        used = mail_templates.used_in(builtin.subject, builtin.heading, builtin.body)
        assert used <= set(builtin.placeholders), (builtin.key, used - set(builtin.placeholders))


async def test_the_subject_keeps_its_shape_with_and_without_a_date(db):
    """`{{when_suffix}}` exists so a request with no scheduled time does not get a
    subject ending in a dangling "for"."""
    with_date, _, _ = await mail_templates.render("badge", {"when_suffix": " for 10 Aug 2026"})
    without, _, _ = await mail_templates.render("badge", {"when_suffix": ""})
    assert with_date.endswith("Request Approved for 10 Aug 2026")
    assert without.endswith("Request Approved")


# --- editing -----------------------------------------------------------------------


BODY = "<p>Hello {{name}}, your visit is confirmed.</p>{{reference_block}}"


async def test_a_super_admin_can_rewrite_a_mail_and_the_next_one_sent_says_so(
    admin, provider
):
    saved = await admin.put(
        "/mail/templates/badge",
        json={"subject": "Come on in{{when_suffix}}", "heading": "You are expected", "body": BODY},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["is_customised"] is True

    await email.send_badge(
        "ada@example.com", "Ada Lovelace", b"%PDF-fake", "ABC12345", "Hema Rao", None,
        when="10 Aug 2026",
    )
    await _settle()

    message = provider[0]
    assert message["subject"] == "Come on in for 10 Aug 2026"
    assert "You are expected" in message["html"]
    assert "your visit is confirmed" in message["html"]
    # The reference block is a block placeholder, so it arrives as rendered HTML.
    assert "ABC12345" in message["html"]


async def test_every_email_can_be_rewritten_and_the_rewrite_is_what_is_live(admin):
    """All seven, not just the two the other tests happen to use.

    The report this covers was "the visitor mail and the new-request alert do not save,
    the old wording still goes out" -- which is a claim about one specific pair of keys,
    and the only way to hold it is to assert the round trip for every one of them.
    Persistence and delivery are separate halves: this is the first, and
    mail_templates.live is exactly what the senders read.
    """
    for builtin in mail_templates.BUILTINS:
        response = await admin.put(
            f"/mail/templates/{builtin.key}",
            json={
                "subject": builtin.subject,
                "heading": builtin.heading,
                # Appended rather than replaced so every required placeholder survives:
                # a body that dropped one would be refused, and a 422 here would prove
                # nothing about saving.
                "body": builtin.body + "<p>Rewritten copy.</p>",
            },
        )
        assert response.status_code == 200, (builtin.key, response.text)
        _, _, body = await mail_templates.live(builtin.key)
        assert "Rewritten copy." in body, builtin.key


async def test_the_two_emails_a_new_request_sends_carry_the_saved_copy(
    admin, public, seeded, depts, provider
):
    """The pair named in the report, end to end: a visitor submits, and both the
    acknowledgement they get and the alert their approver gets are composed from what
    was saved rather than from the copy the release ships."""
    for key, body in (
        ("acknowledgement", "<p>Saved visitor copy for {{name}}.</p>{{reference_block}}"),
        ("request_alert", "<p>Saved approver copy about {{visitor_name}}.</p>{{review_button}}"),
    ):
        saved = await admin.put(
            f"/mail/templates/{key}",
            json={"subject": f"Saved subject for {key}", "heading": "Saved heading", "body": body},
        )
        assert saved.status_code == 200, saved.text

    department_id = str(depts["hr"].id)
    approvers = (await public.get(f"/public/departments/{department_id}/approvers")).json()
    submitted = await public.post(
        "/public/submissions",
        json={
            "template_id": str(seeded.id),
            "department_id": department_id,
            "requested_approver_id": approvers[0]["id"],
            "data": {**VALID_VISITOR},
        },
    )
    assert submitted.status_code == 201, submitted.text
    await _settle()

    by_subject = {message["subject"]: message for message in provider}
    visitor_mail = by_subject["Saved subject for acknowledgement"]
    assert "Saved visitor copy for Ada Lovelace." in visitor_mail["html"]
    # Every approver of the department gets the alert; one is enough to prove the copy.
    approver_mail = by_subject["Saved subject for request_alert"]
    assert "Saved approver copy about Ada Lovelace." in approver_mail["html"]


async def test_the_badge_is_still_attached_to_a_reworded_approval(admin, provider):
    """The attachment is added by the platform, not by the template. An operator who
    rewords this mail must not be able to accidentally stop the badge going with it."""
    await admin.put(
        "/mail/templates/badge",
        json={"subject": "Approved", "heading": "Approved", "body": "<p>{{reference_block}}</p>"},
    )

    await email.send_badge(
        "ada@example.com", "Ada", b"%PDF-fake", "ABC12345", None, None
    )
    await _settle()

    assert provider[0]["attachments"][0]["filename"] == "visitor-badge-ABC12345.pdf"


async def test_reverting_goes_back_to_the_copy_the_platform_ships(admin, provider):
    await admin.put(
        "/mail/templates/rejection",
        json={"subject": "No", "heading": "No", "body": "<p>No.</p>"},
    )
    reverted = await admin.delete("/mail/templates/rejection")
    assert reverted.status_code == 200
    assert reverted.json()["is_customised"] is False
    assert await MailTemplate.find_one(MailTemplate.key == "rejection") is None

    await email.send_rejection("ada@example.com", "Ada", "Visitor Registration", None)
    await _settle()
    assert "was not approved" in provider[0]["html"]


async def test_reverting_an_email_nobody_edited_is_not_an_error(admin):
    """The screen offers Revert whether or not there is an override, because "is this
    customised" is not something somebody holds in their head."""
    assert (await admin.delete("/mail/templates/badge")).status_code == 200


async def test_a_placeholder_this_email_does_not_have_is_refused(admin):
    """The whole reason validation is at save time: a typo caught here is a typo
    somebody fixes, and a typo caught at render time is `{{referenc_block}}` sitting in
    a visitor's inbox."""
    refused = await admin.put(
        "/mail/templates/badge",
        json={
            "subject": "Approved",
            "heading": "Approved",
            "body": "<p>{{referenc_block}} {{visitor_phone}}</p>",
        },
    )
    assert refused.status_code == 422
    assert "referenc_block" in refused.text and "visitor_phone" in refused.text
    # Both problems in one answer -- fixing them one round trip at a time is how a
    # person gives up and pastes the default back.
    assert "reference_block" in refused.text


async def test_an_email_cannot_be_saved_without_the_piece_it_needs_to_work(admin):
    """A badge mail with no reference is a visitor who cannot check themselves in."""
    refused = await admin.put(
        "/mail/templates/badge",
        json={"subject": "Approved", "heading": "Approved", "body": "<p>You are in.</p>"},
    )
    assert refused.status_code == 422
    assert "reference_block" in refused.text


async def test_an_empty_body_is_refused(admin):
    refused = await admin.put(
        "/mail/templates/badge",
        json={"subject": "Approved", "heading": "Approved", "body": "   "},
    )
    assert refused.status_code == 422


async def test_an_unknown_email_is_a_404_not_a_new_template(admin):
    response = await admin.put(
        "/mail/templates/invented",
        json={"subject": "x", "heading": "x", "body": "<p>x</p>"},
    )
    assert response.status_code == 404
    assert await MailTemplate.find_one(MailTemplate.key == "invented") is None


async def test_a_department_admin_can_neither_read_nor_write_the_templates(hr):
    """Unlike the rest of the Settings page, this is not shown read-only: these are the
    words the organisation sends under its own name."""
    assert (await hr.get("/mail/templates")).status_code == 403
    assert (
        await hr.put(
            "/mail/templates/badge",
            json={"subject": "x", "heading": "x", "body": "<p>{{reference_block}}</p>"},
        )
    ).status_code == 403


async def test_the_editor_is_given_the_default_alongside_the_override(admin):
    await admin.put(
        "/mail/templates/checkin_alert",
        json={"subject": "Arrived", "heading": "Arrived", "body": "<p>{{visitor_name}}</p>"},
    )
    row = next(t for t in (await admin.get("/mail/templates")).json() if t["key"] == "checkin_alert")
    assert row["subject"] == "Arrived"
    assert row["default_heading"] == "Your visitor has arrived"
    assert row["updated_by_email"]


# --- escaping: the half that must not regress --------------------------------------


async def test_a_visitors_name_cannot_inject_markup_into_a_reworded_mail(admin, provider):
    """Making the words editable adds a second author to a page that already carries a
    value an anonymous caller typed. The super admin's markup is theirs; the visitor's
    name is not."""
    await admin.put(
        "/mail/templates/checkin_alert",
        json={
            "subject": "Arrived",
            "heading": "Arrived",
            "body": "<p><em>{{visitor_name}}</em> is here.</p>",
        },
    )

    await email.send_checkin_alert(
        "host@thinkbridge.in", "Hema", "<img src=x onerror=alert(1)>Ada"
    )
    await _settle()

    html = provider[0]["html"]
    # The template's own markup survived...
    assert "<em>" in html
    # ...and the name's did not.
    assert "<img" not in html
    assert "&lt;img" in html


async def test_a_block_placeholder_keeps_the_html_the_platform_composed(admin, provider):
    """Blocks are the exception, and the exception is what makes a conditional sentence
    editable at all -- a note box that is a box when there is a note and nothing when
    there is not."""
    await email.send_rejection("ada@example.com", "Ada", "Form", "Wrong day, sorry")
    await _settle()
    assert "Note from your host" in provider[0]["html"]
    assert "Wrong day, sorry" in provider[0]["html"]

    provider.clear()
    await email.send_rejection("ada@example.com", "Ada", "Form", None)
    await _settle()
    assert "Note from your host" not in provider[0]["html"]


async def test_a_note_cannot_inject_markup_through_its_block(admin, provider):
    """The block is composed by this app, which means *this app* is responsible for
    escaping what it puts in one. A note comes from whoever pressed Reject."""
    await email.send_rejection("ada@example.com", "Ada", "Form", "<script>x</script>")
    await _settle()
    assert "<script>" not in provider[0]["html"]


# --- the delivery record -----------------------------------------------------------


async def test_a_delivered_message_is_recorded_as_sent(db, provider):
    assert await email.send_acknowledgement(
        "ada@example.com", "Ada", "Visitor Registration", "ABC12345"
    )
    await _settle()

    row = await MailLog.find_one({})
    assert row.to == "ada@example.com"
    assert row.template_key == "acknowledgement"
    assert row.status == "sent"
    assert row.error is None
    assert row.settled_at is not None
    assert row.provider == "resend"


async def test_a_rejected_message_records_the_providers_own_words(db, monkeypatch):
    """The reported bug. A 403 for an unverified sending domain and a 422 for a bad
    address are both a failed send and are fixed in completely different places, so the
    body is the only useful thing to keep."""
    monkeypatch.setattr(settings, "resend_api_key", "re_test")
    monkeypatch.setattr(
        email, "_post_resend", lambda _p: (403, '{"message":"domain not verified"}')
    )

    await email.send_acknowledgement("ada@example.com", "Ada", "Form", "ABC12345")
    await _settle()

    row = await MailLog.find_one({})
    assert row.status == "failed"
    assert "403" in row.error and "domain not verified" in row.error


async def test_a_message_the_platform_declined_to_send_is_recorded_as_skipped(
    db, monkeypatch, provider
):
    """The likeliest cause of "the visitor got nothing" during testing, and previously
    a warning in stdout and nothing else: the visitor cap counts the acknowledgement and
    the badge against one address, and a morning of rehearsal requests reaches it."""
    # Patched where email.py reads it: the module imported the accessor by name, so
    # rebinding app.models.abuse_policy would leave this call site on the old one.
    monkeypatch.setattr(
        email, "abuse_policy", lambda: AbusePolicy(visitor_email_hourly_cap=1)
    )

    assert await email.send_acknowledgement("ada@example.com", "Ada", "Form", "ABC12345")
    assert not await email.send_badge(
        "ada@example.com", "Ada", b"%PDF", "ABC12345", "Hema", None
    )
    await _settle()

    rows = {row.status: row for row in await MailLog.find_all().to_list()}
    assert rows["sent"].template_key == "acknowledgement"
    skipped = rows["skipped"]
    assert skipped.template_key == "badge"
    assert "visitor email cap 1/hour" in skipped.error


async def test_an_unconfigured_deployment_records_why_nothing_went_out(db, monkeypatch):
    monkeypatch.setattr(settings, "resend_api_key", "")
    monkeypatch.setattr(settings, "smtp_host", "")

    assert not await email.send_acknowledgement("ada@example.com", "Ada", "Form", "ABC1")
    await _settle()

    row = await MailLog.find_one({})
    assert row.status == "skipped"
    assert "No mail provider configured" in row.error
    assert row.provider is None


async def test_the_log_never_breaks_a_send(monkeypatch, provider):
    """No `db` fixture, so Beanie is not initialised and every write here fails. The
    whole point of services/email.py is that a request a visitor is waiting on does not
    fail because a mail server did; a logging layer that could break the send would be a
    strictly worse version of the problem it exists to diagnose."""
    assert await email.send_acknowledgement("ada@example.com", "Ada", "Form", "ABC1")
    await _settle()
    assert provider, "the message did not go out"


async def test_the_error_text_is_bounded(db, monkeypatch):
    """A provider that answers a rejection with a page of HTML should not put a page of
    HTML into every row of a table somebody has to read."""
    monkeypatch.setattr(settings, "resend_api_key", "re_test")
    monkeypatch.setattr(email, "_post_resend", lambda _p: (500, "x" * 5000))

    await email.send_acknowledgement("ada@example.com", "Ada", "Form", "ABC1")
    await _settle()

    row = await MailLog.find_one({})
    assert len(row.error) <= maillog.ERROR_LIMIT


# --- the screen that reads it ------------------------------------------------------


async def test_the_log_lists_newest_first_with_counts_for_every_status(admin, provider):
    await email.send_acknowledgement("ada@example.com", "Ada", "Form", "ABC1")
    await _settle()

    page = (await admin.get("/mail/log")).json()
    assert page["total"] == 1
    assert page["items"][0]["to"] == "ada@example.com"
    assert page["items"][0]["status"] == "sent"
    # Every status is present even at zero, so the "failed" tile is a number somebody
    # can watch rather than a key that appears only once there is bad news.
    assert set(page["counts"]) == {"sent", "failed", "skipped", "queued"}
    assert page["counts"]["failed"] == 0


async def test_the_counts_do_not_follow_the_filter(admin, monkeypatch, provider):
    """Filtering to "sent" must not make the failure count read zero -- that is the one
    number somebody came to the screen for."""
    await email.send_acknowledgement("good@example.com", "Ada", "Form", "ABC1")
    await _settle()
    monkeypatch.setattr(email, "_post_resend", lambda _p: (500, "boom"))
    await email.send_acknowledgement("bad@example.com", "Ada", "Form", "ABC2")
    await _settle()

    filtered = (await admin.get("/mail/log?status=sent")).json()
    assert [row["to"] for row in filtered["items"]] == ["good@example.com"]
    assert filtered["total"] == 1
    assert filtered["counts"]["failed"] == 1


async def test_an_unknown_status_filter_is_refused(admin):
    assert (await admin.get("/mail/log?status=maybe")).status_code == 422


async def test_only_a_super_admin_can_read_the_log(hr, desk):
    """Every row names a mailbox somebody typed into a public form. That is a visitor's
    personal data, not a policy value a department admin came to look up."""
    assert (await hr.get("/mail/log")).status_code == 403
    assert (await desk.get("/mail/log")).status_code == 403


async def test_the_log_pages(admin, provider):
    for index in range(5):
        await email.send_acknowledgement(f"v{index}@example.com", "Ada", "Form", "ABC1")
    await _settle()

    first = (await admin.get("/mail/log?page=1&page_size=2")).json()
    second = (await admin.get("/mail/log?page=2&page_size=2")).json()
    assert first["total"] == 5 and len(first["items"]) == 2
    assert {row["id"] for row in first["items"]}.isdisjoint({row["id"] for row in second["items"]})


async def test_there_is_no_route_to_edit_or_delete_a_log_row(admin):
    """It is a record of what the transport did. An operator who can rewrite it cannot
    use it to answer "was this actually sent"."""
    row = await MailLog(to="a@b.com", subject="x").insert()
    assert (await admin.delete(f"/mail/log/{row.id}")).status_code in (404, 405)
    assert (await admin.patch(f"/mail/log/{row.id}", json={"status": "sent"})).status_code in (
        404,
        405,
    )
