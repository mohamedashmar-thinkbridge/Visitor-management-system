# Manual Testing Guide

End-to-end manual test script for the Dynamic Visitor & Form Management Platform.
Work through it top to bottom on a fresh database; each section states what you
should see, so a mismatch is a bug worth reporting.

Roughly 45 minutes for the full pass, 12 for the smoke test: section 4 (create a
department admin), 4a (request from the portal), 7 (approve it), 7a (scan in) and 7b
(the visitor checks themselves in).

The order matters. Section 4 has to come first — until a department has an active
admin, the public portal has no host to offer, by design. Sections 7a and 7b both
need a visit dated **today**, so date the request in 4a accordingly.

---

## 1. What you need first

| Requirement | Notes |
| --- | --- |
| Python 3.12 + [uv](https://docs.astral.sh/uv/) | `uv` fetches the right Python itself |
| Node.js 20.9+ | Next.js 16 minimum |
| **A MongoDB you can reach** | the one hard prerequisite — see below |
| Azure Blob Storage | **not needed yet.** Files go to local disk until you add a connection string |
| Mail provider key | **not needed yet.** Emails are logged instead of sent. To send for real, set `RESEND_API_KEY` (test) or `SENDGRID_API_KEY` (production) |

### MongoDB

Nothing runs without a database. Two quick routes:

- **Atlas** (matches production): create a free M0 cluster, allow your IP, copy the
  `mongodb+srv://...` string.
- **Local**: install MongoDB Community Server; the default
  `mongodb://localhost:27017` then works with no further config.

> The automated test suite (`cd backend && uv run pytest -q`, 79 tests) runs on an
> in-memory Mongo and needs **no** database. Use it as a fast sanity check before
> manual testing.

### File storage during testing

Leave `AZURE_STORAGE_CONNECTION_STRING` empty. Uploads then land on disk under:

```
backend/.local-blob/
  photos/<year>/<month>/<uuid>.png        visitor photos
  attachments/<year>/<month>/<uuid>.pdf   other uploads
  badges/<year>/<month>/<uuid>.png        generated badges
```

The directory is created automatically on the first upload. Filenames are always
server-generated UUIDs — the name you upload is never used on disk.

Set the Azure connection string at deploy time and the same code path writes to
Blob Storage instead, with no other change. Reads go through short-lived signed
URLs in both modes, so `/files/...` links expire either way.

---

## 2. Start the servers

Two terminals, both left running.

**Terminal 1 — API**

```bash
cd backend
uv sync
cp .env.example .env
```

Now edit `backend/.env` and set at minimum:

```ini
MONGO_URI=<your connection string>
JWT_SECRET=<paste a long random string>
```

Generate a secret with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Then seed and run:

```bash
uv run python -m app.seed
uv run uvicorn app.main:app --reload
```

Expected seed output on a fresh database:

```
super admin created: admin@example.com
department created: hr
department created: isms
department created: sdlc
template created: visitor-registration (published, public)
```

On a database that already ran Phase 1, the first line reads `super admin promoted:`
instead — the seed is also the upgrade path onto the three-role model. Any *other*
pre-existing `admin` stays an `admin` and is now department-scoped; assign them a
department in section 4 or their queue stays empty.

Re-running the seed is safe — it prints `... exists` for everything and changes
nothing.

**Terminal 2 — Web**

```bash
cd frontend
npm install
npm run dev
```

**Check both are up**

- http://localhost:8000/health → `{"status":"ok","environment":"development"}`
- http://localhost:8000/docs → interactive API reference
- http://localhost:3000 → the **visitor portal**, no sign-in required
- http://localhost:3000/login → the staff sign-in page
- http://localhost:8000/public/departments → `[]` on a fresh database. That is
  correct: no department has an admin yet, so the portal has no host to offer.
  Section 4 fixes it.
- http://localhost:8000/public/today → `[]` on a fresh database. Nothing is booked.

---

## 3. Credentials and roles

The seed creates **one super admin only**, from your `.env`, plus the HR / ISMS /
SDLC departments. Everyone else is created through the UI in step 4. The accounts
provisioned on this development database are:

| Role | Email | Password | Source |
| --- | --- | --- | --- |
| Super admin | `admin@example.com` | `AdminDesk123!` | `SEED_ADMIN_EMAIL` / `SEED_ADMIN_PASSWORD` in `.env` |
| Receptionist | `desk@example.com` | `DeskPass123!` | created through the admin UI (step 4) |
| Department admin (HR) | `hema@example.com` | `DeptPass123!` | created through the admin UI (step 4) |
| Department admin (HR) | `hari@example.com` | `DeptPass123!` | the second HR admin — proves any admin of a department can approve |
| Department admin (ISMS) | `iqbal@example.com` | `DeptPass123!` | created through the admin UI (step 4) |

Development credentials only — rotate them, and the Atlas and JWT secrets, before
any shared or deployed environment. Passwords must be at least 8 characters.

> **Email domains:** `EmailStr` rejects reserved TLDs, so `admin@visitordesk.test`,
> anything `.local`, and `.internal` addresses will fail validation on both user
> creation and visitor forms. If your organisation uses an internal-only TLD for
> staff email, that check needs relaxing before rollout.

### What each role can do

| Capability | Visitor (no account) | Receptionist | Department admin | Super admin |
| --- | --- | --- | --- | --- |
| Use the public portal at `/` | yes | yes | yes | yes |
| Request a visit without signing in | yes | — | — | — |
| See today's visitor board at `/` | yes | yes | yes | yes |
| Check **themselves** in / out with their code | yes | — | — | — |
| Sign in | no account | yes | yes | yes |
| See published forms, register a visit | no | yes | yes | yes |
| See **draft / archived** forms | no | no | no | yes |
| See visit requests | no | own only | own departments | all |
| Approve / reject, issue badges | no | no | own departments | all |
| Calendar | no | **all** departments | own departments | all |
| Overstay alerts | no | **all** departments | own departments | all |
| Scan badges, check **anyone** in / out, extend | no | yes | yes | yes |
| Today at the door list | via the public board | **all** departments | own departments | all |
| Create departments | no | no | no | yes |
| Build, publish, archive forms | no | no | no | yes |
| Manage users, assign departments | no | no | no | yes |

The two places a receptionist deliberately sees *more* than a department admin —
the calendar and the overstay list — are because one desk staffs every department's
door. Both are narrow payloads: who and when, never the form answers.

Navigation changes with the role. On a desktop it is a left sidebar: Calendar,
Requests, Reception desk and New visit for everyone, plus an **Administration**
group — Departments, Form builder, Users — for a super admin only. On a phone the
four everyday items are a bottom bar and the Administration ones move into the
account menu behind the avatar; check both widths when testing a role.

---

## 4. Super admin: create the departments and the people

1. Sign in at http://localhost:3000/login with the super admin credentials.
2. You should land on **Requests** with the full nav, including **Departments**.
3. Go to **Departments**. HR, ISMS and SDLC are already there from the seed, each
   marked **Active**. All three should read **"Nobody assigned — hidden from
   visitors"** in amber, because no admin has been assigned yet.
4. Confirm that: open http://localhost:3000/request in a private window. The
   **Host** dropdown is **empty**. This is the guard working, not a bug — a
   department nobody can approve for must not be offerable.
5. Go to **Users** → fill in Full name, Email, a password of 8+ characters, Role =
   *Department admin*. A department picker appears: choose **HR** from the dropdown
   and it becomes a removable chip → **Create user**. Repeat for a second HR admin
   and one ISMS admin. Add a second department to someone and remove it again with
   the chip's ×; the change saves immediately from the table.
6. Create one more user with Role = *Receptionist*. The department picker does not
   appear for that role — a receptionist is not scoped.
7. Back on **Departments**, HR and ISMS now list their approvers by name. SDLC still
   reads the amber warning.
8. Reload `/request`: the **Host** dropdown now lists every HR and ISMS admin as
   `HR — Hema Rao`, `ISMS — Iqbal Sen` and so on. Nobody from SDLC appears.

Checks worth doing here:

- Re-submit the same email → `409`, "A user with that email already exists".
- Type a 5-character password → the Create button stays disabled.
- Create a *Department admin* and tick **nothing**. The row shows **"No department —
  approves nothing yet"**. Sign in as them: **Requests** is empty and the calendar is
  empty. That is deliberate — the scoping fails closed.
- Change a department admin's role to *Receptionist* → their department ticks clear,
  because departments are meaningless on that role.
- Try to change **your own** role in the table → the control is disabled (and the API
  returns `400` if forced). A super admin cannot lock themselves out.
- **Disable** a user, then try signing in as them → rejected with
  "Invalid email or password". Also confirm they disappear from `/request`'s approver
  list for their department.
- **Deactivate** a department → its people vanish from the `/request` Host dropdown.
  Reactivate → they return. There is no delete button, on purpose: submissions hold a
  department id forever.
- Sign in as a department admin and try to reach `/admin/users` or `/admin/departments`
  directly → the nav does not offer them and the API returns `403`.

Sign out when done.

---

## 4a. Visitor: request a visit from the public portal

No sign-in for any of this. Use a private window so no staff session interferes.

1. Open http://localhost:3000. You should see the thinkbridge visitor page: the
   logo, the navy hero, **Request a visit**, **Today at reception**, the four-step
   strip, and **Staff login** top right.
2. Click **Request a visit** → `/request`.
3. Halfway down the form is a single **Host** dropdown listing every approver as
   `<Department> — <Name>`: `HR — Hema Rao`, `ISMS — Iqbal Sen`. Names only — there
   should be no email address anywhere in the `/public/departments` response.

   > One question, not two. Picking a person is also picking the queue the request
   > lands in, so there is no separate department step and no free-text host field to
   > contradict it.
4. **Visit Date & Time** is one question, not two. Date and time sit side by side under
   a single label, with one row of shortcuts — Today / Tomorrow / Next week for the
   date, Now / 09:00 / 14:00 for the time — and the answer echoed back in words
   underneath ("Tue, Aug 4, 2026 at 2:00 PM") so an off-by-one month is obvious before
   submitting rather than after. Clicking either box opens the browser's own calendar
   or clock; on a phone or tablet that is the OS wheel, which no JavaScript picker
   beats for touch.

   They are still two template fields and two stored answers — only the asking is
   merged, so `scheduled_at` is derived exactly as before. Confirm that: submit and
   check `visit_date` and `visit_time` on the record.
5. Fill the rest (name, email, phone, purpose), pick a host, optionally take a photo,
   answer the four device questions, and **Send my request**.
6. You should get a **Request sent** screen with a reference like `6F57DDE0` — the
   last 8 characters of the id. This is the code the visitor needs twice over: it is
   printed on the badge as `ID 6F57DDE0`, and it is what they type to check
   themselves in. Note it down.
7. Submit with the Host left blank → the message appears **under the Host dropdown**,
   which scrolls into view and takes focus. Not only at the top of the form: this form
   is long enough that a top-of-page alert is off-screen, and Send then looks broken.
8. Submit with a malformed email → the field goes red with a server message. The
   public route runs the *same* validator as the staff route; the browser checks are
   only there to save a round trip.

### The electronics declaration (conditional fields)

Below the photo, four Yes / no questions, each with its own details section behind it:

| Question | Details section | Fields per row |
| --- | --- | --- |
| Do you have a laptop? | Laptop details | Brand, Model, Serial Number, Quantity |
| Do you have a tablet? | Tablet details | Brand, Model, Serial Number, Quantity |
| Do you have any storage device? | Storage device details | Type, Capacity, Serial Number, Quantity |
| Any other electronics? | Other electronics | What is it?, Brand, Serial Number, Quantity |

> Four direct questions rather than one "any electronics?" gate in front of a generic
> group. A visitor thinks *"my laptop and a pen drive"*, not *"two Electronic Items of
> types Laptop and Hard Drive"* — and a question about a laptop is much harder to skim
> past than a group somebody can leave empty.

1. Every gate starts with **neither** answer selected. Submit without answering one →
   e.g. "Do you have a tablet? is required". Not pre-answering is deliberate: this is
   what reception checks belongings against, and a pre-ticked "No" is a declaration
   nobody actually made.
2. Answer **No** to all four → no details sections are on the page at all, and the
   form submits. That is the fast path for a visitor carrying nothing.
3. Answer **Yes** to *Do you have a laptop?* → **Laptop details** appears. Submit with
   it empty → "Laptop details needs at least one entry". Saying yes and listing
   nothing is a mistake, so the section is required once it is shown.
4. Add two laptops, then switch that gate back to **No** and submit. Open the record
   as an admin: **Do you have a laptop? = No** and there is **no** Laptop details
   table — the rows you typed were discarded server-side, not merely hidden.
5. Each gate is independent: answering Yes to storage does not reveal the tablet
   section. Add a pen drive with **Type = Pen drive**, leave the rest No, and confirm
   the record shows exactly one table.
6. Try adding a sixth laptop → the **Add laptop detail** button disables at five
   (`max_items`), with "Maximum of 5 entries reached."
7. As a super admin, open **Form builder** → *Visitor Registration* → click **Laptop
   details**. At the bottom of the properties panel: *Only show this field when* → **Do
   you have a laptop?** / **is Yes**. Click **Preview** and the gate behaves exactly as
   it does on the portal — same renderer.
8. Set the condition to *Always show* and preview → the section is unconditional
   again. Change it back before saving.

This is a platform feature, not a hardcoded rule: any Yes/no or Dropdown field can
gate any other field on the same form, which is why adding a fifth device category
takes no code — one boolean and one group in the builder.

Checks worth doing here:

- **Rate limiting.** Send six requests in quick succession. The sixth returns `429`
  (`PUBLIC_REQUEST_RATE`, default `5/hour` per IP). Restart the API to clear it.
- **Photo upload.** The portal uploads through `POST /public/files`, which accepts
  images only. Rename a PDF to `.png` and pick it → `415`, "A photo must be an
  image". This is content sniffing, not the extension.
- **Forging the routing.** The one thing a hand-rolled request could get wrong on
  purpose. From a terminal, post a body naming an HR admin against the ISMS
  department id → `400`, "That person does not approve visits for ISMS", and nothing
  is written. The pair is checked server-side for exactly this reason.
- **Signed-in staff visiting `/`** see the portal plus a "Signed in as … — open the
  staff app" link. They are *not* redirected: a receptionist may be showing the
  portal to somebody at the desk.

---

## 5. Receptionist: register a walk-in

Sign in as the receptionist you created. Use this path for someone at the door who
never used the portal — the routing is identical, only the person typing changes.

1. Nav shows New visit, Calendar, Reception desk and Requests — **no** Departments,
   Form builder or Users. Confirm this; it is the RBAC check.
2. **New visit** → the *Visitor Registration* card shows its field count → open it.
3. Above the form there are two selects: **Department approving this** and **Person
   they are visiting**. Both are optional here, unlike the portal's single Host
   dropdown — a walk-in nobody has named yet still has to be recordable, and a
   receptionist often knows the department but not the person. Leave both blank on one
   submission and confirm the Requests table shows it as **Unrouted**; only a super
   admin will see it, which is the honest version of "we do not know whose visitor
   this is". For the rest of this section pick **HR** and a person.
4. **Test validation first.** Click **Submit for approval** with everything empty.

   Expected: red messages under Visitor Name, Email, Phone, Purpose of Visit, **Visit
   Date & Time** (one message under the merged control), and all four device questions.
   **Company** and **Description** stay clean — they are optional.

4. Now test bad input rather than missing input:

   | Field | Enter | Expected message |
   | --- | --- | --- |
   | Email | `not-an-email` | must be a valid email address |
   | Phone | `abc` | must be a valid phone number |
   | Visitor Name | `A` | must be at least 2 characters |

5. Fill it in properly:

   | Field | Value |
   | --- | --- |
   | Visitor Name | Ada Lovelace |
   | Email | *an address you can actually open* |
   | Phone | +91 98765 43210 |
   | Company | Analytical Engines Ltd |
   | Purpose of Visit | Meeting |
   | Description | Quarterly architecture review |
   | Visit Date & Time | **Today** chip, then **14:00** — today, so the visit reaches the desk's Today list |

   There is no Host field to fill in. The person chosen in *Person they are visiting*
   **is** the host, and that is what the badge prints and the desk reads.

6. **Visitor Photo** — see section 6 below.

7. **The device questions** (four gates, each with a repeating group):
   - Answer **Yes** to *Do you have a laptop?* → **Laptop details** appears. Click
     **Add laptop detail** → a row with Brand, Model, Serial Number, Quantity
     (pre-filled `1`). Fill it: Dell / XPS 13 / SN-77120 / 2.
   - Add a second row: Apple / MacBook Air / SN-88431 / 1.
   - Click the bin icon on a row → that row only is removed.
   - Set a Quantity of `500` and submit → "Quantity must be at most 99", pinned to
     that specific row.
   - Add rows up to 5 → the Add button disables and reports the maximum.
   - Answer **Yes** to *Do you have any storage device?* → leave **Type** blank on a
     row and submit → that row's Type is flagged.
   - Answer **No** to the tablet and other-electronics questions. Both sections stay
     off the page entirely.

8. **Submit for approval.**

   Expected: you land on the submission detail page with a green banner
   ("Request submitted..."), status **Pending**, all your values shown, and the
   electronic items rendered as a table.

   There is **no Approve button** — receptionists cannot approve. This is intended.

9. Check the API terminal. With no provider key you should see:

   ```
   EMAIL NOT SENT (no RESEND_API_KEY / SENDGRID_API_KEY) to=<visitor email> subject=Visitor Registration received - pending approval
   ```

   That line proves the acknowledgement path fired and identifies the recipient.
   Add `RESEND_API_KEY` to `.env` and restart to send it for real. On a Resend account
   with no verified domain, use `EMAIL_FROM=onboarding@resend.dev` and put the Resend
   account owner's own address in the form — any other recipient is refused with a
   `550` and logged as a send failure.

10. **Submissions** → your visit is listed. Submit a second visit under a different
    name (e.g. Grace Hopper) so search has something to filter, then check:
    - Search "Grace" → 1 result. Search by email prefix → 1 result.
    - Status filter *Approved* → empty. *Pending* → both.
    - No "By" column, and only your own submissions appear.

---

## 6. Testing photo capture

The photo field offers two routes: **Take photo** opens an in-app camera
(`getUserMedia`, live preview, capture, retake) and **Choose a file** opens the
normal picker. Test both.

> The camera needs a **secure context**: `localhost` or https. Reaching the dev
> server by LAN IP over plain http gives "The camera needs a secure connection" —
> that is the browser, not a bug. Use the file picker there, or put the dev server
> behind https.

### In-app camera (any device with a webcam)

1. Click **Take photo**. Allow the camera prompt.
2. Expected: a live preview and a **Capture** button, plus a switch-camera button.
3. Click **Capture** → the frame freezes with **Use this photo** / **Retake**.
4. **Retake** returns to the live view. **Use this photo** uploads it and closes
   the camera, leaving a thumbnail with **Retake** / **Remove**.
5. Confirm the file landed: `backend/.local-blob/photos/<year>/<month>/<uuid>.jpg`.

The camera stream stops when the panel closes — check your camera indicator light
goes out.

### File picker (desktop or laptop)

1. Click **Choose a file** and pick any JPEG, PNG, WEBP or GIF.
2. Expected: thumbnail preview plus **Retake** / **Remove**.
3. Confirm the file landed under `backend/.local-blob/photos/...`.

### On a phone or tablet (real camera)

Tapping the field opens the camera app directly, defaulting to the rear-facing
camera. To reach the dev server from a phone on the same Wi-Fi:

1. Note the Network URL printed by `npm run dev`, e.g.
   `http://192.168.1.42:3000`.
2. Point the frontend at the API by **LAN IP, not localhost** —
   `frontend/.env.local`:

   ```ini
   NEXT_PUBLIC_API_URL=http://192.168.1.42:8000
   ```

3. Allow that origin in `backend/.env` — the session is a cookie, so the origin
   must match exactly:

   ```ini
   CORS_ORIGINS=["http://192.168.1.42:3000"]
   ```

4. Bind the API to all interfaces:

   ```bash
   uv run uvicorn app.main:app --reload --host 0.0.0.0
   ```

5. Allow the LAN origin in `frontend/next.config.ts`. Next.js blocks cross-origin
   requests to dev-only assets from any host other than the one it started with
   (`localhost`), so without this the page loads oddly or not at all:

   ```ts
   const nextConfig: NextConfig = {
     turbopack: { root: __dirname },
     allowedDevOrigins: ["192.168.1.42"], // your machine's LAN IP
   };
   ```

6. Restart both servers and open the Network URL on the phone.

Troubleshooting:

- Photo uploads but the page then acts signed-out → cookie origin is wrong,
  recheck steps 2 and 3.
- Styles or hot reload broken, console shows a cross-origin/blocked request →
  step 5 is missing or has the wrong IP.
- Uploads fail with a network error → the API is still bound to localhost only
  (step 4), or your firewall is blocking port 8000.

None of the above applies to production, where both apps are served over HTTPS
from real hostnames.

### Upload validation (worth testing deliberately)

Content type is decided from the file's **leading bytes**, never its extension or
declared type, so these should all fail:

| Test | Expected |
| --- | --- |
| Rename `notes.txt` to `photo.png`, upload | `415` — "Only JPEG, PNG, GIF, WEBP and PDF files are accepted" |
| Upload a file over 10MB | `413` — exceeds the limit |
| Upload a 0-byte file | `400` — "File is empty" |
| Upload a PDF as a **photo** | `415` — "A photo must be an image" |
| Upload a PDF as an **attachment** | accepted |

Change the ceiling with `MAX_UPLOAD_MB` in `.env`.

---

## 7. Department admin: review and issue the badge

Sign out, sign back in as the **second HR admin** (`hari@example.com`) — the one the
visitor did *not* ask for. That is the point of this section.

1. **Requests** → only HR's requests are listed, with columns for Department
   ("asked for Hema Rao"), Visiting (the scheduled time) and Submitted (marked
   *visitor portal* or the staff email). Open the portal request.
2. The header shows the **HR** chip, "Requested by the visitor through the portal",
   "The visitor asked for **Hema Rao**. Any admin of HR can decide.", and the
   expected time.
3. The visitor photo is displayed — served through a short-lived signed URL, not a
   public path.
4. All fields are shown, including one table per device question the visitor answered
   Yes to. A question answered No shows as **No** with no table behind it.
5. Type a decision note, e.g. "Cleared by security."
6. Click **Approve and issue badge**.

   Expected: status flips to **Approved**; the Decision panel is replaced by a
   **Review** panel naming **you** (not Hema) and the time, with your note; a **View
   badge** button appears. The record still shows that Hema was the person asked for.

7. Click **View badge** → a PNG opens in a new tab, 620 × 940. Top to bottom:
   - an orange rule along the top edge
   - the thinkbridge mark and wordmark, **centred** and set large, on white. Nothing
     else in the header: no navy band, and no form or department name. A badge is the
     company's, and reception reads the department off the screen.
   - the visitor photo (scaled and centre-cropped, not squashed)
   - a solid navy **VISITOR** pill, between the photo and the name. This is what tells
     anyone in the building that the person is a guest, from across a room and before a
     name is legible.
   - the visitor name, large and bold — the one thing readable from a step away
   - the visit date and time on one line beneath it, then a divider
   - **two** detail rows only: **COMPANY** and **PURPOSE OF VISIT**
   - the QR code, then `ID <reference>` set large and bold — that code is not
     decoration, section 7b uses it — and the validity line in orange

   Check what is **not** there: no email, no phone number, and no host. A lanyard is
   worn through every room in the building, so printing a visitor's contact details on
   it publishes them to all of them. `test_the_badge_prints_no_contact_details` locks
   that down, and `test_badge_row_and_code_block_do_not_collide` guards the pixel
   budget — grow the header or the photo and the last row falls off the bottom.

   The file is also on disk under `backend/.local-blob/badges/...`.

### Cross-department checks (the ones worth doing deliberately)

- Sign in as the **ISMS** admin. The HR request is **not** in Requests, and opening
  its URL directly gives *"Submission not found"* — a 404, not a 403, so poking at
  ids reveals nothing about which exist.
- Sign in as the **super admin**. Both departments' requests are listed, and an
  extra **All departments** filter appears.
- Tick **Only requests that named me** as Hema → the portal request appears. Tick it
  as Hari → it does not, but it is still in his unfiltered department queue. Routing
  is a hint, not a lock.

7. API terminal shows the badge email:

   ```
   EMAIL NOT SENT (no RESEND_API_KEY / SENDGRID_API_KEY) to=<visitor email> subject=Your visitor badge is ready
   ```

8. **Approve again** (reload and retry, or via `/docs`) → `409`, "Already approved".
   A submission is reviewed once.

9. Open the second submission and **Reject** it with a note.

   Expected: status **Rejected**, no badge, note recorded, and a rejection email
   line in the terminal.

### About the QR code

It encodes a check-in URL — `<PUBLIC_APP_URL>/checkin?code=<id>.<signature>` —
where the signature is an HMAC over the submission id, keyed with `JWT_SECRET`.
Two consequences worth knowing:

- Any phone camera app decodes it and opens the reception desk screen directly, so
  no QR-decoding library ships in the browser bundle.
- A guessed or edited id is rejected, because the signature will not match. Try it:
  change one character of the code in the URL and you get *"This badge code is not
  valid"* with no visitor details shown.

Rotating `JWT_SECRET` invalidates every badge already issued. That is the correct
behaviour, but re-approve outstanding visits after a rotation.

---

## 7a. Reception desk: verify a badge, check in and check out

This is the half of the visit the badge exists for. Sign in as **either** role —
whoever is on the desk must be able to scan a badge for a visit somebody else
registered.

### Set the allowed time at approval

On the **Decision** card (section 7) pick a duration before approving: chips for
30m / 1h / 2h / 4h / 8h, or type minutes into the custom box. It defaults to
`DEFAULT_VISIT_MINUTES` (120). The badge PNG prints *"Valid 2 hours from
check-in"* — the clock does not start until reception scans the visitor in.

### Verify the badge

Open **Reception desk**. The screen is ordered by what the desk actually does:

1. **Scan a badge**, full width and thumb-sized at the top, with the type-a-code box
   under it. This is the job; everything below is for looking somebody up when the
   badge will not scan or has not arrived.
2. The **selected visitor** card, once something is scanned or opened — directly under
   the scanner, so the result of a scan is never below a list.
3. The amber **overstay** panel, when somebody is over their time. Nothing at all when
   nobody is.
4. **Today at the door** — everyone expected today, whatever state they are in.

Today at the door is one **compact row** per visitor: expected time, name, state chip,
and two buttons. Check each:

- **View** expands that row in place to show the full card — host, contact, department,
  arrival and due-out. Only one row is open at a time; opening a second closes the
  first. This is how the desk sees a visitor who checked *themselves* in from the
  portal (section 7b) without anybody scanning anything.
- **Open** loads the visitor into the card at the top, where Check in, Check out and
  extend live. The buttons are deliberately in one place rather than repeated per row.
- The time column is the **expected** time, not the arrival time — for the visitors who
  have not turned up yet, which is who the desk is watching for, it is the only time
  that exists. Arrival and due-out are behind View.
- Empty state: "Nothing booked for today".

A department admin sees only their own department in both panels. A receptionist sees
the whole building — one desk staffs every door.

Worth checking on the tablet the desk actually runs: at 768px and at phone width the
rows stay on one line and the page does not scroll sideways.

Then use whichever of the three verification routes fits the device:

| Route | How | Where it works |
| --- | --- | --- |
| In-app scan | **Scan a badge** → point the camera at the QR | Chrome, Edge, Android WebView |
| Phone camera | Point the visitor's phone camera at the QR; it offers the URL | Any modern phone |
| Manual | Paste the code (or the whole URL) into the box → **Verify** | Everywhere |

Expected: a card with the badge photo, the visitor's name, contact and host, and
the state **Approved — not yet in**, with the instruction to check the photo
against the person standing there.

The card deliberately shows identity and visit state only — not every answer on the
form. Confirm that: the response to `POST /submissions/verify` contains no `data`
or `template_snapshot`.

### Check in

1. Click **Check in**.

   Expected: *"<name> is checked in, due out by HH:MM"*, state flips to **On site**,
   and **Due out** shows the clock time plus a countdown.

2. Scan the same badge again and click through.

   Expected: **409 — "This badge is already checked in"**. One badge, one entry; a
   second scan is either a duplicate or a badge being passed around, and both want
   a human to look at it.

3. Try a **pending** (unapproved) submission's id.

   Expected: refused — nobody gets in without an approval.

### The overstay alert

Rather than waiting out the clock, wind the due time back:

```bash
cd backend && uv run python -c '
from pymongo import MongoClient
from datetime import datetime, timedelta, UTC
from bson import ObjectId
from app.config import settings
c = MongoClient(settings.mongo_uri)
c[settings.mongo_db].form_submissions.update_one(
    {"_id": ObjectId("<submission id>")},
    {"$set": {"due_at": datetime.now(UTC) - timedelta(minutes=7)}})'
```

Within a minute (`OVERDUE_POLL_MS`), on **any** page:

- an amber banner under the header: *"1 visitor is past their allowed time — check
  whether they have left"*
- a count badge on the **Reception desk** nav item, on both the desktop nav and the
  phone bottom bar
- the visitor listed at the top of the reception desk with **7m over**

Then take each of the two answers the desk actually has:

- **Still here — extend** → pick 30m / 1h / 2h. The alert clears and the countdown
  restarts **from now**, not from the old due time — an extension on a visit that
  ran over by an hour must not already be expired.
- **Check out** → state becomes **Checked out**, the alert clears, and a second
  check-out is refused. The audit log records whether the exit was overdue.

### The record afterwards

Open the submission. An **On site** card shows the allowed time, who checked the
visitor in and out, and when. `GET /submissions/overdue` is empty again.

---

## 7b. Visitor: today's board and self check-in

Back to the portal, no sign-in. This is the other half of arrival: a visitor who
already has their reference does not have to queue at the desk.

**Use a visit scheduled for today.** The board and the code both work on today's
visits only — that is deliberate, and section "Guessing a code" below explains why.

### The board

1. Open http://localhost:3000 in a private window. Under the hero: **Today at
   reception**, listing each of today's visits as `HH:MM · Name · Company` with
   `Department — Host` beneath and a state chip on the right.
2. The chips are visitor-facing, not the desk's wording: **Awaiting approval**,
   **Approved**, **On site**, **Past your time**, **Checked out**.
3. Approve a request in another tab (section 7) → within a minute the chip on the
   board flips from *Awaiting approval* to *Approved* on its own. It polls; no reload.
4. A **rejected** visit disappears from the board entirely. So does a visit scheduled
   for another day.

> The board publishes today's visitor names and companies to anyone who opens the
> portal. That is a deliberate product decision — it is the lobby board — and it is
> why the payload carries no email, no phone, no photo, no form answers and no
> submission id. Confirm that: `curl http://localhost:8000/public/today` and check the
> keys. If a privacy review ever says otherwise, `_public_visit` in
> `backend/app/routers/public.py` is the one place to narrow.

### Self check-in and check-out

1. Click **your own name** in the list. Nothing happens to the visit — the code box
   below is focused and a hint appears naming the person. A click is a prompt, never
   an action: letting a name alone check somebody in would mean anyone in the lobby
   could close a stranger's visit.
2. In **Check yourself in or out**, type the reference from the badge email (the same
   string printed on the badge as `ID`) → **Find my visit**.
3. Expected: a card with the name, `Department — Host`, the state chip, and one button.

   | State | What you get |
   | --- | --- |
   | Awaiting approval | no button — "Your host has not approved this visit yet" |
   | Approved | **Check in** |
   | On site / Past your time | **Check out**, plus the reminder that checking out here does not release anything handed in at the desk |
   | Checked out | no button — "This visit is closed" |

4. Click **Check in** → *"You are checked in. Please be out by HH:MM"*, the chip
   becomes **On site**, and the board row updates immediately.
5. Click **Find my visit** again and **Check in** a second time → **409, "This badge
   is already checked in"**. The same rule the desk enforces, because both paths call
   the same code (`backend/app/services/visits.py`).
6. Click **Check out** → *"You are checked out. Thanks for visiting."* A second
   check-out is refused.
7. Switch to the staff tab → **Reception desk** → **Today at the door** shows that
   visitor as **Checked out**, and the record names the visitor's own email as who
   checked them in and out. The audit rows carry `self_service: true`.

### The checks worth doing deliberately

- **The desk and the visitor cannot both check the same person in.** Self check-in
  first, then **Check in** from the desk → `409`. The desk can still check them out.
- **Guessing a code.** Try `ZZZZZZZZ` → `404`, "We cannot find a visit for that code
  today." Try the code of a visit scheduled for a *different* day → also `404`, with
  the same message. The code is a suffix of the submission id with no signature on it;
  what protects it is that it only ever resolves against the handful of visits planned
  today, plus a rate limit.
- **Rate limiting.** Post 21 codes in quick succession → the twenty-first returns
  `429` (`PUBLIC_CODE_RATE`, default `20/hour` per IP). Restart the API to clear it.
- **A code never travels in a URL.** All three routes are `POST` with the code in the
  body, so it does not land in browser history or an access log. Confirm in DevTools →
  Network: `POST /public/visit`, not `GET /public/visit?code=…`.
- **A pending visit cannot self check in** → `409`, "This visit is pending, not
  approved". Approval is still the gate; self-service only removes the queue.

---

## 7b. The calendar (Teams-style schedule)

Approved visits only — a pending request is not a real appointment and does not
appear. Sign in as each role in turn and compare; this is the scoping check.

1. As the **HR admin**, open **Calendar**. Week view: hour rows down the left
   (07:00–20:00), seven day columns, today's column tinted.
2. The approved visit is a block positioned at its booked time, as tall as the
   allowed duration, showing the visitor name, the time, the department and the host.
   Subtitle reads "Approved visits for your departments."
3. Click a block → the submission detail page.
4. Switch to **Day** → one wide column. Use `‹` / `›` to step a day at a time in Day
   view and a week at a time in Week view; **Today** returns.
5. As the **ISMS admin** → the HR visit is absent.
6. As the **receptionist** → **every** department's visits are shown, and the
   subtitle reads "Approved visits expected at reception." That difference is
   deliberate: one desk staffs every door.
7. As the **super admin** → everything.

Colour tracks the visit through the day. Check the legend, then watch a block change
as you work through section 7a: **Expected** (purple) → **On site** (green) →
**Overstaying** (amber) → **Left** (grey).

Two things worth testing deliberately:

- **Times must match what the visitor typed.** A visitor who asked for 14:30 must
  appear at 14:30, not 09:00. The conversion uses `SITE_TIMEZONE` at write time; a
  block that is hours out means that setting is wrong for your site.
- **Range guards.** `GET /calendar?from=2026-08-31&to=2026-08-01` → `400`. A range
  over 31 days → `400`. The UI never asks for either, but the API is the boundary.

---

## 8. Super admin: the form builder

This is where the platform earns its keep.

1. **Form builder** → *Visitor Registration*, Published, 11 fields → **Edit fields**.
2. Note the banner: editing a live form is safe. Section 9 proves it.
3. Click a field in the left list → its properties load on the right: label, key,
   placeholder, tooltip, help text, Required / Read only, and type-specific inputs
   (length and pattern for text, min/max for numbers, options for dropdowns,
   child fields for groups).
4. Reorder with the up/down arrows. Delete with the bin.
5. Click **Preview** → the form renders exactly as reception sees it, using the
   same renderer. Submit is disabled.
6. **Save changes** → the button reads "Saved".

### Build a new form from scratch

1. **Form builder** → **New form** → name it "Contractor Check-in" → note the
   auto-generated slug → **Create draft**.
2. Add fields covering several types — Text, Email, Date, Dropdown, Number,
   Photo / image, Repeating group.
3. For the Dropdown, add two or three options.
4. For the Repeating group, add child fields and set Max entries.
5. **Publish.**
6. Sign in as the receptionist → the new form appears alongside Visitor
   Registration → fill and submit it.

   **No backend code changed.** That is the whole design.

### Builder guard rails

Each of these should be refused:

| Attempt | Expected |
| --- | --- |
| Publish a form with no fields | `400` — cannot publish an empty form |
| Two fields with the same key | `400` — duplicate field key |
| Dropdown with no options | `400` — needs at least one option |
| Repeating group with no child fields | `400` — needs at least one field |
| Field key like `Not A Key` | rejected; keys are lowercase letters, numbers, underscores |
| Reuse an existing slug | `409` — slug already exists |
| A `show_if` naming a field that is not on the form | `400` — "is not a field on this form" |
| A field whose `show_if` names itself | `400` — cannot depend on itself |

### Repointing the public portal at a different form

Which form the visitor portal serves is a flag on the template, so this needs no
deploy.

1. Publish the "Contractor Check-in" form from above.
2. `PATCH /forms/<its id>` with `{"is_public": true}` (via `/docs`).
3. Reload `/request` in a private window → it now renders Contractor Check-in.
4. Check *Visitor Registration* → its `is_public` is now `false`. Setting the flag on
   one form clears it on the others; two public forms would make "the visitor form"
   ambiguous.
5. Archive the public form → `GET /public/form` returns `404` with "No visitor request
   form is published yet. Please contact reception.", and the portal says so rather
   than showing an empty page.
6. Set the flag back on *Visitor Registration* before continuing.
| Edit an **archived** form | read-only; controls disabled |

---

## 9. The test that matters most

This proves historical records cannot be corrupted by later template edits.

1. Note a submission you have already approved (Ada's).
2. **Form builder** → *Visitor Registration* → **Edit fields**:
   - rename the label `Visitor Name` to `Guest Full Name`
   - **delete** the `Company` field entirely
   - **Save changes**
3. Go back to Ada's submission and reload the page.

   **Expected — the old submission is untouched:**
   - the label still reads `VISITOR NAME`, *not* `GUEST FULL NAME`
   - `COMPANY` is still shown, with `Analytical Engines Ltd` still in it, even
     though that field no longer exists on the template
   - the badge still opens

4. Now open **New visit** → *Visitor Registration*.

   **Expected — new submissions use the new template:**
   - the first field is labelled `Guest Full Name`
   - there is no Company field at all

If both halves hold, the architecture is working: every submission carries its own
frozen copy of the fields it was captured with (`template_snapshot`), so template
edits change the future only.

---

## 10. Session and access checks

| Test | Expected |
| --- | --- |
| Open `/submissions` while signed out | redirected to the sign-in page |
| Open `/` or `/request` while signed out | renders — these are the only pages that should |
| **Sign out**, then press Back | redirected to sign in, not the cached page |
| Wrong password | "Invalid email or password" — never which half was wrong |
| 11+ rapid sign-in attempts | `429` — "Too many attempts. Wait a minute and try again." |
| As receptionist, open another user's submission by pasting its URL | `404`, not `403` — the API will not confirm the record exists |
| As receptionist, call `POST /submissions/<id>/approve` via `/docs` | `403` |
| As ISMS admin, open an HR submission by pasting its URL | `404` — department scoping, and it does not confirm the record exists |
| As ISMS admin, call `POST /submissions/<hr id>/approve` | `404` |
| As department admin, call `GET /users` or `GET /departments` | `403` — those are super-admin surfaces |
| As department admin with no departments assigned, `GET /submissions` | empty list, not everything. The scoping fails closed |
| Read the session cookie via `document.cookie` in the browser console | not visible — it is httpOnly |
| `GET /public/departments/<id>/approvers` for a department with no admins | `404` — never an empty list, so the portal cannot offer it |
| 6+ requests to `POST /public/submissions` from one IP within the hour | `429` |
| A `POST /public/submissions` body pairing a department with another department's admin | `400`, and nothing is written |
| `GET /public/today` while signed out | renders the day's board — deliberately public, and it carries no email, phone, photo, answers or submission id |
| `POST /public/visit` with a code for another day's visit | `404` — codes resolve against today only |
| 21+ requests to any `/public/visit*` route from one IP within the hour | `429` (`PUBLIC_CODE_RATE`) |
| `POST /public/visit/check-in` for a **pending** visit | `409` — approval is still the gate |
| Self check-in, then `POST /submissions/<id>/check-in` from the desk | `409` — one badge, one entry, whichever path got there first |

---

## 11. Verifying the data directly

Anything in the UI can be cross-checked in MongoDB:

```javascript
use visitor_log

db.users.find({}, { email: 1, role: 1, departments: 1, is_active: 1 })
db.departments.find({}, { name: 1, slug: 1, is_active: 1 })
db.form_templates.find({}, { name: 1, slug: 1, status: 1, is_public: 1 })

// The snapshot behind section 9 — the field definitions frozen with this record:
db.form_submissions.findOne({}, { template_snapshot: 1, data: 1, status: 1 })

// Routing and schedule, the Phase 2 columns:
db.form_submissions.find({}, {
  department_name: 1, requested_approver_name: 1, reviewed_by_email: 1,
  scheduled_at: 1, source: 1, status: 1,
})

// Audit trail, newest first
db.audit_logs.find().sort({ at: -1 }).limit(20)
```

Two things to check in that output:

- `scheduled_at` is stored **UTC**, so a visit typed as 14:30 in `Asia/Kolkata`
  reads `09:00`. That is correct, not a bug — the UI converts back for display.
- On a portal request, `submitted_by` is `null` (no account behind it) while
  `submitted_by_email` holds the visitor's own address, so reception can still search
  by it. `source` is `"public"`, versus `"staff"` for a walk-in.

The audit log should contain `login`, `login_failed`, `user_created`,
`department_created`, `department_updated`, `form_created`, `form_updated`,
`form_published`, `form_archived`, `file_uploaded`, `submission_created`,
`public_request_created`, `submission_approved`, `submission_rejected`,
`badge_verified`, `visit_checked_in`, `visit_checked_out` and `visit_extended` as you
exercise them. A `public_request_created` row has no `actor_email` — there is no
account to attribute it to — but it does carry the IP, the department and the
approver asked for. The same applies to a self check-in: no `actor_email`, and
`meta.self_service` is `true`, which is how you tell a visitor stamping themselves in
from somebody on the desk doing it for them. There is no API route that reads, edits or deletes this
collection; it is append-only by construction.

---

## 12. Known limits during testing

Not bugs; deliberate scope.

- **A visitor can look up their own visit only on the day of it,** with their
  reference code, and only for that day's board. There is no history and no "all my
  past visits" view — that would need real accounts for visitors.
- **The reference code is not a signature.** It is the last 8 characters of the
  submission id, which is why it only ever resolves against visits scheduled today
  and why the code routes are rate limited. If a site ever plans thousands of visits
  a day, store a generated code with a unique index instead — see the note on
  `find_by_reference` in `backend/app/services/visits.py`.
- **Today's board is public by design.** Names and companies for the day are readable
  by anyone who opens the portal. Narrow `_public_visit` in
  `backend/app/routers/public.py` if that is not wanted.
- **Self check-out does not release belongings.** Reception still has to hand back
  anything checked in at the desk; the portal says so, but nothing enforces it.
- **Nothing checks whether a host is free.** Two visitors can book the same person at
  the same time. The host sees their own calendar before approving.
- **The Host dropdown lists department admins only.** A visitor coming to see someone
  who is not an approver picks that person's department admin instead. Super admins
  are deliberately not listed — offering the platform owner as the person you are
  visiting is wrong.
- **The calendar day window is fixed at 07:00–20:00.** A visit outside it clamps to
  the edge of the grid rather than scrolling.
- **The calendar is read-only.** No drag to reschedule, no create-from-calendar.
- **The badge wordmark is drawn as text** beside the PNG mark, not rasterised from
  the official SVG. Drop a pixel-exact `backend/app/assets/logo.png` in to override.
- **`SITE_TIMEZONE` is one global setting.** Correct for one site; a second location
  needs the zone per department or per submission.
- **In-app scanning needs Chrome, Edge or Android WebView.** It uses the
  browser's native `BarcodeDetector`. Safari and Firefox show a note pointing you
  to the phone-camera route or the manual code box instead — see section 7a.
- **The camera needs localhost or https.** Plain http by LAN IP will not grant it.
- **Overdue alerts are polled once a minute,** not pushed. A visitor can be up to
  a minute past their time before the banner appears.
- **Nothing emails the host on an overstay.** The alert is in-app only.
- **Files are on local disk.** `backend/.local-blob/` until an Azure connection
  string is configured; nothing else changes when it is.
- **Emails are logged, not sent,** until `RESEND_API_KEY` or `SENDGRID_API_KEY` is set.
- **Deleting an uploaded photo before submitting leaves the file on disk.** No
  orphan cleanup job yet.
- **Photo retention is unenforced.** `PHOTO_RETENTION_DAYS` exists but nothing acts
  on it. Visitor photos are personal data — agree a retention policy before this
  handles real visitors.
- **One approval step only.** Multi-step approvals are roadmap.
- **Times are stored UTC** and shown in the browser's timezone. Correct for a
  single site.

---

## 13. Reporting a problem

Include:

1. Which section and step.
2. Role you were signed in as.
3. What you expected against what happened.
4. The API terminal output around the failure.
5. Browser console output (F12 → Console) for anything UI-side.
6. For a rejected submission, the exact field messages shown.

Reset to a clean state at any time by dropping the database and re-seeding:

```javascript
use visitor_log
db.dropDatabase()
```

```bash
cd backend && uv run python -m app.seed
```

Delete `backend/.local-blob/` too if you want stored files cleared as well.
