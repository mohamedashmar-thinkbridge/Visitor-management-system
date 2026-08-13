# Unlisted-host visitor requests

Status: approved for planning
Date: 2026-08-13
Sub-project 1 of 2 (sub-project 2: Microsoft Teams notifications, designed separately)

## Problem

The visitor portal's Host dropdown only offers people who are already registered
department admins (`routing.approvers_for`). A visitor whose actual host is not one of
those people — a new hire, someone in a department with no admin account yet, anyone
not entered as an approver — has no way to name them and gets no request routed to
that person at all.

## What this is not

This does not add a way for the named host to click Approve/Reject without logging in.
The system's only approval action stays exactly as it is: a signed-in admin, in the
dashboard. What changes is that the *named person* now gets an email saying a visitor
asked for them, so they can tell the person who does have dashboard access ("yes,
let them in") instead of that request going nowhere.

## Why this needs no new authorization code

Two things already true in this codebase make the access model fall out for free:

- A submission can already be created with no department and no approver
  (`department_id: null`) — the staff form already supports this today, for a walk-in
  nobody has routed yet.
- `_load_for` (`backend/app/routers/submissions.py`) already means a submission with
  `department_id = None` is invisible to `admin`-role users (`None not in
  user.departments` is true, so they 404) and visible only to `super_admin`. This is
  existing, tested behaviour, not something this feature adds.

So: an unlisted-host request is simply an *unrouted* submission, and the existing
department gate already means only a super admin can see or act on it. Making the
designated "office admin" a super admin is therefore sufficient — no new role, no new
permission check, no new dashboard visibility rule.

## Data model changes

`backend/app/models.py`

- `FormSubmission.requested_host_email: str | None = None` — the address the visitor
  typed, set only when they picked "someone else" instead of a listed approver.
- `NotificationSettings` gains three fields:
  - `office_admin_user_id: str | None = None` — the one user Cc'd on every unlisted-host
    notice. Feature is considered "not configured" when this is `None`.
  - `allowed_host_email_domains: list[str] = ["thinkbridge.in", "thinkbridge.com"]` —
    editable allow-list, same shape and editing pattern as
    `AbusePolicy.blocked_email_domains_extra`.
  - `notify_host_email_on_request: bool = True` — a sixth switchable toggle, alongside
    the existing five on the Settings > Emails screen.

No new collection. This is three fields on a document that already exists.

## Backend flow

### `GET /public/...` — advertising whether the option exists

The portal must know whether to show "someone else" at all — showing it with nowhere
for the request to go is a dead end. Add a small dedicated endpoint:

`GET /public/portal-options` → `{"unlisted_host_enabled": bool}`, true iff
`office_admin_user_id` is set. Deliberately not folded into the existing
`GET /public/departments` list response (that endpoint returns a bare array; adding a
sibling field would change its shape for every caller). This is the only new read
route.

### `POST /public/submissions`

`PublicSubmissionIn` gains `requested_host_email: str | None = None`. In
`routers/public.py::public_submit`, when it is present:

1. Reject (400, field-level `ValidationFailed` on `requested_host_email`, same pattern
   as the existing disposable-domain check) if `office_admin_user_id` is not configured
   — server does not trust the client to have hidden the option correctly.
2. Reject (same shape) if the address's domain is not in `allowed_host_email_domains`
   (case-insensitive suffix match on the part after `@`).
3. `payload.department_id` / `payload.requested_approver_id` are expected to be absent
   for this path (the frontend does not send them when "someone else" is chosen).
   `routing.resolve_routing(None, None)` already returns `(None, None)` for that case —
   no change needed there.
4. `routing.create_submission` gains a `requested_host_email: str | None = None` keyword
   argument, stored straight onto the new `FormSubmission` field.

No new abuse-control code: the visitor-side per-address quota and the global hourly
ceiling (`services/abuse.py`) already bound how many of these can be created, and
`email.send`'s existing per-recipient hourly cap already bounds how much mail one
address — including the office admin, Cc'd repeatedly — receives. Both are reused
unchanged.

### Notification

`services/notify.py` gains `announce_unlisted_host(submission) -> int`, called
alongside `announce_new_request` from both create routes (`routers/public.py`,
`routers/submissions.py`) whenever `submission.requested_host_email` is set. It:

1. No-ops if `notify_host_email_on_request` is off, or `office_admin_user_id` is unset,
   or the referenced user no longer exists/is inactive.
2. Loads that user's `full_name` and calls a new
   `email.send_host_visit_notice(to, cc, visitor_name, when, office_admin_name)`.

### Email

`services/email.py`:

- `send()` (and `_message`, `_via_resend`, `_via_smtp`) gain an optional `cc:
  list[str] | None` parameter — a `Cc` header for SMTP, a `cc` array for Resend's
  payload. This is the only change to the shared transport.
- New `send_host_visit_notice(to: str, cc: list[str], visitor_name: str, when: str |
  None, office_admin_name: str) -> bool`. Subject: `_subject("New Visit Request", when)`
  — same shape as every other email. Body, professional and short, no dashes:

  > Hello,
  >
  > **{visitor_name}** has asked to visit you{, expected {when}}. If this is
  > expected, please reply to confirm so it can be approved, or contact **{office
  > admin name}** directly.

  No "Review the request" button — the recipient has no login, and a button that
  dead-ends at a sign-in page is worse than no button.

### Check-in parity (small addition, approved during design)

`services/visits.py::host_of` and `notify.announce_checkin` currently only email a
real `requested_approver_id`. Extend `announce_checkin` to also fire
`send_checkin_alert` at `submission.requested_host_email` when set (still gated by the
existing `notify_host_on_checkin` toggle) — same event, same toggle, one more possible
recipient.

## Frontend changes

`frontend/app/(public)/request/page.tsx`:

- Fetch `GET /public/portal-options` alongside departments.
- Host `<Select>` gets one more `<option value="other">Someone else — not listed</option>`,
  rendered only when `unlisted_host_enabled` is true.
- Selecting it swaps the department/approver dropdown for a single email `<Input>`
  ("Their work email", placeholder `name@thinkbridge.in`), with the same
  inline-error pattern the rest of the form uses. The client checks the typed domain
  against a hardcoded `["thinkbridge.in", "thinkbridge.com"]` for fast feedback only —
  the server's copy of `allowed_host_email_domains` (editable in Settings) is what
  actually decides, so a client-side pass never guarantees server-side acceptance.
- `onSubmit` sends `requested_host_email` and omits `department_id`/`requested_approver_id`
  when this path is chosen.

`frontend/app/(app)/settings/page.tsx` (Emails section):

- New sixth row in the existing `TOGGLES` array/`ToggleCard` for
  `notify_host_email_on_request`, category `"host"`.
- New small control: a `<Select>` of active super admins (fetched from the existing
  users list, filtered client-side to `role === "super_admin"`) bound to
  `office_admin_user_id`, plus a text input for the comma-separated
  `allowed_host_email_domains`, following the exact `Field` + single-Save-button pattern
  already used for `AbuseForm`'s "Also block these domains".

## Testing

- Backend: domain-allow-list acceptance/rejection, rejection when no office admin is
  configured, unrouted submission created with `requested_host_email` set and
  `department_id` null, `_load_for` 404 for an `admin`-role user against it (already
  covered by existing tests — add one asserting it holds for this new path too),
  `announce_unlisted_host` respecting its toggle, the new `cc` header/field reaching
  the captured payload in both the Resend and SMTP send paths.
- Frontend: manual check via the `run` flow (portal renders "someone else", email
  input appears/validates, submission succeeds) — no existing frontend test suite to
  extend.

## Out of scope (explicitly deferred)

- Any unauthenticated approve/reject action for the named host themselves.
- Per-department office admins (this is one, site-wide designee).
- Parsing the host's email *reply* — confirmation happens over ordinary email, outside
  the system, exactly as described in the requirements conversation.
