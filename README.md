# Dynamic Visitor & Form Management Platform

A form-and-approval engine, not a hardcoded visitor app. Administrators define
forms at runtime; reception fills them; administrators approve; approval issues a
printable badge. Adding an Interview, Vendor or Contractor form is data entry, not
development.

- `backend/` — FastAPI + Beanie + MongoDB
- `frontend/` — Next.js (App Router) + Tailwind + React Hook Form + TanStack Query
- `docs/MANUAL-TESTING.md` — step-by-step manual test script, credentials and role matrix
- `plan1.md` — the original specification

## The one design decision worth knowing

Every submission stores a **snapshot of the field definitions it was captured
with** (`FormSubmission.template_snapshot`). Editing a published form can never
change or corrupt a historical submission, and the snapshot doubles as a record of
exactly what the visitor was shown. This is why template versioning is not needed.

## Run it

Backend:

```bash
cd backend
uv sync                        # Python 3.12
cp .env.example .env           # then fill in MONGO_URI and JWT_SECRET
uv run python -m app.seed      # first admin + Visitor Registration template
uv run uvicorn app.main:app --reload
```

API docs at http://localhost:8000/docs.

Frontend:

```bash
cd frontend
npm install
npm run dev                    # http://localhost:3000
```

Sign in with the `SEED_ADMIN_EMAIL` / `SEED_ADMIN_PASSWORD` from `backend/.env`.

### Configuration that matters

| Setting | Effect if unset |
| --- | --- |
| `MONGO_URI` | required — defaults to `mongodb://localhost:27017` |
| `JWT_SECRET` | required in production; the default is insecure |
| `AZURE_STORAGE_CONNECTION_STRING` | files fall back to `backend/.local-blob/` on disk (dev only) |
| `SENDGRID_API_KEY` | emails are logged instead of sent |
| `CORS_ORIGINS` | must list the frontend origin exactly — never `*`, since the session is a cookie |

Email uses SendGrid's SMTP relay (`smtp.sendgrid.net:587`, username literally
`apikey`), so switching provider is a host change rather than a rewrite.

## Tests

```bash
cd backend && uv run pytest -q
```

39 tests: the dynamic validator, RBAC boundaries, upload validation,
submit → approve → badge, and the snapshot guarantee. They run against an
in-memory Mongo, so no database is required.

## Adding a field type

Three edits, no refactor:

1. `backend/app/models.py` — add to the `FieldType` literal
2. `backend/app/validation.py` — add a case to `_validate_scalar`
3. `frontend/lib/types.ts` + `frontend/components/field-registry.tsx` — add to
   `FIELD_TYPES` and register a renderer

## Security posture

argon2id password hashing; session in an httpOnly cookie; role checks as
dependencies on every mutating route; uploads validated by magic bytes with
server-generated filenames; blob container private with all reads via
short-lived SAS URLs; login rate-limited; append-only audit log with no route to
mutate it.

**Note:** append-only is not the same as immutable — MongoDB gives no write-once
guarantee without Atlas-side controls.

## Open decisions

- **Visitor photo retention.** Photos are PII. `PHOTO_RETENTION_DAYS` exists but
  nothing enforces it yet; a deletion job is out of Phase 1 scope. Confirm what
  GDPR/CCPA obligations apply to your visitors before go-live.
- **`Host` is free text.** If hosts should approve their own visitors rather than
  an administrator, that is a different workflow.
- **Timezones.** Times are stored UTC and rendered in the browser's zone. Correct
  for one site, wrong for two.
