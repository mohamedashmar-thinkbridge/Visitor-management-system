# Manual Testing Guide

End-to-end manual test script for the Dynamic Visitor & Form Management Platform.
Work through it top to bottom on a fresh database; each section states what you
should see, so a mismatch is a bug worth reporting.

Roughly 25 minutes for the full pass, 5 for the smoke test (sections 3–5).

---

## 1. What you need first

| Requirement | Notes |
| --- | --- |
| Python 3.12 + [uv](https://docs.astral.sh/uv/) | `uv` fetches the right Python itself |
| Node.js 20.9+ | Next.js 16 minimum |
| **A MongoDB you can reach** | the one hard prerequisite — see below |
| Azure Blob Storage | **not needed yet.** Files go to local disk until you add a connection string |
| SendGrid API key | **not needed yet.** Emails are logged instead of sent |

### MongoDB

Nothing runs without a database. Two quick routes:

- **Atlas** (matches production): create a free M0 cluster, allow your IP, copy the
  `mongodb+srv://...` string.
- **Local**: install MongoDB Community Server; the default
  `mongodb://localhost:27017` then works with no further config.

> The automated test suite (`cd backend && uv run pytest -q`, 39 tests) runs on an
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
admin created: admin@example.com
template created: visitor-registration (published)
```

Re-running the seed is safe — it prints `admin exists` / `template exists` and
changes nothing.

**Terminal 2 — Web**

```bash
cd frontend
npm install
npm run dev
```

**Check both are up**

- http://localhost:8000/health → `{"status":"ok","environment":"development"}`
- http://localhost:8000/docs → interactive API reference
- http://localhost:3000 → redirects to the sign-in page

---

## 3. Credentials and roles

The seed creates **one administrator only**, from your `.env`. The accounts
currently provisioned on this development database are:

| Role | Email | Password | Source |
| --- | --- | --- | --- |
| Administrator | `admin@example.com` | `AdminDesk123!` | `SEED_ADMIN_EMAIL` / `SEED_ADMIN_PASSWORD` in `.env` |
| Receptionist | `desk@example.com` | `DeskDesk123!` | created through the admin UI (step 4) |

Development credentials only — rotate them, and the Atlas and JWT secrets, before
any shared or deployed environment. Passwords must be at least 8 characters.

> **Email domains:** `EmailStr` rejects reserved TLDs, so `admin@visitordesk.test`,
> anything `.local`, and `.internal` addresses will fail validation on both user
> creation and visitor forms. If your organisation uses an internal-only TLD for
> staff email, that check needs relaxing before rollout.

### What each role can do

| Capability | Administrator | Receptionist |
| --- | --- | --- |
| Sign in | yes | yes |
| See published forms, submit a visit | yes | yes |
| See **draft / archived** forms | yes | no |
| See *other people's* submissions | yes | own only |
| Approve / reject, issue badges | yes | no |
| Build, publish, archive forms | yes | no |
| Manage users | yes | no |

The navigation bar changes with the role: a receptionist sees only **New visit**
and **Submissions**.

---

## 4. Administrator: create a receptionist

1. Sign in at http://localhost:3000 with the admin credentials.
2. You should land on **Submissions** with the full nav: New visit, Submissions,
   Form builder, Users.
3. Go to **Users** → fill in Full name, Email, a password of 8+ characters, Role =
   *Receptionist* → **Create user**.
4. The new user appears in the table with an **Approved** state chip.

Checks worth doing here:

- Re-submit the same email → `409`, "A user with that email already exists".
- Type a 5-character password → the Create button stays disabled.
- Try to change **your own** role in the table → the control is disabled (and the
  API returns `400` if forced). An admin cannot lock themselves out.
- **Disable** a user, then try signing in as them → rejected with
  "Invalid email or password".

Sign out when done.

---

## 5. Receptionist: register a visit

Sign in as the receptionist you just created.

1. Nav shows **only** New visit and Submissions. Confirm this — it is the RBAC check.
2. **New visit** → the *Visitor Registration* card shows "11 fields" → open it.
3. **Test validation first.** Click **Submit for approval** with everything empty.

   Expected: red messages under Visitor Name, Email, Phone, Purpose of Visit, Host,
   Visit Date, Visit Time. **Company** and **Description** stay clean — they are
   optional.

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
   | Host | Rahul Patel |
   | Description | Quarterly architecture review |
   | Visit Date | any future date |
   | Visit Time | 14:30 |

6. **Visitor Photo** — see section 6 below.

7. **Electronic Items** (repeating group):
   - Click **Add electronic item** → a row appears with Device Type, Brand, Model,
     Serial Number, Quantity (pre-filled `1`).
   - Fill it: Laptop / Dell / XPS 13 / SN-77120 / 2.
   - Click **Add electronic item** again → add Mobile Phone / Pixel / 9 / IMEI-5541 / 1.
   - Click the bin icon on a row → that row only is removed.
   - Set a Quantity of `500` and submit → "Quantity must be at most 99", pinned to
     that specific row.
   - Leave Device Type blank on a row and submit → that row's Device Type is flagged.
   - Add rows up to 10 → the Add button disables and reports the maximum.

8. **Submit for approval.**

   Expected: you land on the submission detail page with a green banner
   ("Request submitted..."), status **Pending**, all your values shown, and the
   electronic items rendered as a table.

   There is **no Approve button** — receptionists cannot approve. This is intended.

9. Check the API terminal. With no SendGrid key you should see:

   ```
   EMAIL NOT SENT (no SENDGRID_API_KEY) to=<visitor email> subject=Visitor Registration received - pending approval
   ```

   That line proves the acknowledgement path fired and identifies the recipient.
   Add `SENDGRID_API_KEY` to `.env` and restart to send it for real.

10. **Submissions** → your visit is listed. Submit a second visit under a different
    name (e.g. Grace Hopper) so search has something to filter, then check:
    - Search "Grace" → 1 result. Search by email prefix → 1 result.
    - Status filter *Approved* → empty. *Pending* → both.
    - No "By" column, and only your own submissions appear.

---

## 6. Testing photo capture

The photo field uses the browser's native file input with
`capture="environment"`. That means behaviour differs by device, which is the
point — there is no custom camera code to break.

### On a desktop or laptop

The camera is **not** opened; you get a file picker. This is correct.

1. Click **Take or choose a photo**.
2. Pick any JPEG, PNG, WEBP or GIF.
3. Expected: the label is replaced by a thumbnail preview plus a **Replace**
   button, and a line reading `Stored as photos/2026/08/<uuid>.png`.
4. Confirm the file actually landed: look in `backend/.local-blob/photos/...`.
5. Click **Replace** → the preview clears and you can pick another.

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

## 7. Administrator: review and issue the badge

Sign out, sign back in as the administrator.

1. **Submissions** → both visits listed, now with a **By** column showing the
   receptionist's email. Open Ada's.
2. The visitor photo is displayed — served through a short-lived signed URL, not a
   public path.
3. All fields plus the electronic items table are shown.
4. Type a decision note, e.g. "Cleared by security."
5. Click **Approve and issue badge**.

   Expected: status flips to **Approved**; the Decision panel is replaced by a
   **Review** panel naming you and the time, with your note; a **View badge**
   button appears.

6. Click **View badge** → a PNG opens in a new tab. Check it contains:
   - purple header with the form name
   - the visitor photo (scaled and centre-cropped, not squashed)
   - the visitor name, visit date and time
   - up to five detail rows (email, phone, company, purpose, host)
   - a QR code and a short ID

   The file is also on disk under `backend/.local-blob/badges/...`.

7. API terminal shows the badge email:

   ```
   EMAIL NOT SENT (no SENDGRID_API_KEY) to=<visitor email> subject=Your visitor badge is ready
   ```

8. **Approve again** (reload and retry, or via `/docs`) → `409`, "Already approved".
   A submission is reviewed once.

9. Open the second submission and **Reject** it with a note.

   Expected: status **Rejected**, no badge, note recorded, and a rejection email
   line in the terminal.

### About the QR code

It encodes the submission ID. Nothing scans it yet — check-in/check-out is a later
phase — so treat it as reserved space on the badge, not a working turnstile
credential.

---

## 8. Administrator: the form builder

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
| **Sign out**, then press Back | redirected to sign in, not the cached page |
| Wrong password | "Invalid email or password" — never which half was wrong |
| 11+ rapid sign-in attempts | `429` — "Too many attempts. Wait a minute and try again." |
| As receptionist, open another user's submission by pasting its URL | `404`, not `403` — the API will not confirm the record exists |
| As receptionist, call `POST /submissions/<id>/approve` via `/docs` | `403` |
| Read the session cookie via `document.cookie` in the browser console | not visible — it is httpOnly |

---

## 11. Verifying the data directly

Anything in the UI can be cross-checked in MongoDB:

```javascript
use visitor_log

db.users.find({}, { email: 1, role: 1, is_active: 1 })
db.form_templates.find({}, { name: 1, slug: 1, status: 1 })

// The snapshot behind section 9 — the field definitions frozen with this record:
db.form_submissions.findOne({}, { template_snapshot: 1, data: 1, status: 1 })

// Audit trail, newest first
db.audit_logs.find().sort({ at: -1 }).limit(20)
```

The audit log should contain `login`, `login_failed`, `user_created`,
`form_created`, `form_updated`, `form_published`, `form_archived`,
`file_uploaded`, `submission_created`, `submission_approved` and
`submission_rejected` as you exercise them. There is no API route that reads,
edits or deletes this collection — it is append-only by construction.

---

## 12. Known limits during testing

Not bugs; deliberate Phase 1 scope.

- **Desktop shows a file picker, not a camera.** Camera capture needs a phone or
  tablet (section 6).
- **The QR code is not scannable into anything yet.** Check-in is a later phase.
- **Files are on local disk.** `backend/.local-blob/` until an Azure connection
  string is configured; nothing else changes when it is.
- **Emails are logged, not sent,** until `SENDGRID_API_KEY` is set.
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
