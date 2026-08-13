# Unlisted-Host Visitor Requests Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a visitor on the public portal name a host who is not a registered department approver, by email, and have that person (plus one designated "office admin") notified — with the office admin, a super admin, doing the actual Approve/Reject in the dashboard exactly as today.

**Architecture:** The request becomes an *unrouted* `FormSubmission` (`department_id = None`), a state the model already supports for staff walk-ins. `_load_for` already means only a `super_admin` can see/act on an unrouted submission, so making the office admin a super admin gives it approval authority for free — no new role, no new permission check. A new `requested_host_email` field carries the address; a new `services/teams.py`-style pair of functions (`email.send_host_visit_notice`, `notify.announce_unlisted_host`) sends the notice.

**Tech Stack:** FastAPI + Beanie (Mongo) backend, Next.js/React frontend, pytest, existing `services/email.py` transport (Resend/SMTP).

**Spec:** `docs/superpowers/specs/2026-08-13-unlisted-host-requests-design.md`

---

### Task 1: Data model fields

**Files:**
- Modify: `backend/app/models.py:248-249` (`FormSubmission`), `backend/app/models.py:439` (`NotificationSettings`)
- Test: `backend/tests/test_api.py`

- [ ] **Step 1: Write the failing test**

Add to `backend/tests/test_api.py`, near the other model-level tests (after the imports, anywhere at module level is fine — put it right before the `# --- auth ---` section marker at line 45):

```python
from app.models import NotificationSettings  # add to the existing `from app.models import (...)` block


def test_new_unlisted_host_fields_default_safely():
    """Both new fields must default to "feature not turned on yet" so an existing
    deployment behaves exactly as it did before this migration-free field addition."""
    prefs = NotificationSettings()
    assert prefs.office_admin_user_id is None
    assert prefs.allowed_host_email_domains == ["thinkbridge.in", "thinkbridge.com"]
    assert prefs.notify_host_email_on_request is True

    submission = FormSubmission(template_id="x", template_name="x", template_snapshot=[], data={})
    assert submission.requested_host_email is None
```

Note: `NotificationSettings` is not yet imported in `test_api.py` — add it to the existing
`from app.models import (...)` block at the top of the file (it already imports
`FormSubmission`, so only `NotificationSettings` needs adding).

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && uv run pytest tests/test_api.py::test_new_unlisted_host_fields_default_safely -v`
Expected: FAIL with `AttributeError` (no `office_admin_user_id` / `requested_host_email` yet).

- [ ] **Step 3: Add the fields**

In `backend/app/models.py`, inside `class FormSubmission`, right after the existing:

```python
    requested_approver_id: str | None = None
    requested_approver_name: str | None = None
```

add:

```python
    # Set instead of the two above when the visitor named a host who is not a
    # registered approver -- see services/notify.announce_unlisted_host. The two
    # are mutually exclusive; routers/public.py enforces that, never both.
    requested_host_email: str | None = None
```

In `backend/app/models.py`, inside `class NotificationSettings`, right after the existing:

```python
    notify_host_on_checkin: bool = True
```

add:

```python
    # Sent when a visitor names a host who is not a registered approver -- see
    # services/notify.announce_unlisted_host. Independent of the toggle above: this
    # is the one case where nobody with a User account was named at all.
    notify_host_email_on_request: bool = True

    # --- unlisted-host requests -----------------------------------------------
    # The one user Cc'd on every such notice. None means the feature is not set up
    # yet, and the portal must not offer "someone else" with nowhere for it to go.
    office_admin_user_id: str | None = None
    # Domains an ad-hoc host email may use. A visitor cannot be trusted to only ever
    # name a real colleague, so this is an allow-list, not a warning.
    allowed_host_email_domains: list[str] = ["thinkbridge.in", "thinkbridge.com"]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && uv run pytest tests/test_api.py::test_new_unlisted_host_fields_default_safely -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
cd backend
git add app/models.py tests/test_api.py
git commit -m "feat: add data model fields for unlisted-host requests"
```

---

### Task 2: Notification settings API exposes the new fields

**Files:**
- Modify: `backend/app/schemas.py:355-378` (`NotificationSettingsOut`, `NotificationSettingsIn`)
- Modify: `backend/app/routers/notifications.py:19-29` (`_out`)
- Test: `backend/tests/test_api.py`

- [ ] **Step 1: Write the failing test**

Add to `backend/tests/test_api.py`, in the "the mail flow" section near the other notification-settings tests (search for `async def test_the_notification_toggles_decide_who_gets_mail`, add this test after it):

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && uv run pytest tests/test_api.py::test_office_admin_and_domain_list_are_editable_by_a_super_admin -v`
Expected: FAIL — `office_admin_user_id` is not a recognised field on `NotificationSettingsIn`/`Out` yet, so it's silently dropped and the assertion on the read-back fails (pydantic ignores unknown keys on `NotificationSettingsIn` by default; the response simply won't carry the field, causing a `KeyError`).

- [ ] **Step 3: Update the schemas**

In `backend/app/schemas.py`, replace:

```python
class NotificationSettingsOut(BaseModel):
    """Which of the five automated emails the platform sends."""

    notify_visitor_on_request: bool
    notify_visitor_on_decision: bool
    notify_department_admins: bool
    notify_super_admins: bool
    notify_host_on_checkin: bool
    updated_at: datetime
    updated_by_email: str | None = None
    # Read-only, so the screen can say "nothing will send" rather than let a super
    # admin toggle four switches that do nothing because no provider key is set.
    email_configured: bool


class NotificationSettingsIn(BaseModel):
    """Every field optional: the screen PATCHes one switch at a time."""

    notify_visitor_on_request: bool | None = None
    notify_visitor_on_decision: bool | None = None
    notify_department_admins: bool | None = None
    notify_super_admins: bool | None = None
    notify_host_on_checkin: bool | None = None
```

with:

```python
class NotificationSettingsOut(BaseModel):
    """Which of the six automated emails the platform sends, and the unlisted-host
    configuration alongside them."""

    notify_visitor_on_request: bool
    notify_visitor_on_decision: bool
    notify_department_admins: bool
    notify_super_admins: bool
    notify_host_on_checkin: bool
    notify_host_email_on_request: bool
    office_admin_user_id: str | None = None
    allowed_host_email_domains: list[str]
    updated_at: datetime
    updated_by_email: str | None = None
    # Read-only, so the screen can say "nothing will send" rather than let a super
    # admin toggle switches that do nothing because no provider key is set.
    email_configured: bool


class NotificationSettingsIn(BaseModel):
    """Every field optional: the screen PATCHes one control at a time."""

    notify_visitor_on_request: bool | None = None
    notify_visitor_on_decision: bool | None = None
    notify_department_admins: bool | None = None
    notify_super_admins: bool | None = None
    notify_host_on_checkin: bool | None = None
    notify_host_email_on_request: bool | None = None
    office_admin_user_id: str | None = None
    allowed_host_email_domains: list[str] | None = None
```

- [ ] **Step 4: Update the router's `_out`**

In `backend/app/routers/notifications.py`, replace:

```python
def _out(s: NotificationSettings) -> NotificationSettingsOut:
    return NotificationSettingsOut(
        notify_visitor_on_request=s.notify_visitor_on_request,
        notify_visitor_on_decision=s.notify_visitor_on_decision,
        notify_department_admins=s.notify_department_admins,
        notify_super_admins=s.notify_super_admins,
        notify_host_on_checkin=s.notify_host_on_checkin,
        updated_at=s.updated_at,
        updated_by_email=s.updated_by_email,
        email_configured=settings.mail_provider is not None,
    )
```

with:

```python
def _out(s: NotificationSettings) -> NotificationSettingsOut:
    return NotificationSettingsOut(
        notify_visitor_on_request=s.notify_visitor_on_request,
        notify_visitor_on_decision=s.notify_visitor_on_decision,
        notify_department_admins=s.notify_department_admins,
        notify_super_admins=s.notify_super_admins,
        notify_host_on_checkin=s.notify_host_on_checkin,
        notify_host_email_on_request=s.notify_host_email_on_request,
        office_admin_user_id=s.office_admin_user_id,
        allowed_host_email_domains=s.allowed_host_email_domains,
        updated_at=s.updated_at,
        updated_by_email=s.updated_by_email,
        email_configured=settings.mail_provider is not None,
    )
```

Note: `PATCH /notifications/settings` already does
`payload.model_dump(exclude_unset=True, exclude_none=True)` and `setattr`s each key
straight onto the document — no other change needed there. `exclude_none=True` means
sending `office_admin_user_id: null` will *not* clear it via this route; that's fine,
nothing in this plan needs to un-set it via the API (a super admin picking a different
user overwrites it; there's no "remove the office admin" UI action planned).

- [ ] **Step 5: Run test to verify it passes**

Run: `cd backend && uv run pytest tests/test_api.py::test_office_admin_and_domain_list_are_editable_by_a_super_admin -v`
Expected: PASS

- [ ] **Step 6: Run the full backend suite to check for regressions**

Run: `cd backend && uv run pytest -q`
Expected: all passing (this task only adds fields with backward-compatible defaults).

- [ ] **Step 7: Commit**

```bash
cd backend
git add app/schemas.py app/routers/notifications.py tests/test_api.py
git commit -m "feat: expose unlisted-host settings on the notifications API"
```

---

### Task 3: `routing.create_submission` accepts the ad-hoc host email

**Files:**
- Modify: `backend/app/services/routing.py:85-124`
- Test: `backend/tests/test_api.py`

- [ ] **Step 1: Write the failing test**

Add to `backend/tests/test_api.py` (near the other routing-focused tests, or at the end of
the file):

```python
async def test_create_submission_stores_the_ad_hoc_host_email(seeded):
    from app.services import routing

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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && uv run pytest tests/test_api.py::test_create_submission_stores_the_ad_hoc_host_email -v`
Expected: FAIL with `TypeError: create_submission() got an unexpected keyword argument 'requested_host_email'`

- [ ] **Step 3: Add the parameter**

In `backend/app/services/routing.py`, replace the `create_submission` signature and body:

```python
async def create_submission(
    template: FormTemplate,
    cleaned: dict,
    files: list[FileRef],
    *,
    department: Department | None,
    approver: User | None,
    submitted_by: str | None,
    submitted_by_email: str | None,
    source: SubmissionSource,
) -> FormSubmission:
    # The id is minted here instead of by the insert, so the visitor's reference is
    # derived from it and stored by the same write. Deriving it afterwards would need a
    # second save, and the gap between the two is a submission nobody can look up.
    submission_id = PydanticObjectId()
    return await FormSubmission(
        id=submission_id,
        template_id=str(template.id),
        template_name=template.name,
        # The whole point: freeze the field definitions with the answers.
        template_snapshot=template.fields,
        data=cleaned,
        files=files,
        department_id=str(department.id) if department else None,
        department_name=department.name if department else None,
        requested_approver_id=str(approver.id) if approver else None,
        requested_approver_name=approver.full_name if approver else None,
        # Asked of the snapshot by type, not by field name -- templates are
        # user-defined and a form need not call its date field "visit_date".
        scheduled_at=local_to_utc(
            first_value(template.fields, cleaned, "date"),
            first_value(template.fields, cleaned, "time"),
        ),
        # What the visitor quotes to read their status, and what the badge prints.
        reference=reference_of(submission_id),
        source=source,
        submitted_by=submitted_by,
        submitted_by_email=submitted_by_email,
    ).insert()
```

with:

```python
async def create_submission(
    template: FormTemplate,
    cleaned: dict,
    files: list[FileRef],
    *,
    department: Department | None,
    approver: User | None,
    submitted_by: str | None,
    submitted_by_email: str | None,
    source: SubmissionSource,
    requested_host_email: str | None = None,
) -> FormSubmission:
    # The id is minted here instead of by the insert, so the visitor's reference is
    # derived from it and stored by the same write. Deriving it afterwards would need a
    # second save, and the gap between the two is a submission nobody can look up.
    submission_id = PydanticObjectId()
    return await FormSubmission(
        id=submission_id,
        template_id=str(template.id),
        template_name=template.name,
        # The whole point: freeze the field definitions with the answers.
        template_snapshot=template.fields,
        data=cleaned,
        files=files,
        department_id=str(department.id) if department else None,
        department_name=department.name if department else None,
        requested_approver_id=str(approver.id) if approver else None,
        requested_approver_name=approver.full_name if approver else None,
        requested_host_email=requested_host_email,
        # Asked of the snapshot by type, not by field name -- templates are
        # user-defined and a form need not call its date field "visit_date".
        scheduled_at=local_to_utc(
            first_value(template.fields, cleaned, "date"),
            first_value(template.fields, cleaned, "time"),
        ),
        # What the visitor quotes to read their status, and what the badge prints.
        reference=reference_of(submission_id),
        source=source,
        submitted_by=submitted_by,
        submitted_by_email=submitted_by_email,
    ).insert()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && uv run pytest tests/test_api.py::test_create_submission_stores_the_ad_hoc_host_email -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
cd backend
git add app/services/routing.py tests/test_api.py
git commit -m "feat: routing.create_submission accepts an ad-hoc host email"
```

---

### Task 4: `email.send` supports Cc, and a new host-visit-notice email

**Files:**
- Modify: `backend/app/services/email.py`
- Test: `backend/tests/test_email.py`

- [ ] **Step 1: Write the failing tests**

Add to `backend/tests/test_email.py`:

```python
async def test_cc_reaches_the_resend_payload(monkeypatch):
    monkeypatch.setattr(settings, "resend_api_key", "re_test")
    sent: dict = {}

    def capture(payload):
        sent.update(payload)
        return 200, "{}"

    monkeypatch.setattr(email, "_post_resend", capture)

    await email.send(
        "host@thinkbridge.in", "Subject", "<p>hi</p>", cc=["office.admin@example.com"]
    )
    for _ in range(50):
        await asyncio.sleep(0.01)
        if sent:
            break

    assert sent["cc"] == ["office.admin@example.com"]


def test_cc_reaches_the_smtp_message():
    """`_message` is the pure function both transports build from -- the SMTP path
    (`_via_smtp`) sends whatever headers land on this message, unmocked, so proving
    the header is present here proves the SMTP path carries it without inventing a
    new aiosmtplib-mocking harness this suite has never needed before."""
    msg = email._message(
        "host@thinkbridge.in", "Subject", "<p>hi</p>", None, None,
        cc=["office.admin@example.com"],
    )
    assert msg["Cc"] == "office.admin@example.com"


async def test_send_host_visit_notice_has_no_login_only_link(monkeypatch):
    """The recipient has no dashboard account -- a "Review the request" button
    would dead-end at a sign-in page, so this email must not have one."""
    monkeypatch.setattr(settings, "resend_api_key", "re_test")
    sent: dict = {}
    monkeypatch.setattr(email, "_post_resend", lambda payload: (sent.update(payload), (200, "{}"))[1])

    await email.send_host_visit_notice(
        "host@thinkbridge.in",
        ["office.admin@example.com"],
        "Ada Lovelace",
        "10 Aug 2026, 14:30",
        "Grace Hopper",
    )
    for _ in range(50):
        await asyncio.sleep(0.01)
        if sent:
            break

    assert "Ada Lovelace" in sent["html"]
    assert "Grace Hopper" in sent["html"]
    assert sent["cc"] == ["office.admin@example.com"]
    assert "href" not in sent["html"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/test_email.py::test_cc_reaches_the_resend_payload tests/test_email.py::test_cc_reaches_the_smtp_message tests/test_email.py::test_send_host_visit_notice_has_no_login_only_link -v`
Expected: FAIL — `send()`/`_message()` have no `cc` parameter, and `send_host_visit_notice` does not exist.

- [ ] **Step 3: Add `cc` to the transport**

In `backend/app/services/email.py`, replace the `send` signature and its two transport
branches:

```python
async def send(
    to: str,
    subject: str,
    html: str,
    text: str | None = None,
    attachments: list[tuple[str, bytes, str]] | None = None,
    *,
    visitor: bool = False,
) -> bool:
```

with:

```python
async def send(
    to: str,
    subject: str,
    html: str,
    text: str | None = None,
    attachments: list[tuple[str, bytes, str]] | None = None,
    *,
    visitor: bool = False,
    cc: list[str] | None = None,
) -> bool:
```

Then replace:

```python
    if provider == "resend":
        coro = _via_resend(to, subject, html, text, attachments)
    else:
        coro = _via_smtp(_message(to, subject, html, text, attachments))
```

with:

```python
    if provider == "resend":
        coro = _via_resend(to, subject, html, text, attachments, cc)
    else:
        coro = _via_smtp(_message(to, subject, html, text, attachments, cc))
```

Then replace `_message`:

```python
def _message(
    to: str,
    subject: str,
    html: str,
    text: str | None,
    attachments: list[tuple[str, bytes, str]] | None,
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = f"{settings.email_from_name} <{settings.email_from}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text or _strip_tags(html))
    msg.add_alternative(html, subtype="html")
    for filename, data, content_type in attachments or []:
        maintype, _, subtype = content_type.partition("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return msg
```

with:

```python
def _message(
    to: str,
    subject: str,
    html: str,
    text: str | None,
    attachments: list[tuple[str, bytes, str]] | None,
    cc: list[str] | None = None,
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = f"{settings.email_from_name} <{settings.email_from}>"
    msg["To"] = to
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg["Subject"] = subject
    msg.set_content(text or _strip_tags(html))
    msg.add_alternative(html, subtype="html")
    for filename, data, content_type in attachments or []:
        maintype, _, subtype = content_type.partition("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return msg
```

`aiosmtplib.send` reads its recipient list from the message's `To`/`Cc`/`Bcc` headers
when no explicit `recipients=` is passed (which `_via_smtp` does not pass) — adding the
`Cc` header is sufficient, no change needed in `_via_smtp` itself.

Then replace `_via_resend`:

```python
async def _via_resend(
    to: str,
    subject: str,
    html: str,
    text: str | None,
    attachments: list[tuple[str, bytes, str]] | None,
) -> None:
    payload: dict = {
        "from": f"{settings.email_from_name} <{settings.email_from}>",
        "to": [to],
        "subject": subject,
        "html": html,
        "text": text or _strip_tags(html),
    }
```

with:

```python
async def _via_resend(
    to: str,
    subject: str,
    html: str,
    text: str | None,
    attachments: list[tuple[str, bytes, str]] | None,
    cc: list[str] | None = None,
) -> None:
    payload: dict = {
        "from": f"{settings.email_from_name} <{settings.email_from}>",
        "to": [to],
        "subject": subject,
        "html": html,
        "text": text or _strip_tags(html),
    }
    if cc:
        payload["cc"] = cc
```

(leave the rest of `_via_resend` — the attachment-encoding block and the `_post_resend`
call — untouched).

- [ ] **Step 4: Add `send_host_visit_notice`**

In `backend/app/services/email.py`, add this new function after `send_badge` (i.e. right
before `async def send_abuse_policy_changed`):

```python
async def send_host_visit_notice(
    to: str,
    cc: list[str],
    visitor_name: str,
    when: str | None,
    office_admin_name: str,
) -> bool:
    """The one email in this module whose recipient has no dashboard login.

    Sent when a visitor names a host who is not a registered approver (see
    services.notify.announce_unlisted_host). No "Review the request" button --
    that link needs a sign-in this person does not have, and a button that
    dead-ends at a login page is worse than no button. Confirmation happens over
    ordinary email, outside this system: the host replies, and whoever is Cc'd
    (the office admin) acts on it in the dashboard.
    """
    return await send(
        to,
        _subject("New Visit Request", when),
        _shell(
            "A visit request needs confirming",
            f"<p>Hello,</p>"
            f"<p><strong>{_text(visitor_name, NAME_DISPLAY_LIMIT)}</strong> has asked to "
            f"visit you{f', expected {_text(when)}' if when else ''}.</p>"
            "<p>If this is expected, please reply to confirm so it can be approved, or "
            f"contact <strong>{_text(office_admin_name, NAME_DISPLAY_LIMIT)}</strong> "
            "directly.</p>",
        ),
        cc=cc,
    )
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && uv run pytest tests/test_email.py -v`
Expected: all PASS, including the three new tests.

- [ ] **Step 6: Run the full backend suite**

Run: `cd backend && uv run pytest -q`
Expected: all passing.

- [ ] **Step 7: Commit**

```bash
cd backend
git add app/services/email.py tests/test_email.py
git commit -m "feat: cc support in email transport, add send_host_visit_notice"
```

---

### Task 5: `notify.announce_unlisted_host`, and check-in parity

**Files:**
- Modify: `backend/app/services/notify.py`
- Test: `backend/tests/test_api.py`

- [ ] **Step 1: Write the failing test**

Add to `backend/tests/test_api.py`, in the "the mail flow" section, after
`test_an_approval_sends_the_badge_as_a_pdf_with_the_approvers_note`:

```python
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
```

Note: `mailbox` here is the same fixture already defined in `test_api.py` (it
monkeypatches `app.services.email.send`).

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/test_api.py::test_unlisted_host_gets_a_notice_cc_to_the_office_admin tests/test_api.py::test_unlisted_host_notice_is_a_noop_with_no_office_admin_configured tests/test_api.py::test_checkin_also_emails_an_ad_hoc_host -v`
Expected: FAIL — the first two with `AttributeError: module 'app.services.notify' has
no attribute 'announce_unlisted_host'`; the check-in one with `assert 0 == 1`
(`announce_checkin` does not yet look at `requested_host_email`).

- [ ] **Step 3: Add `announce_unlisted_host`**

In `backend/app/services/notify.py`, add this new function after `announce_new_request`
(right before `async def announce_checkin`):

```python
async def announce_unlisted_host(submission: FormSubmission) -> int:
    """Email the host a visitor named who is not a registered approver, Cc'd to the
    one designated office admin. Returns 1 if it went out, 0 otherwise.

    A no-op, not a fallback guess, when the feature has not been configured (no
    office admin set) or the configured user has since been deactivated -- there is
    nobody with the standing to act on this request either way, so a message would
    only be a dead end.
    """
    if not submission.requested_host_email:
        return 0
    prefs = await current()
    if not prefs.notify_host_email_on_request or not prefs.office_admin_user_id:
        return 0
    office_admin = await User.get(prefs.office_admin_user_id)
    if not office_admin or not office_admin.is_active:
        return 0

    visitor = first_value(submission.template_snapshot, submission.data, "text") or "A visitor"
    when = _when(submission)
    await email.send_host_visit_notice(
        submission.requested_host_email,
        [office_admin.email],
        visitor,
        when,
        office_admin.full_name,
    )
    return 1
```

- [ ] **Step 4: Extend check-in parity**

In `backend/app/services/notify.py`, replace `announce_checkin`:

```python
async def announce_checkin(submission: FormSubmission) -> int:
    """Email the host this visitor picked, the moment they check in. Returns 1 if a
    message went out, 0 otherwise.

    Only ever the host from `requested_approver_id`: that is the one case with an
    actual mailbox behind it. A template with its own free-text `host` answer
    (see services.visits.host_of) names somebody with no address to send to, so
    that case is a no-op rather than a guess.
    """
    prefs = await current()
    if not prefs.notify_host_on_checkin or not submission.requested_approver_id:
        return 0
    host = await User.get(submission.requested_approver_id)
    if not host or not host.is_active:
        return 0
    visitor = first_value(submission.template_snapshot, submission.data, "text") or "A visitor"
    await email.send_checkin_alert(host.email, host.full_name, visitor)
    return 1
```

with:

```python
async def announce_checkin(submission: FormSubmission) -> int:
    """Email the host this visitor picked, the moment they check in. Returns how many
    messages went out (0, 1, or 2 -- a registered approver and an ad-hoc host email
    are mutually exclusive on one submission, so it is never both at once, but the
    return value stays a count rather than a bool for the same reason `announce_new_request`'s
    does).

    A template with its own free-text `host` answer (see services.visits.host_of)
    names somebody with no address to send to either way, so that case stays a no-op.
    """
    prefs = await current()
    if not prefs.notify_host_on_checkin:
        return 0
    visitor = first_value(submission.template_snapshot, submission.data, "text") or "A visitor"
    sent = 0
    if submission.requested_approver_id:
        host = await User.get(submission.requested_approver_id)
        if host and host.is_active:
            await email.send_checkin_alert(host.email, host.full_name, visitor)
            sent += 1
    if submission.requested_host_email:
        await email.send_checkin_alert(
            submission.requested_host_email, "there", visitor
        )
        sent += 1
    return sent
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && uv run pytest tests/test_api.py::test_unlisted_host_gets_a_notice_cc_to_the_office_admin tests/test_api.py::test_unlisted_host_notice_is_a_noop_with_no_office_admin_configured tests/test_api.py::test_checkin_also_emails_an_ad_hoc_host -v`
Expected: PASS

- [ ] **Step 6: Run the full backend suite**

Run: `cd backend && uv run pytest -q`
Expected: all passing (existing check-in tests must still pass — `announce_checkin`'s
behaviour for a submission with `requested_approver_id` set and no `requested_host_email`
is unchanged).

- [ ] **Step 7: Commit**

```bash
cd backend
git add app/services/notify.py tests/test_api.py
git commit -m "feat: notify.announce_unlisted_host, and check-in parity for ad-hoc hosts"
```

---

### Task 6: `GET /public/portal-options`, and wiring the create routes

**Files:**
- Modify: `backend/app/schemas.py` (new `PortalOptionsOut`)
- Modify: `backend/app/routers/public.py`
- Modify: `backend/app/routers/submissions.py` (staff create route — pass-through only)
- Test: `backend/tests/test_api.py`

- [ ] **Step 1: Write the failing tests**

Add to `backend/tests/test_api.py`:

```python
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


async def test_a_department_admin_cannot_see_an_unlisted_host_submission(
    public, admin, hr, seeded, depts
):
    """An unlisted-host request is unrouted (no department_id), and `_load_for`
    already means that is invisible to an `admin`-role user -- this is existing
    behaviour, proven here against the new path that now produces it."""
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

    denied = await hr.get(f"/submissions/{created.json()['id']}")
    assert denied.status_code == 404

    allowed = await admin.get(f"/submissions/{created.json()['id']}")
    assert allowed.status_code == 200
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/test_api.py -k "portal_options or unlisted_host_email or non_thinkbridge or refuses_an_unlisted or cannot_see_an_unlisted" -v`
Expected: FAIL — `/public/portal-options` is 404, and submitting `requested_host_email`
is either rejected as an unknown extra field's sibling requirement (`department_id`/
`requested_approver_id` are still marked required on `PublicSubmissionIn`) or ignored.

- [ ] **Step 3: Add `PortalOptionsOut`**

In `backend/app/schemas.py`, add near `DepartmentOut`:

```python
class PortalOptionsOut(BaseModel):
    """Small, deliberately separate from GET /public/departments (which returns a
    bare array -- adding a sibling field there would change its shape for every
    caller). Just enough for the portal to decide whether to offer "someone else"
    at all."""

    unlisted_host_enabled: bool
```

- [ ] **Step 4: Loosen `PublicSubmissionIn` and add the new field**

In `backend/app/schemas.py`, replace:

```python
class PublicSubmissionIn(SubmissionIn):
    """Same body, but routing is mandatory -- a request nobody owns cannot be
    approved, and an anonymous caller has no fallback owner."""

    department_id: str
    requested_approver_id: str
```

with:

```python
class PublicSubmissionIn(SubmissionIn):
    """Same body as the staff form, but a visitor must name someone: either a listed
    department + approver (mandatory together), or an unlisted host's email instead.
    routers/public.py enforces which -- see its docstring on why that lives there
    rather than in a validator here (it needs a field-pinned `ValidationFailed`, the
    same shape every other public-form rejection uses, not a generic pydantic error)."""

    department_id: str | None = None
    requested_approver_id: str | None = None
    requested_host_email: EmailStr | None = None
```

`EmailStr` is already imported at the top of `schemas.py`.

- [ ] **Step 5: Add the endpoint and wire `public_submit`**

In `backend/app/routers/public.py`, add the import and the new route. Replace:

```python
from app.schemas import (
    ApproverOut,
    DepartmentOut,
    FileUploadOut,
    FormTemplateOut,
    PhotoLimitOut,
    PublicSubmissionIn,
    PublicSubmissionOut,
    PublicVisitOut,
    VerifyIn,
)
```

with:

```python
from app.schemas import (
    ApproverOut,
    DepartmentOut,
    FileUploadOut,
    FormTemplateOut,
    PhotoLimitOut,
    PortalOptionsOut,
    PublicSubmissionIn,
    PublicSubmissionOut,
    PublicVisitOut,
    VerifyIn,
)
```

Add this route right after `public_approvers` (before `public_photo_limit`):

```python
@router.get("/portal-options", response_model=PortalOptionsOut)
async def public_portal_options():
    """Whether to offer "someone else" on the Host dropdown at all. Showing it with
    no office admin configured to receive it would be a dead end."""
    prefs = await notify.current()
    return PortalOptionsOut(unlisted_host_enabled=prefs.office_admin_user_id is not None)
```

Now replace the top of `public_submit` (the routing + validation section, up to and
including the disposable-email check). The current code:

```python
    department, approver = await routing.resolve_routing(
        payload.department_id, payload.requested_approver_id
    )

    # The same validator the staff route uses. Client-side rules are UX; this decides.
    cleaned, errors = validate_submission(template.fields, payload.data)
    if errors:
        raise ValidationFailed(errors)

    # Everything below reads the *cleaned* email, never payload.data: the lowercasing and
    # trimming happen in the validator, and a check run on the raw body would let
    # " ADA@MAILINATOR.COM " past all three of them.
    found_email = first_field(template.fields, cleaned, "email")
    email_key, visitor_email = found_email or (None, None)

    pressure = await abuse.pressure()
    if pressure == "closed":
        # 503, not 429. The portal is over capacity, which is a fact about the portal; a
        # 429 would be a claim about this caller and it would be false. It also says
        # nothing they could learn from.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The visitor portal is not accepting requests just now. Please call reception.",
        )

    if email_key and visitor_email and reputation.is_disposable(visitor_email):
```

becomes:

```python
    prefs = await notify.current()

    if payload.requested_host_email:
        if payload.department_id or payload.requested_approver_id:
            raise ValidationFailed(
                {
                    "requested_host_email": 'Choose either a listed host or '
                    '"someone else", not both.'
                }
            )
        if not prefs.office_admin_user_id:
            raise ValidationFailed(
                {
                    "requested_host_email": "Requests to someone not on the list are "
                    "not accepted yet. Please choose from the list, or call reception."
                }
            )
        domain = payload.requested_host_email.rpartition("@")[2].lower()
        allowed = {d.lower() for d in prefs.allowed_host_email_domains}
        if domain not in allowed:
            names = " or ".join(prefs.allowed_host_email_domains)
            raise ValidationFailed(
                {"requested_host_email": f"Please use a {names} email address for your host."}
            )
    elif not (payload.department_id and payload.requested_approver_id):
        raise ValidationFailed({"requested_approver_id": "Choose your host."})

    department, approver = await routing.resolve_routing(
        payload.department_id, payload.requested_approver_id
    )

    # The same validator the staff route uses. Client-side rules are UX; this decides.
    cleaned, errors = validate_submission(template.fields, payload.data)
    if errors:
        raise ValidationFailed(errors)

    # Everything below reads the *cleaned* email, never payload.data: the lowercasing and
    # trimming happen in the validator, and a check run on the raw body would let
    # " ADA@MAILINATOR.COM " past all three of them.
    found_email = first_field(template.fields, cleaned, "email")
    email_key, visitor_email = found_email or (None, None)

    pressure = await abuse.pressure()
    if pressure == "closed":
        # 503, not 429. The portal is over capacity, which is a fact about the portal; a
        # 429 would be a claim about this caller and it would be false. It also says
        # nothing they could learn from.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The visitor portal is not accepting requests just now. Please call reception.",
        )

    if email_key and visitor_email and reputation.is_disposable(visitor_email):
```

(everything else in that `if` block and below is untouched).

Next, the `routing.create_submission` call. Replace:

```python
    submission = await routing.create_submission(
        template,
        cleaned,
        payload.files,
        department=department,
        approver=approver,
        submitted_by=None,  # no account behind this one
        # Stamped so the records table still has a "from" column, and so reception
        # can search by it exactly as they do for a staff-entered visit.
        submitted_by_email=visitor_email,
        source="public",
    )
```

with:

```python
    submission = await routing.create_submission(
        template,
        cleaned,
        payload.files,
        department=department,
        approver=approver,
        submitted_by=None,  # no account behind this one
        # Stamped so the records table still has a "from" column, and so reception
        # can search by it exactly as they do for a staff-entered visit.
        submitted_by_email=visitor_email,
        source="public",
        requested_host_email=payload.requested_host_email,
    )
```

Finally, the notification fan-out. Replace:

```python
    else:
        prefs = await notify.current()
        if visitor_email and prefs.notify_visitor_on_request:
            await email.send_acknowledgement(
                visitor_email,
                first_value(template.fields, cleaned, "text") or "",
                template.name,
                visits.reference(submission),
                when=visits.display_date(submission.scheduled_at),
            )
        # The approvers' nudge. Both create routes call this, so the staff form and the
        # portal cannot drift on who hears about a new request.
        await notify.announce_new_request(submission)
```

with:

```python
    else:
        if visitor_email and prefs.notify_visitor_on_request:
            await email.send_acknowledgement(
                visitor_email,
                first_value(template.fields, cleaned, "text") or "",
                template.name,
                visits.reference(submission),
                when=visits.display_date(submission.scheduled_at),
            )
        # The approvers' nudge. Both create routes call this, so the staff form and the
        # portal cannot drift on who hears about a new request.
        await notify.announce_new_request(submission)
        await notify.announce_unlisted_host(submission)
```

(`prefs` was already fetched once, earlier in the function, for the host-email check
above -- this removes the second `notify.current()` call that used to live here).

- [ ] **Step 6: Wire the staff create route the same way**

In `backend/app/routers/submissions.py`, find the staff `create_submission` route (the
one at `@router.post("", ...)`) and its call to `await notify.announce_new_request(submission)`
right after the acknowledgement email. Add one line after it:

```python
    await notify.announce_new_request(submission)
    await notify.announce_unlisted_host(submission)
    return _out(submission)
```

(The staff `SubmissionIn` schema has no `requested_host_email` field, so
`submission.requested_host_email` is always `None` on this path and
`announce_unlisted_host` no-ops immediately — this is future-proofing for parity, not
something this plan's frontend touches.)

- [ ] **Step 7: Run tests to verify they pass**

Run: `cd backend && uv run pytest tests/test_api.py -k "portal_options or unlisted_host_email or non_thinkbridge or refuses_an_unlisted or cannot_see_an_unlisted" -v`
Expected: PASS

- [ ] **Step 8: Run the full backend suite**

Run: `cd backend && uv run pytest -q`
Expected: all passing. Pay particular attention to any existing test that POSTs to
`/public/submissions` without `requested_host_email` — they must still require
`department_id`/`requested_approver_id` together (the `elif` branch preserves that).

- [ ] **Step 9: Commit**

```bash
cd backend
git add app/schemas.py app/routers/public.py app/routers/submissions.py tests/test_api.py
git commit -m "feat: public portal accepts an unlisted host by email"
```

---

### Task 7: Frontend types and API calls

**Files:**
- Modify: `frontend/lib/types.ts`
- Modify: `frontend/lib/api.ts`

- [ ] **Step 1: Update `NotificationSettings`**

In `frontend/lib/types.ts`, replace:

```typescript
export type NotificationSettings = {
  notify_visitor_on_request: boolean;
  notify_visitor_on_decision: boolean;
  notify_department_admins: boolean;
  notify_super_admins: boolean;
  notify_host_on_checkin: boolean;
  updated_at: string;
  updated_by_email: string | null;
  /** False when no mail provider key is set: the toggles are live, but nothing leaves
   * the server. The screen says so rather than letting someone flip five switches
   * and wonder why no mail arrived. */
  email_configured: boolean;
};
```

with:

```typescript
export type NotificationSettings = {
  notify_visitor_on_request: boolean;
  notify_visitor_on_decision: boolean;
  notify_department_admins: boolean;
  notify_super_admins: boolean;
  notify_host_on_checkin: boolean;
  notify_host_email_on_request: boolean;
  office_admin_user_id: string | null;
  allowed_host_email_domains: string[];
  updated_at: string;
  updated_by_email: string | null;
  /** False when no mail provider key is set: the toggles are live, but nothing leaves
   * the server. The screen says so rather than letting someone flip five switches
   * and wonder why no mail arrived. */
  email_configured: boolean;
};

/** Mirrors `PortalOptionsOut` in backend/app/schemas.py. */
export type PortalOptions = {
  unlisted_host_enabled: boolean;
};
```

- [ ] **Step 2: Add the API calls**

In `frontend/lib/api.ts`, add `PortalOptions` to the type-only import block at the top
(alongside the existing `NotificationSettings`):

```typescript
import type {
  AbusePolicy,
  CalendarEntry,
  Department,
  FieldDef,
  FormTemplate,
  NotificationSettings,
  Page,
  PhotoPolicy,
  PortalOptions,
  PublicVisit,
  SiteSettings,
  Submission,
  SubmissionRow,
  User,
  Visit,
  VisitorReport,
} from "./types";
```

In `publicApi`, replace:

```typescript
export const publicApi = {
  form: () => request<FormTemplate>("/public/form"),
  departments: () => request<Department[]>("/public/departments"),
  /** Just the size cap, so the browser knows what to compress to before uploading.
   * Deliberately not the whole policy -- the retention window is not the portal's
   * business. */
  photoLimit: () => request<{ max_photo_kb: number }>("/public/photo-limit"),
  submit: (payload: {
    template_id: string;
    department_id: string;
    requested_approver_id: string;
    data: Record<string, unknown>;
    files: unknown[];
  }) =>
    request<{ id: string; reference: string; message: string }>("/public/submissions", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
```

with:

```typescript
export const publicApi = {
  form: () => request<FormTemplate>("/public/form"),
  departments: () => request<Department[]>("/public/departments"),
  /** Whether the Host dropdown should offer "someone else" at all -- false until a
   * super admin has set an office admin in Settings. */
  portalOptions: () => request<PortalOptions>("/public/portal-options"),
  /** Just the size cap, so the browser knows what to compress to before uploading.
   * Deliberately not the whole policy -- the retention window is not the portal's
   * business. */
  photoLimit: () => request<{ max_photo_kb: number }>("/public/photo-limit"),
  submit: (payload: {
    template_id: string;
    department_id?: string | null;
    requested_approver_id?: string | null;
    requested_host_email?: string | null;
    data: Record<string, unknown>;
    files: unknown[];
  }) =>
    request<{ id: string; reference: string; message: string }>("/public/submissions", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
```

- [ ] **Step 3: Commit**

```bash
cd frontend
git add lib/types.ts lib/api.ts
git commit -m "feat: frontend types/API for unlisted-host requests"
```

(No test step: this repo has no frontend unit test suite — see the spec's Testing
section. Task 9 verifies this wiring end-to-end via the `run` skill.)

---

### Task 8: Request page — "Someone else" option

**Files:**
- Modify: `frontend/app/(public)/request/page.tsx`

- [ ] **Step 1: Fetch portal options and add local state**

In `frontend/app/(public)/request/page.tsx`, add the query alongside the existing
`departments` query. Replace:

```typescript
  const { data: departments } = useQuery<Department[]>({
    queryKey: ["public-departments"],
    queryFn: publicApi.departments,
  });
```

with:

```typescript
  const { data: departments } = useQuery<Department[]>({
    queryKey: ["public-departments"],
    queryFn: publicApi.departments,
  });

  const { data: portalOptions } = useQuery<PortalOptions>({
    queryKey: ["public-portal-options"],
    queryFn: publicApi.portalOptions,
  });

  // "other" is a sentinel the real ids can never collide with: department/approver
  // ids are Mongo ObjectId strings, and "other" is not hex.
  const [hostEmail, setHostEmail] = useState("");
  const [hostEmailError, setHostEmailError] = useState<string | null>(null);
```

Add `PortalOptions` to the type-only import at the top of the file:

```typescript
import type { Department, FormTemplate, PortalOptions } from "@/lib/types";
```

- [ ] **Step 2: Validate and submit the ad-hoc path**

Replace the routing-check block inside `onSubmit`:

```typescript
    if (!departmentId || !approverId) {
      // Both places, deliberately. The form is long enough that an alert at the top
      // is off-screen when the Host select is the thing that failed -- which reads as
      // the Send button doing nothing at all.
      setHostError("Choose your host.");
      setFormError("Choose your host first.");
      hostSelect.current?.focus();
      hostSelect.current?.scrollIntoView({ block: "center", behavior: "smooth" });
      return;
    }
    try {
      const created = await publicApi.submit({
        template_id: template.id,
        department_id: departmentId,
        requested_approver_id: approverId,
        data,
        files: [],
      });
      setDone(created);
    } catch (submitError) {
```

with:

```typescript
    const isOther = host === "other";
    if (!isOther && (!departmentId || !approverId)) {
      // Both places, deliberately. The form is long enough that an alert at the top
      // is off-screen when the Host select is the thing that failed -- which reads as
      // the Send button doing nothing at all.
      setHostError("Choose your host.");
      setFormError("Choose your host first.");
      hostSelect.current?.focus();
      hostSelect.current?.scrollIntoView({ block: "center", behavior: "smooth" });
      return;
    }
    if (isOther && !hostEmail.trim()) {
      setHostEmailError("Enter their email address.");
      setFormError("Enter their email address.");
      return;
    }
    try {
      const created = await publicApi.submit(
        isOther
          ? { template_id: template.id, requested_host_email: hostEmail.trim(), data, files: [] }
          : {
              template_id: template.id,
              department_id: departmentId,
              requested_approver_id: approverId,
              data,
              files: [],
            },
      );
      setDone(created);
    } catch (submitError) {
```

The existing `catch` block already pins server field errors onto `methods` via
`FieldErrors` for template fields — `requested_host_email` is not a template field, so
add one more branch. Replace:

```typescript
    } catch (submitError) {
      if (submitError instanceof FieldErrors) {
        for (const [key, message] of Object.entries(submitError.errors)) {
          methods.setError(key as never, { type: "server", message });
        }
        setFormError("Please correct the highlighted fields.");
      } else {
```

with:

```typescript
    } catch (submitError) {
      if (submitError instanceof FieldErrors) {
        for (const [key, message] of Object.entries(submitError.errors)) {
          if (key === "requested_host_email") {
            setHostEmailError(message);
          } else {
            methods.setError(key as never, { type: "server", message });
          }
        }
        setFormError("Please correct the highlighted fields.");
      } else {
```

- [ ] **Step 3: Render the option and the email field**

Replace the `hostSection` block:

```typescript
  const hostSection = (
    <fieldset className="rounded-xl border border-line bg-lavender/40 p-6">
      <Label htmlFor="host">
        Host<span className="ml-1 text-rose-600">*</span>
      </Label>
      <Select
        id="host"
        ref={hostSelect}
        className="mt-1.5"
        invalid={!!hostError}
        value={host}
        onChange={(event) => {
          setHost(event.target.value);
          setHostError(null);
        }}
      >
        <option value="">Select the person you are visiting</option>
        {(departments ?? []).flatMap((department) =>
          department.approvers.map((approver) => (
            <option key={approver.id} value={`${department.id}:${approver.id}`}>
              {department.name} — {approver.full_name}
            </option>
          )),
        )}
      </Select>
      <FieldError>{hostError}</FieldError>
      <p className="mt-1.5 text-sm text-ink-soft">
        {departments?.length === 0
          ? "Nobody is accepting requests online right now. Please call reception."
          : "Your request goes to their department. Anyone there can approve it, so your visit is not held up if your host is away."}
      </p>
    </fieldset>
  );
```

with:

```typescript
  const hostSection = (
    <fieldset className="rounded-xl border border-line bg-lavender/40 p-6">
      <Label htmlFor="host">
        Host<span className="ml-1 text-rose-600">*</span>
      </Label>
      <Select
        id="host"
        ref={hostSelect}
        className="mt-1.5"
        invalid={!!hostError}
        value={host}
        onChange={(event) => {
          setHost(event.target.value);
          setHostError(null);
          setHostEmailError(null);
        }}
      >
        <option value="">Select the person you are visiting</option>
        {(departments ?? []).flatMap((department) =>
          department.approvers.map((approver) => (
            <option key={approver.id} value={`${department.id}:${approver.id}`}>
              {department.name} — {approver.full_name}
            </option>
          )),
        )}
        {portalOptions?.unlisted_host_enabled && (
          <option value="other">Someone else — not listed</option>
        )}
      </Select>
      <FieldError>{hostError}</FieldError>

      {host === "other" ? (
        <div className="mt-3">
          <Label htmlFor="host-email">Their work email</Label>
          <Input
            id="host-email"
            type="email"
            className="mt-1.5"
            placeholder="name@thinkbridge.in"
            invalid={!!hostEmailError}
            value={hostEmail}
            onChange={(event) => {
              setHostEmail(event.target.value);
              setHostEmailError(null);
            }}
          />
          <FieldError>{hostEmailError}</FieldError>
          <p className="mt-1.5 text-sm text-ink-soft">
            We&apos;ll email them directly, with a copy to the office admin, to get your
            visit approved. Use their thinkbridge.in or thinkbridge.com address.
          </p>
        </div>
      ) : (
        <p className="mt-1.5 text-sm text-ink-soft">
          {departments?.length === 0
            ? "Nobody is accepting requests online right now. Please call reception."
            : "Your request goes to their department. Anyone there can approve it, so your visit is not held up if your host is away."}
        </p>
      )}
    </fieldset>
  );
```

`Input` is not yet imported in this file. Replace the existing import:

```typescript
import { Alert, FieldError, Label, Select, Spinner } from "@/components/ui";
```

with:

```typescript
import { Alert, FieldError, Input, Label, Select, Spinner } from "@/components/ui";
```

- [ ] **Step 4: Manual verification**

Use the `run` skill to start the dev servers, then:
1. As a super admin, go to Settings and confirm "Someone else" does *not* appear on
   `/request` yet (office admin not configured).
2. Set an office admin in Settings (Task 9 must be done first for this — if doing
   these tasks in order, come back to this check after Task 9).
3. Reload `/request`; confirm "Someone else — not listed" appears, selecting it swaps in
   the email field, and submitting with a non-thinkbridge address shows the server's
   rejection message pinned under that field.
4. Submit with a valid `name@thinkbridge.in` address and confirm the request succeeds
   (reference screen shown).

- [ ] **Step 5: Commit**

```bash
cd frontend
git add app/\(public\)/request/page.tsx
git commit -m "feat: unlisted-host option on the visitor request form"
```

---

### Task 9: Settings page — office admin, allowed domains, and the new toggle

**Files:**
- Modify: `frontend/app/(app)/settings/page.tsx`

- [ ] **Step 1: Add the toggle row**

In `frontend/app/(app)/settings/page.tsx`, add one entry to the `TOGGLES` array, right
after the `notify_host_on_checkin` entry:

```typescript
  {
    key: "notify_host_on_checkin",
    to: "host",
    title: "Their visitor has arrived",
    body: "Sent the moment the visitor checks in at reception, to whoever they said they were visiting. Only sends when a host was picked on the form.",
  },
  {
    key: "notify_host_email_on_request",
    to: "host",
    title: "An unlisted host, by email",
    body: "Sent when a visitor names someone who isn't in the approver list, Cc'd to the office admin below. Requires an office admin to be set.",
  },
];
```

(this replaces the closing `];` of the array — the new object goes before it, and the
`ToggleCard rows={TOGGLES.filter((toggle) => toggle.to === "host")}` further down already
picks this row up with no change, since it shares `to: "host"` with the check-in toggle).

- [ ] **Step 2: Add the office-admin and domains controls**

In `frontend/app/(app)/settings/page.tsx`, find `EmailSection` and add a new card after
the three existing `ToggleCard`s and before `<LastChanged ...>`. Replace:

```typescript
          <ToggleCard
            heading="To the host, when their visitor checks in"
            rows={TOGGLES.filter((toggle) => toggle.to === "host")}
            data={data}
            canEdit={canEdit}
            pending={update.isPending}
            onToggle={(key, on) => update.mutate({ [key]: on })}
          />
          <LastChanged by={data.updated_by_email} at={data.updated_at} />
        </>
      )}
    </Section>
  );
}
```

with:

```typescript
          <ToggleCard
            heading="To the host, when their visitor checks in"
            rows={TOGGLES.filter((toggle) => toggle.to === "host")}
            data={data}
            canEdit={canEdit}
            pending={update.isPending}
            onToggle={(key, on) => update.mutate({ [key]: on })}
          />
          <OfficeAdminCard data={data} canEdit={canEdit} />
          <LastChanged by={data.updated_by_email} at={data.updated_at} />
        </>
      )}
    </Section>
  );
}

/** Who gets Cc'd on an unlisted-host notice, and which email domains a visitor may
 * name. Its own card, not another row in ToggleCard: these are not on/off switches. */
function OfficeAdminCard({ data, canEdit }: { data: NotificationSettings; canEdit: boolean }) {
  const queryClient = useQueryClient();
  const [failure, setFailure] = useState<string | null>(null);
  const [domains, setDomains] = useState(data.allowed_host_email_domains.join(", "));

  const { data: users } = useQuery<User[]>({ queryKey: ["users"], queryFn: api.listUsers });
  const superAdmins = (users ?? []).filter((u) => u.role === "super_admin" && u.is_active);

  const update = useMutation({
    mutationFn: (changes: Partial<NotificationSettings>) => api.updateNotificationSettings(changes),
    onSuccess: (fresh) => {
      setFailure(null);
      queryClient.setQueryData(["notification-settings"], fresh);
    },
    onError: (mutationError) =>
      setFailure(mutationError instanceof Error ? mutationError.message : "Could not save"),
  });

  const parsedDomains = domains
    .split(",")
    .map((d) => d.trim())
    .filter(Boolean);
  const domainsChanged =
    JSON.stringify([...parsedDomains].sort()) !==
    JSON.stringify([...data.allowed_host_email_domains].sort());

  return (
    <Card className="space-y-5">
      <p className="text-xs font-bold uppercase tracking-wider text-ink-soft">
        Unlisted-host requests
      </p>
      <Field
        label="Office admin"
        hint="Cc'd on every email sent to a host who isn't in the approver list. Must be a
          super admin -- only a super admin can see or approve a request with no
          department attached, which is what an unlisted-host request is. Unset means
          the portal won't offer this option to visitors at all."
      >
        <select
          className="h-11 w-full max-w-sm rounded-lg border border-line px-3 text-ink disabled:bg-lavender disabled:text-ink-soft sm:max-w-sm"
          value={data.office_admin_user_id ?? ""}
          disabled={!canEdit || update.isPending}
          onChange={(event) =>
            update.mutate({ office_admin_user_id: event.target.value || null })
          }
        >
          <option value="">Not set</option>
          {superAdmins.map((admin) => (
            <option key={admin.id} value={admin.id}>
              {admin.full_name} ({admin.email})
            </option>
          ))}
        </select>
      </Field>

      <Field
        label="Allowed host email domains"
        hint="Comma-separated. A visitor naming an unlisted host must use an address on
          one of these domains."
      >
        <span className="flex flex-wrap items-center gap-3">
          <Input
            className="sm:max-w-lg"
            value={domains}
            disabled={!canEdit || update.isPending}
            onChange={(event) => setDomains(event.target.value)}
          />
          {canEdit && (
            <Button
              type="button"
              disabled={!domainsChanged || !parsedDomains.length || update.isPending}
              onClick={() => update.mutate({ allowed_host_email_domains: parsedDomains })}
            >
              {update.isPending ? "Saving..." : "Save"}
            </Button>
          )}
        </span>
      </Field>

      {failure && <Alert>{failure}</Alert>}
    </Card>
  );
}
```

- [ ] **Step 3: Add the missing import**

`Card`, `Input`, `Button` (from `@/components/ui`) and `api` (from `@/lib/api`) are
already imported in this file and need no change. Only the type import needs `User`
added. Replace:

```typescript
import type { AbusePolicy, NotificationSettings, PhotoPolicy, SiteSettings } from "@/lib/types";
```

with:

```typescript
import type { AbusePolicy, NotificationSettings, PhotoPolicy, SiteSettings, User } from "@/lib/types";
```

(`api.listUsers` is the existing call used elsewhere in the app, see `frontend/lib/api.ts:97`.)

- [ ] **Step 4: Manual verification**

Use the `run` skill to start the dev servers, sign in as the seeded super admin, go to
Settings:
1. Confirm the new toggle row appears under "To the host, when their visitor checks in".
2. Confirm the "Office admin" dropdown lists only super admins, pick one, confirm it
   saves (no explicit Save button — it's a `<select>` that mutates on change, matching
   the existing toggle pattern).
3. Edit the domains field, confirm the Save button enables only when changed and the
   list is non-empty, save, and confirm `LastChanged` updates.
4. Go back to `/request` and confirm "Someone else — not listed" now appears (this
   closes the loop from Task 8, Step 4).

- [ ] **Step 5: Commit**

```bash
cd frontend
git add app/\(app\)/settings/page.tsx
git commit -m "feat: office admin and allowed-domains controls in Settings"
```

---

## Summary of files touched

Backend: `app/models.py`, `app/schemas.py`, `app/services/routing.py`,
`app/services/email.py`, `app/services/notify.py`, `app/routers/public.py`,
`app/routers/submissions.py`, `app/routers/notifications.py`,
`tests/test_api.py`, `tests/test_email.py`.

Frontend: `lib/types.ts`, `lib/api.ts`, `app/(public)/request/page.tsx`,
`app/(app)/settings/page.tsx`.

No new files, no new collections, no new dependencies.
