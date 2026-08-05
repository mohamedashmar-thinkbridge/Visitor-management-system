# Deploying to Vercel (frontend) + Render (backend)

Straight-line steps. The topology is identical to
[DEPLOYMENT-RAILWAY.md](DEPLOYMENT-RAILWAY.md) — only the host of the API changes — so
the *why* behind the proxy, the secrets and the rate-limit caveat live there and are not
repeated here. Read this to deploy; read that one when something behaves oddly.

```
browser ──► <project>.vercel.app ──► /api/* rewrite ──► <service>.onrender.com ──► Atlas
```

One origin in the browser. The session is a `SameSite=Lax` cookie
([backend/app/auth.py](../backend/app/auth.py)), and `vercel.app` and `onrender.com` are
different sites, so a direct browser→Render call would log in and then 401 on everything
after. The Next.js rewrite is what avoids that, and it removes CORS from the deployment.

## Part 1 — Atlas

Follow [DEPLOYMENT-RAILWAY.md §1.1](DEPLOYMENT-RAILWAY.md#11-the-atlas-cluster) unchanged.
Render does not publish a fixed egress IP range on the free tier, so the Atlas network
access list has to be `0.0.0.0/0`. The database user's password is then the entire
credential — make it long, and rotate it by creating a second user and switching
`MONGO_URI` rather than editing the first user in place.

## Part 2 — The Render web service

### 2.1 Create it

Render dashboard → **New → Web Service** → connect this repo, then:

| Setting | Value |
| --- | --- |
| Language / Runtime | **Docker** |
| Root Directory | `backend` |
| Dockerfile Path | `backend/Dockerfile` |
| Health Check Path | `/health` |
| Instance Type | Free to try it; Starter if it is going to be used (see [Free-tier costs](#free-tier-costs)) |

Render injects `PORT` and [backend/Dockerfile](../backend/Dockerfile) binds it. Do not
hardcode a port. If the first deploy builds but the health check never turns green, set
**Docker Command** to bind IPv4 explicitly:

```bash
uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips="*"
```

### 2.2 Generate two secrets

On your own machine, not in a browser generator:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"   # JWT_SECRET
python -c "import secrets; print(secrets.token_urlsafe(48))"   # BADGE_SECRET
```

With `ENVIRONMENT=production` the app refuses to start if either is missing, too short, or
still the development value — that check exists because a forgeable signing key is the one
misconfiguration with no visible symptom.

### 2.3 Environment variables

Environment → Add, one per row. Full reference for everything optional is in
[DEPLOYMENT-RAILWAY.md](DEPLOYMENT-RAILWAY.md#environment-variable-reference).

| Variable | Value |
| --- | --- |
| `ENVIRONMENT` | `production` |
| `JWT_SECRET` | from §2.2 |
| `BADGE_SECRET` | from §2.2 |
| `MONGO_URI` | the Atlas SRV string, password substituted, **no database in the path** |
| `MONGO_DB` | `visitor_log` |
| `ALLOWED_HOSTS` | `["<service>.onrender.com"]` |
| `CORS_ORIGINS` | `["https://<project>.vercel.app"]` |
| `PUBLIC_APP_URL` | `https://<project>.vercel.app` — every badge QR and email link is built from this |
| `AZURE_STORAGE_CONNECTION_STRING` | required. Render's disk is ephemeral; without it, photos and badges vanish on every restart |
| `RESEND_API_KEY` | Use Resend here, not SendGrid: **Render drops outbound port 587**, so the SendGrid SMTP path sits out a 60-second timeout per message and delivers nothing. Resend goes over HTTPS. Leave both keys empty to log emails instead of sending them |
| `SITE_TIMEZONE` | `Asia/Kolkata`. A plain IANA name — no quotes, no trailing space. The app refuses to start on a value it cannot resolve, because a bad one used to surface only as a 500 on the first submission |
| `EMAIL_FROM` | a verified sender. `onboarding@resend.dev` if the Resend domain is not verified yet |
| `SEED_ADMIN_EMAIL` / `SEED_ADMIN_PASSWORD` / `SEED_ADMIN_NAME` | the first login |

**`ALLOWED_HOSTS` and `CORS_ORIGINS` are JSON**, not bare strings. `["host"]`, brackets and
double quotes included — a bare hostname is a startup error, not a warning.

### 2.4 Seed the database

The first admin, the starter departments and the published Visitor Registration template
come from `python -m app.seed`, which is idempotent. On a test deployment the simplest
correct thing is to put it in front of the server, so a fresh database is never a manual
step — **Settings → Docker Command**:

```bash
python -m app.seed && uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips="*"
```

Do not leave this in place for a real production deployment: it re-promotes the seeded
account to `super_admin` on every restart, and that should be an event, not a habit. Run
it once from the Render shell instead.

Then confirm the API before touching Vercel:

```bash
curl https://<service>.onrender.com/health     # {"status":"ok","environment":"production"}
```

## Part 3 — The Vercel frontend

**New Project → import this repo → Root Directory `frontend`.** Framework detection picks
up Next.js; leave build and output settings alone. Vercel ignores
[frontend/Dockerfile](../frontend/Dockerfile) — that image is for the container path.

| Variable | Value | Scope |
| --- | --- | --- |
| `NEXT_PUBLIC_API_URL` | `/api` | Production, Preview, Development |
| `API_ORIGIN` | `https://<service>.onrender.com` | Production, Preview |

Both are read at **build** time, so changing either needs a redeploy, not a restart. No
trailing slash on `API_ORIGIN`: the rewrite is `${API_ORIGIN}/:path*`, and a slash gives
you `//auth/login` and a 404 that looks like a routing bug.

## Verification, in this order

Each step fails differently, so a failure tells you where you are.

```bash
curl https://<service>.onrender.com/health       # the app is up, no DB involved
curl https://<service>.onrender.com/public/form  # proves Atlas: the published template
curl https://<project>.vercel.app/api/health     # the rewrite lands on the right path
```

A `404 {"detail":"Not Found"}` on the third one while the first two are fine means the
rewrite reached Render at the wrong path — almost always a trailing slash on
`API_ORIGIN`, which makes `//health`. Confirm by requesting `//health` on Render
directly; it returns the same 404.

Then in a browser:

1. Log in at `https://<project>.vercel.app/login` with the seeded admin. A login that
   succeeds and then 401s on the next screen means the browser is talking to Render
   directly — `NEXT_PUBLIC_API_URL` is not `/api`.
2. Submit a request on the public portal. Check the visitor's acknowledgement email; with
   an unverified Resend domain only the Resend account owner's own address is accepted.
3. Approve it and open the badge from the email. A badge QR that opens nothing means
   `PUBLIC_APP_URL` on Render is wrong.
4. Scan-check-in with the reference code, then check out.

## Free-tier costs

Three consequences, all of them Render's free instance type rather than the app:

- **It spins down after ~15 minutes idle**, and the next request pays a ~50 second cold
  start. The first login of the morning looks broken and is not.
- **The photo-retention sweep only runs while the instance is awake.** It is an in-process
  daily loop started by the app's lifespan ([backend/app/main.py](../backend/app/main.py)),
  not a cron job, so a spun-down service does not enforce `PHOTO_RETENTION_DAYS`. Visitor
  photographs then outlive their window, which is a data-protection problem before it is a
  disk problem. Starter instances stay awake; that is the fix.
- **The filesystem is ephemeral.** Restated because it is the one that loses data silently:
  `AZURE_STORAGE_CONNECTION_STRING` is not optional here.
