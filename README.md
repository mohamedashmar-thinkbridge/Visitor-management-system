# Dynamic Visitor & Form Management Platform

A form-and-approval engine, not a hardcoded visitor app. A visitor requests their
own visit from a public portal; the department they picked approves it; approval
issues a printable badge; reception scans that badge to check them in and out.
Adding an Interview, Vendor or Contractor form is data entry, not development.

- `backend/` — FastAPI + Beanie + MongoDB
- `frontend/` — Next.js (App Router) + Tailwind + React Hook Form + TanStack Query
- `docs/MANUAL-TESTING.md` — step-by-step manual test script, credentials and role matrix
- `docs/DEPLOYMENT-AZURE.md` — Azure App Service, two containers in one plan
- `plan1.md` — the original specification

## Roles

| Role | Sees | Does |
| --- | --- | --- |
| _visitor_ (no account) | the public portal | requests a visit, picks a department and a person |
| `receptionist` | their own submissions, **every** department's calendar and overstays | registers walk-ins, scans badges in and out, extends visits |
| `admin` (department admin) | only their departments' requests, calendar, overstays and audit | approves or rejects requests for those departments |
| `super_admin` | everything, including the audit across all departments | creates departments, users and forms; assigns department admins |

A department admin is scoped by `User.departments`. It fails closed: an admin with
no department assigned sees nothing until a super admin assigns one, and both the
Users and Departments screens flag that state in amber.

**Any** admin of a department can act on its requests. The visitor names a person
when they request, and that name is recorded and shown, but it routes rather than
locks — otherwise a request stalls whenever one person is on leave. Who actually
decided is on the record and in the audit log.

## The three design decisions worth knowing

**1. Submissions carry their own field definitions.** Every submission stores a
snapshot of the fields it was captured with (`FormSubmission.template_snapshot`).
Editing a published form can never change or corrupt a historical submission, and
the snapshot doubles as a record of exactly what the visitor was shown. This is why
template versioning is not needed.

**2. The badge QR is a signed URL, not an id.** It encodes
`<PUBLIC_APP_URL>/checkin?code=<submission_id>.<hmac>`, signed with `JWT_SECRET`.
Being a URL means any phone camera app opens the reception screen directly, so no
QR-decoding library ships in the browser bundle. Being signed means a guessed
ObjectId does not get anyone through the door. Rotating `JWT_SECRET` invalidates
every badge already issued.

The badge print itself carries the company lockup, the photo, a navy **VISITOR** pill,
the name, when they are expected, their company and purpose, the QR, and the short ID
in large bold type. The pill is the point of a visitor badge — what somebody *is*, read
from across a room before a name is legible — which is why it gets a solid block. It
deliberately carries **no** email, phone or host: a lanyard is worn through every room
in the building, and reception has all of that on screen behind a login. See
`badge.detail_rows`.

**3. One helper owns who can see what.** `auth.department_filter(user)` returns the
Mongo conditions for a user's visibility, and every list, lookup and approval goes
through it. Scoping rules that live in each route are scoping rules a new route
forgets. There are exactly two documented exceptions, both in comments at the site:
the badge-scan routes (holding a signed badge is the authorisation) and the
receptionist's calendar and overstay list (one desk staffs every department's door).

## The visit lifecycle

```
visitor picks a host on the portal ─┐
receptionist registers a walk-in    ┴→ pending, routed to the host's department
          → visitor emailed their reference code; department's approvers emailed
          → any admin of that department approves (and sets time allowed on site)
          → visitor emailed the badge as a PDF, with the approver's name and note
          → reception scans the QR ─┐
          → or the visitor types    ┴→ checked in, clock starts
            their code on the portal
          → checked out, from either side ─┐
          → time runs out ─────────────────┴→ reception alerted: extend, or check out
          → still on site at SITE_CLOSE_TIME → stamped out automatically
```

**Single or multiple entry** is the visitor's own answer on the form. A single-entry
badge is good once, for the minutes the approver allowed — a second scan is refused,
because a repeat scan is otherwise indistinguishable from a badge being passed around.
A multiple-entry badge has no minute budget: check in and out as often as needed until
the site closes, and the badge prints `MULTIPLE ENTRY` so reception can see that at the
door. The record keeps the first arrival and the latest exit, so it reads as one span
on site; every individual leg is in the audit log.

Nobody is left on site overnight either way. `visits.close_out_the_day` stamps out
anyone still checked in past `SITE_CLOSE_TIME`, using the closing instant of the
visitor's *own* day rather than the moment the sweep runs — so the record says when
they should have left however late it fires. It rides on `GET /submissions/overdue`,
which every signed-in client already polls once a minute; that is why there is no
scheduler in the stack, and it is the first thing to replace if the register has to be
closed on the hour with nobody logged in.

`POST /submissions/verify` and the check-in routes are the one place the visibility
rule is relaxed: whoever is on the desk has to be able to stamp in a visitor
somebody else registered. Holding the signed badge is the authorisation, and the
response is a narrow visit view — identity and state, never the full set of form
answers.

## The visitor audit

`/audit` is the log and the numbers over it, for approvers only — a super admin across
every department, a department admin across theirs. Pick a month, pick any window, or
click a bar in the trend to drill into one day. Filter by status, outcome, source,
department or visitor, then open any row for the full record.

Two things keep it honest:

- the stat tiles and the paginated log below them are the same filter object, sent to
  `GET /reports/visitors` and `GET /submissions`, and both build their Mongo conditions
  with the same function in
  [`backend/app/services/reporting.py`](backend/app/services/reporting.py). A number you
  cannot click through to a matching set of rows is a bug, and there is a test that says
  so;
- an unrecognised filter value is a 422, not an ignored filter. Silently widening to
  "everything in the window" while wearing a narrower label is the failure mode an audit
  screen can least afford.

A receptionist has no audit screen. Their visibility scope is their own submissions, so
the dashboard would count those under a heading that says "visitors".

The whole report is one projected read of the window — eight fields per row, no
`template_snapshot`, no answers — and every figure falls out of it in Python. Windows
are capped at 366 days and 20,000 rows; past that the response says `truncated` and the
screen says the totals are a floor.

## The public portal

`/` and `/request` need no session. The whole unauthenticated surface lives in one
file, [`backend/app/routers/public.py`](backend/app/routers/public.py), kept together
so it can be audited in one glance. Four things keep it safe:

- writes are rate limited per IP (`PUBLIC_REQUEST_RATE`, `PUBLIC_UPLOAD_RATE`,
  `PUBLIC_CODE_RATE`);
- every response is narrow — approvers are names only, a submitted request returns a
  reference rather than the record, and the visit views carry no email, phone, photo
  or form answers;
- the (department, approver) pair is validated server-side, so a hand-rolled body
  cannot route a request to people who are not allowed to see it;
- a visitor's reference code only resolves against visits scheduled **today**, so
  guessing is confined to a handful of records rather than the whole collection.

A host is only offered when their department is active **and** they are an active
admin of it. A department nobody can approve for would park requests in an unread
queue.

The portal is also where a visitor arrives: `GET /public/today` is the day's board,
and three POST routes let somebody who has their reference check themselves in and out
without queueing at the desk. Both paths — badge scan and typed code — go through the
same transitions in [`backend/app/services/visits.py`](backend/app/services/visits.py),
so "one badge, one entry" holds whichever gets there first.

Which form the portal renders is a flag on the template (`is_public`), so a super
admin repoints it from the form builder rather than through a deploy. Setting the
flag on one form clears it on the others — "the visitor form" has to be unambiguous.

## Run it

Backend:

```bash
cd backend
uv sync                        # Python 3.12
cp .env.example .env           # then fill in MONGO_URI and JWT_SECRET
uv run python -m app.seed      # super admin + HR/ISMS/SDLC + the public form
uv run uvicorn app.main:app --reload
```

API docs at http://localhost:8000/docs.

Frontend:

```bash
cd frontend
npm install
npm run dev                    # http://localhost:3000
```

`/` is the visitor portal. Staff sign in at `/login` with the `SEED_ADMIN_EMAIL` /
`SEED_ADMIN_PASSWORD` from `backend/.env`.

`app.seed` is idempotent and doubles as the upgrade path from the two-role model: it
promotes the original seeded admin to `super_admin`, creates the starter
departments, and flags `visitor-registration` as the public form. Any other
pre-existing `admin` stays an `admin` and is now department-scoped — assign them a
department on the Users screen or their queue stays empty.

**First run, in order:** seed → sign in as the super admin → create at least one
department admin and tick a department for them. Until a department has an admin,
the portal offers nothing and `GET /public/departments` returns `[]`.

### Configuration that matters

Two kinds, and the split is the point: an environment variable is something the
deployment owns, and everything else belongs to a super admin on the **Settings** screen
where it changes without a redeploy.

**Environment — secrets, and what the app needs before it can read the database:**

| Setting | Effect if unset |
| --- | --- |
| `MONGO_URI` | required — defaults to `mongodb://localhost:27017` |
| `JWT_SECRET` | required in production; the default is insecure |
| `AZURE_STORAGE_CONNECTION_STRING` | files fall back to `backend/.local-blob/` on disk (dev only) |
| `RESEND_API_KEY` / `SENDGRID_API_KEY` | emails are logged instead of sent. Resend for test deployments, SendGrid for production; Resend wins if both are set |
| `CORS_ORIGINS` | must list the frontend origin exactly — never `*`, since the session is a cookie |
| `PUBLIC_APP_URL` | baked into every badge QR; wrong value means scans go nowhere |
| `PUBLIC_REQUEST_RATE` / `PUBLIC_UPLOAD_RATE` | `5/hour` / `10/hour` per IP on the unauthenticated write routes |

**Settings screen — super admin, audited, immediate:**

| Section | Holds |
| --- | --- |
| Site | organisation name on the badge, timezone, closing time, default and maximum visit length, attachment size limit, how long staff stay signed in |
| Emails | which of the four automated emails go out, and whether a provider key is configured at all |
| Visitor photos | maximum stored photo size, retention window, automatic deletion, run-the-sweep-now |
| Email templates | the subject, heading and body of all seven emails, with `{{placeholders}}` — see below |
| Email delivery | every message the platform tried to send, its status, and why a failed or skipped one did not arrive |

`SITE_TIMEZONE`, `SITE_CLOSE_TIME`, `ORG_NAME`, `DEFAULT_VISIT_MINUTES`,
`MAX_VISIT_MINUTES`, `MAX_UPLOAD_MB`, `SESSION_HOURS` and `PHOTO_RETENTION_DAYS` still
exist, and are read **once** — they seed those rows on first start and are ignored
afterwards. Changing one on a running deployment does nothing; change it on the screen.

## Email

Seven messages — the four below, plus the arrival notice to a host, the notice to a host
who has no account, and the alert to super admins when the abuse policy changes.
Whichever of `RESEND_API_KEY` / `SENDGRID_API_KEY` is set decides the
provider, Resend first — Resend over its HTTPS API, SendGrid over its SMTP relay
(`smtp.sendgrid.net:587`, username `apikey`, the key as the password).

Two transports because port 587 is not reachable everywhere. On Render every SMTP send
sat out a 60-second timeout and then failed, so a visitor's submit button waited two
minutes for four messages that never arrived. Port 443 always works, so the test-side
provider uses it; SendGrid keeps the relay because Azure App Service allows submission
and a second vendor payload shape would be a second thing to keep right.

**No request ever waits for a mail server.** Delivery is a background task; the visitor
has their reference before the first message leaves. Failures are logged with the
addressee, never raised.

| When | To | Carries |
| --- | --- | --- |
| Request submitted | the visitor | thanks, their **reference code**, status *pending approval* |
| Request submitted | the department's approvers, and super admins if enabled | who is coming, when, a link to the record — no contact details |
| Approved | the visitor | the badge as a **PDF attachment**, the approving admin's name and note, the reference |
| Rejected | the visitor | the reason the approver gave |

Which of the four actually send is a runtime setting, not an env var:
**Settings → Emails**, written by a super admin and readable by department
admins, stored in one `notification_settings` row. Defaults are all four on except the super-admin alert.
A request lands on the dashboards whether the alerts are on or not.

### Changing what they say

**Settings → Email templates**, super admin only. Each of the seven messages has an
editable subject, heading and body, pre-filled with the copy the release ships — nobody
starts from a blank box. Values are dropped in as `{{name}}`; the editor lists which
names each email has, and a save naming one it does not have is refused with the list,
because a typo caught at save time is a typo somebody fixes and a typo caught at render
time is `{{referenc_block}}` sitting in a visitor's inbox.

Some placeholders are marked *pre-built pieces* — `{{reference_block}}`, `{{note_block}}`,
`{{review_button}}`. Those are HTML the platform composes, and each one disappears on a
message with nothing to put in it. That is what makes a conditional sentence editable: a
note box that is a box when the host left a note and nothing at all when they did not.
A handful are *required* and a save that drops one is refused — a badge email with no
reference is a visitor who cannot check themselves in.

Not editable, on purpose: the branded wrapper and the "do not reply" footer, and the
badge PDF attachment. Rewording the approval email cannot accidentally stop the badge
going with it. Reverting is a delete rather than a restore, so it picks up whatever the
current release says rather than a snapshot of the defaults.

Every value interpolated into a body is HTML-escaped; the template's own markup is not.
A super admin can already change who has an account, so markup in an email they authored
is not an escalation — but a visitor's name is not theirs, and it comes off a public form
whose recipient the same caller chose.

### Finding out whether one arrived

**Settings → Email delivery**, super admin only, one row per attempt, kept 90 days and
then deleted by a TTL index because each row names a real mailbox.

Four statuses, and the three that are not `sent` are the point:

| Status | Means |
| --- | --- |
| `sent` | handed to the provider, which accepted it |
| `failed` | the provider refused it, or the connection did — its own words are on the row |
| `skipped` | the platform declined to send: a rate cap was reached, or no provider is configured |
| `queued` | still in flight, or the process stopped while it was |

`skipped` is the one worth knowing about, and the answer to most "the visitor got
nothing" reports during testing. The visitor cap under **Spam & abuse protection**
(`visitor_email_hourly_cap`, default 10) counts the acknowledgement *and* the badge
against one address, so five rehearsal requests from the same mailbox in an hour exhaust
it and the sixth badge is declined rather than sent. Before this screen existed that was
a warning line in stdout and nothing else. Raise the cap, or use a different address.

There is no route to edit or delete a row. It is the record of what the transport did,
and an operator who can rewrite it cannot use it to answer "was this actually sent".

Setup is one key plus a verified sender. On Resend without a verified domain,
`EMAIL_FROM` must be `onboarding@resend.dev` and only the Resend account owner's own
address is accepted — every other recipient is refused and logged as a send failure. On
SendGrid an unverified sender is accepted by the relay and then silently dropped, which
looks exactly like the app not sending. Verify a domain to send to real visitors on
either. With both keys empty, messages are logged instead.

## Tests

```bash
cd backend && uv run pytest -q
```

96 tests: the dynamic validator, RBAC boundaries, upload validation,
submit → approve → badge, badge signature forgery, check-in/out/extend and the
overdue sweep, the snapshot guarantee, the unauthenticated portal, forging a
department/approver pair, department scoping across three admins in two departments,
an admin with no department seeing nothing, calendar scoping per role, the badge's
pixel budget and the guarantee that it prints no contact details, self check-in from a
reference code (including that a code only resolves against today's visits, and that
the desk and the portal cannot both stamp the same person in), the seed's migration
path, and conditional fields (a hidden field is not required, its answer is discarded,
the condition works in either template order, and a dangling one fails safe). They run
against an in-memory Mongo, so no database is required.

Frontend: `npx tsc --noEmit`, `npm run lint`, `npm run build`. There is no frontend
test runner — the camera, the QR scanner and the responsive layouts are verified by
hand against `docs/MANUAL-TESTING.md`. The one piece of real frontend logic, the
calendar's block placement and overlap arithmetic, has an assert-style self-check at
the bottom of `components/visit-calendar.tsx` that runs in development and logs to
the console if it breaks.

`npm run lint` reports one pre-existing error in the Phase 1 form builder
(`set-state-in-effect` in `admin/forms/[id]/page.tsx`). It is unrelated to Phase 2
and left alone deliberately.

## Conditional fields

Any field can carry a `show_if`: *show this only when another field on the form has
a given value.* The built-in visitor form uses it four times over, once per device
category — "Do you have a laptop?", "…a tablet?", "…any storage device?", "…any other
electronics?" — each revealing its own details group only when the answer is yes, so a
visitor carrying nothing answers four taps and never sees a table.

Four direct questions rather than one "any electronics?" gate in front of a generic
group: a visitor thinks *"my laptop and a pen drive"*, not *"two Electronic Items of
types Laptop and Hard Drive"*. Adding a fifth category is a boolean and a group in the
form builder, with no code change.

It is one condition on one sibling field, not an expression tree. A super admin sets
it in the form builder ("Only show this field when …"), gating on a Yes/no or a
Dropdown — the two types with a closed set of answers.

The rule that makes it safe: **a hidden field is never required, and its answer is
discarded.** `validation.visible()` decides this server-side and `rhf-rules.isVisible()`
mirrors it in the browser; they have to agree, or the form would collect data the
server throws away. So a visitor who ticks yes, lists three laptops, then switches to
no does not submit the laptops. A condition naming a field that does not exist
resolves to *hidden* — failing safe — and the builder rejects one at save time.

## Adding a field type

Three edits, no refactor:

1. `backend/app/models.py` — add to the `FieldType` literal
2. `backend/app/validation.py` — add a case to `_validate_scalar`
3. `frontend/lib/types.ts` + `frontend/components/field-registry.tsx` — add to
   `FIELD_TYPES`, give it a label in `FIELD_TYPE_LABELS`, and register a renderer

## Security posture

argon2id password hashing; session in an httpOnly cookie; role checks as
dependencies on every mutating route; uploads validated by magic bytes with
server-generated filenames; blob container private with all reads via
short-lived SAS URLs; login rate-limited; badge codes HMAC-signed and compared in
constant time; append-only audit log with no route to mutate it, recording every
verification, check-in, check-out and extension.

**Note:** append-only is not the same as immutable — MongoDB gives no write-once
guarantee without Atlas-side controls.

## Open decisions

- **How long visitor photos are kept.** Photos are PII, and the window is now a
  runtime setting rather than an env var: **Settings → Visitor photos**, one
  `photo_policy` row, swept daily, every change audited. `PHOTO_RETENTION_DAYS` only
  seeds the row on first read. What remains a decision is the *number* — confirm what
  GDPR/CCPA obligations apply to your visitors before go-live.
- **The Host dropdown lists department admins only.** Picking a host now *is* the
  routing — one `<Department> — <Name>` dropdown sets `department_id` and
  `requested_approver_id`, and the built-in form has no free-text `host` field to
  contradict it. A visitor coming to see somebody who is not an approver has to pick
  that person's department admin. Giving every employee an account, or a separate
  "who are you actually seeing" field, are the two ways out if that bites.
- **The reference code is an id suffix, not a signed token.** Self check-in resolves
  it against today's visits only, in Python, and the code routes are rate limited at
  `PUBLIC_CODE_RATE`. Fine for a few hundred visits a day; store a generated code with
  a unique index if a site ever plans thousands.
- **Today's board at `/` is public.** It shows the day's visitor names, companies,
  departments and hosts to anyone who loads the portal — the lobby-board model,
  chosen knowingly. `_public_visit` in `backend/app/routers/public.py` is the one
  place to narrow if a privacy review says otherwise.
- **Timezones.** A visitor's typed date and time are converted once, at write time,
  using `SITE_TIMEZONE`, and stored on `scheduled_at` as UTC; the calendar renders
  in the browser's zone. Correct for one site, wrong for two — a second location
  needs the zone on the department or the submission, not in one global setting.
  Note that BSON drops the offset, so anything doing arithmetic on a stored
  timestamp must go through `models.as_utc` (backend) or `utils.parseUtc`
  (frontend) — mixing naive and aware datetimes is the bug this prevents.
- **The status check only resolves today's visits.** A visitor can type their
  reference on the portal to see approved-or-pending and pull their badge, but only
  on the day they are expected — the lookup scans that day's records, which is what
  keeps codes from being guessable at scale. A rejected visit reads as "not found"
  rather than "declined"; the rejection email is what tells them. Store a generated
  code with a unique index if either needs to change.
- **The badge wordmark is drawn as text next to the PNG mark.** Pillow cannot read
  SVG, and rasterising the official one means a new dependency plus a build step.
  Drop a pixel-exact lockup at `backend/app/assets/logo.png` to override, or add
  `cairosvg` if brand review rejects it.
- **No approver availability check.** Nothing stops two visitors booking the same
  person at the same time. The approver sees their own calendar before approving,
  which is the cheap version; add conflict detection when double-booking becomes a
  real complaint.
- **Overstay alerts are polled, not pushed.** Every client asks
  `GET /submissions/overdue` once a minute. Fine for one desk; a websocket or web
  push is the answer at ten.
- **Nobody is told an overstay happened except the desk.** No email to the host, no
  escalation after N minutes. Decide who should be told before go-live.
- **In-browser QR scanning needs `BarcodeDetector`** (Chrome, Edge, Android
  WebView). Safari and Firefox fall back to the phone-camera route or manual entry.
  Add a decoder library only if in-app scanning on Safari becomes a requirement.
