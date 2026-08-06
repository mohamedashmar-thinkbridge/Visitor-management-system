# Deploying the dev/test server (Vercel frontend, Railway backend, Atlas database)

This is the runbook for the shared dev server: the Next.js frontend on Vercel, the FastAPI
backend on Railway, MongoDB on Atlas. It is shaped so that the eventual Azure App Service
production deployment is a change of host and secrets rather than a change of
architecture — same environment variables, same single-origin routing, same database
provider. The Azure mapping is at the end.

Read [DEPLOYMENT-SECURITY.md](DEPLOYMENT-SECURITY.md) alongside this. That document says
*why* these settings exist; this one says *where to put them*.

## The shape of the deployment

| Where | What | Public | Built from |
| --- | --- | --- | --- |
| Vercel | Next.js 16 frontend | yes | native `next build`, root directory `frontend` |
| Railway | FastAPI + uvicorn | yes, but only reached by Vercel in normal use | [backend/Dockerfile](../backend/Dockerfile) |
| MongoDB Atlas | database, its own cluster or database per environment | no — reached over TLS with SCRAM credentials | — |

The browser talks only to the Vercel domain. Everything under `/api/*` is proxied by
Vercel to the Railway backend.

Atlas rather than a Railway database template, so dev and production run the same
provider. It costs one real piece of configuration — see the network access note in 1.1 —
and buys the thing that matters on a dev server: a connection string, driver behaviour and
index build that behave in testing the way they will behave in production.

### Why the proxy, and not two origins

`set_session_cookie` in [auth.py](../backend/app/auth.py) issues `SameSite=Lax`. Lax means
the browser will not attach the cookie to a cross-*site* request, where "site" is the
registrable domain. Both `vercel.app` and `up.railway.app` are on the Public Suffix List,
so `visitor-log.vercel.app` and `api-x.up.railway.app` are two different sites by
definition. Point the frontend straight at the Railway API and login returns 200, sets a
cookie the browser then refuses to send, and every call after it is 401. It presents as a
broken login; it is actually a cookie policy doing its job.

Proxying `/api/*` from the Vercel origin means the browser makes same-origin requests
throughout. Three consequences worth having:

- The cookie travels, with no change to `SameSite`.
- There is no CORS configuration at all — no preflight, no `allow_credentials` subtlety, no
  stale `CORS_ORIGINS` entry to explain a Monday-morning outage.
- **Preview deployments work for free.** Every Vercel PR preview gets its own hostname.
  Because all API traffic is same-origin, none of those hostnames needs to be added to a
  CORS list or a host allow-list. This is the single biggest practical win of the layout.

### What makes it work

Three pieces, already in the repo:

1. `NEXT_PUBLIC_API_URL=/api`. `NEXT_PUBLIC_*` values are inlined into the client bundle at
   build time, not read at runtime; a *relative* value is what keeps that from becoming a
   per-environment build argument. `lib/api.ts` reads it and `absoluteUrl()` inherits it.
2. A rewrite in [next.config.ts](../frontend/next.config.ts): `/api/:path*` →
   `${API_ORIGIN}/:path*`. Unset `API_ORIGIN` and the rewrite is not installed at all, so
   local `npm run dev` keeps talking to `http://localhost:8000` directly.
3. The prefix is `/api`, not `/`. The frontend owns `/submissions`, `/forms`, `/calendar`
   and `/login` as pages; those collide with API routes of the same name, so the proxy
   needs its own namespace.

Vercel implements `next.config.ts` rewrites in its own routing layer, so no `vercel.json`
is needed and no serverless function sits in the request path.

## Part 1 — Atlas and the Railway API

### 1.1 The Atlas cluster

An M0 free cluster is enough for a dev server. Three settings are worth getting right the
first time.

**A separate database user, scoped to one database.** Create a user with
`readWrite` on `visitor_log_dev` only, not `atlasAdmin`. The credential ends up in a
Railway environment variable, and the blast radius of a leaked variable should not include
production data. Use a generated password — it travels only in the connection string.

**Network access is the one real cost of choosing Atlas here.** Atlas allow-lists by source
IP, and Railway does not give a service a static egress address on its lower tiers, so
there is no address to allow-list. The options, in the order I would take them:

1. Add `0.0.0.0/0` to the dev cluster's access list and rely on the SCRAM credential and
   TLS. This is the usual answer for a dev server on a platform with dynamic egress. It is
   defensible here precisely *because* it is the dev cluster, holding synthetic visitors —
   it would not be defensible for production.
2. Pay for a Railway static outbound IP and allow-list that one address instead. Take this
   if the dev database will ever hold real visitor data.
3. Atlas Private Endpoint. Production-grade, needs a paid Atlas tier, and does not apply to
   Railway at all — this is the route for the Azure deployment, not this one.

Whichever you pick, use a **separate cluster or at minimum a separate database and user**
from production. `MONGO_DB=visitor_log_dev` is the cheapest possible protection against a
misdirected connection string, and it costs nothing.

**Do not run the seed against a production database from a laptop.** It is idempotent, but
it promotes `SEED_ADMIN_EMAIL` to `super_admin`, and the credential that can reach dev
should not also reach production.

### 1.2 The Railway API service

In the Railway dashboard, **New → GitHub Repo**, pick this repo, and on its Settings tab
set

| Setting | Value |
| --- | --- |
| Root directory | `backend` |
| Builder | Dockerfile (auto-detected) |
| Public domain | generate one — Vercel reaches it over the internet |
| Health check path | `/health` |

Railway sets `PORT` itself and the image binds it. Do not hardcode a port.

Set `HOST` to `::` if you use Railway's private network. The image defaults to
`0.0.0.0` because asyncio makes an IPv6 bind exclusive, and Azure's health probe
is IPv4-only; a public Railway domain works on the default either way.

### 1.3 Generate the secrets

Two independent values, on your own machine, not in a browser-based generator:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"   # JWT_SECRET
python -c "import secrets; print(secrets.token_urlsafe(48))"   # BADGE_SECRET
```

Rotating `JWT_SECRET` signs everyone out. Rotating `BADGE_SECRET` invalidates every badge
and reference code in circulation, including ones already emailed — an incident-response
step, not routine hygiene. Leaving `BADGE_SECRET` empty makes badges follow the session
key, coupling the two rotations; set both.

With `ENVIRONMENT=production` the app refuses to start if either is missing, too short, or
still the built-in development value. That check exists because a forgeable signing key is
the one misconfiguration that produces no symptom at all: the app comes up, logins work,
and every session cookie and badge code on it can be minted by anyone who has read the
repository.

### 1.4 Set the variables

The full set is in the [reference below](#environment-variable-reference). Two notes that
will otherwise cost you an afternoon:

**List-typed variables are JSON.** `CORS_ORIGINS` and `ALLOWED_HOSTS` are `list[str]` in
pydantic-settings, which parses them as JSON. The value in the Railway field must include
the brackets and the double quotes: `["api-x.up.railway.app"]`. A bare hostname raises a
validation error at startup, not a warning.

**The Atlas connection string is a secret, and it is the whole credential.** Paste the SRV
string from Atlas → Connect → Drivers, with the password substituted in:

```
MONGO_URI=mongodb+srv://vlm_dev:<password>@cluster0.xxxxx.mongodb.net/?retryWrites=true&w=majority
MONGO_DB=visitor_log_dev
```

Do not put the database name in the URI path *and* in `MONGO_DB` — the app selects the
database from `MONGO_DB`, so the URI's path segment is ignored and a mismatch between the
two is a confusing way to find yourself looking at an empty collection. Leave the path
empty as above.

Rotate this by creating a second Atlas user, switching the variable, then deleting the
first: Atlas password changes take effect immediately and will drop the running app's
connections if you edit the user in place.

Because the API now has a public domain, `ALLOWED_HOSTS` is worth setting rather than
leaving open: pin it to the Railway hostname and `TrustedHostMiddleware` installs itself,
which ends Host-header probing against the service. Everything on the API except `/health`,
`/auth/login` and `/public/*` already requires a session, so the exposure is the public
portal's surface plus the login endpoint — the same surface it will have in production.

### 1.5 Deploy and seed

```bash
railway up
```

The first admin, the three starter departments and the published Visitor Registration
template all come from `python -m app.seed`, which is idempotent. On a dev server the
simplest correct thing is to make it part of the start command, so a fresh database is
never a manual step. Settings → Deploy → Custom start command:

```bash
python -m app.seed && uvicorn app.main:app --host :: --port $PORT --proxy-headers --forwarded-allow-ips="*"
```

For Azure production, do not do this — run the seed once as a deliberate release step.
Re-running it there is harmless, but it promotes the seeded account to `super_admin` on
every restart, and that is a privilege change you want to be an event rather than a habit.

Confirm the API before touching Vercel:

```bash
curl https://<railway-api-domain>/health     # {"status":"ok","environment":"production"}
```

## Part 2 — Vercel: the frontend

### 2.1 Import

New Project → import this repo → **Root Directory: `frontend`**. Framework detection picks
up Next.js; leave the build and output settings alone. Vercel does not use
[frontend/Dockerfile](../frontend/Dockerfile) — that image exists for the Azure App Service
path and is kept in sync deliberately.

### 2.2 Two environment variables

| Variable | Value | Scope |
| --- | --- | --- |
| `NEXT_PUBLIC_API_URL` | `/api` | Production, Preview, Development |
| `API_ORIGIN` | `https://<railway-api-domain>` | Production, Preview |

Both are read at **build** time on Vercel: `NEXT_PUBLIC_*` is inlined into the client
bundle, and Vercel compiles `next.config.ts` rewrites into its routing configuration during
the build. Changing either one therefore needs a **redeploy**, not a restart. This is the
one behavioural difference from running the container yourself, where `API_ORIGIN` is read
at server start.

No trailing slash on `API_ORIGIN`. The rewrite destination is `${API_ORIGIN}/:path*`, so a
trailing slash produces `//auth/login` and a 404 that looks like a routing bug.

### 2.3 Point the badge links at Vercel

On the Railway API, `PUBLIC_APP_URL` must be the Vercel domain. It is read from settings
rather than from the request, so it is what every badge link and email points at — wrong
value means badges that open nothing, and nothing else will alert you to it.

## Verification, in this order

Each step fails differently, so a failure tells you where you are.

```bash
curl https://<vercel-domain>/api/health
```

That single request exercises the Vercel edge, the rewrite, the Railway edge and uvicorn.
The two failures are easy to tell apart, which is why this is the first check:

- **A Next.js 404 page** means `API_ORIGIN` was unset at build time, so the rewrite was
  never installed at all. Check the build log, set it, redeploy.
- **500, 502 or `ROUTER_EXTERNAL_TARGET_ERROR`** means the rewrite is installed and Vercel
  tried to proxy, but the destination did not answer. Wrong `API_ORIGIN` value, a trailing
  slash on it, or the Railway service is down.

Then, in a browser with devtools open:

1. Load `/` — the public portal renders and `GET /api/public/form` returns 200.
2. Log in with `SEED_ADMIN_EMAIL`. Inspect the `Set-Cookie` on the response: it must carry
   `HttpOnly`, `Secure` and `SameSite=Lax`.
3. Reload. Still signed in means the cookie travelled, which is the whole point of the
   single-origin layout.
4. Open the audit screen and look at the IP on your own `login` row. **If it is your own
   address, the forwarded-header chain survived two proxies and the rate limiter is keyed
   per visitor. If it is a datacentre address, every visitor shares one bucket** — see
   below.
5. Submit a visit request from the portal, approve it as the admin, and confirm the badge
   renders. This is the path that touches Atlas, blob storage and email in one go.
6. On the portal's photo step, choose a large photo straight off a phone — 4MB or more. It
   should upload successfully: the browser resizes it under the 1MB cap first. Confirm the
   stored file is small on the request's response, and that the badge photo is the right way
   up (the compressor applies EXIF orientation; a sideways badge means it did not run).
7. Try to upload a WEBP or a PDF as the photo. Both must be refused with a message naming
   JPEG and PNG.
8. Upload an attachment close to `MAX_UPLOAD_MB` — see the Vercel ceiling below. Photos are
   not affected by it, being an order of magnitude smaller.
9. As the super admin, open Administration → Photos and press **Run the sweep now**. On a
   fresh deployment it should report nothing past the window. That confirms the retention
   job is wired up before it has anything to delete, which is the only comfortable time to
   find out.

## Two things this topology costs you

### Rate limits are not a security control here

The public portal's defaults are per-visitor: 5 requests/hour, 10 uploads/hour, 20
reference-code lookups/hour. The request now arrives at uvicorn after two proxies, and
`--forwarded-allow-ips="*"` means uvicorn trusts whatever `X-Forwarded-For` says. Two
consequences:

- If the chain does not preserve the client address (step 4 above tells you), all traffic
  lands in one bucket and the first tester of the hour locks out everyone behind them.
- Because the API *does* have a public domain, a client that skips Vercel and calls it
  directly can send its own `X-Forwarded-For` and choose its own bucket. That is the
  weakness [DEPLOYMENT-SECURITY.md](DEPLOYMENT-SECURITY.md) warns about, and on Railway
  there is no fix: the value has to be `*` because Railway's proxy addresses are not
  fixed or published.

So treat IP rate limiting as absent on this deployment, and raise the limits so they do not
obstruct testing:

```
PUBLIC_REQUEST_RATE=200/hour
PUBLIC_UPLOAD_RATE=200/hour
PUBLIC_CODE_RATE=200/hour
```

Azure production is where these become real, because there the ingress is a known,
enumerable set of addresses that `--forwarded-allow-ips` can name.

### Attachment size has a ceiling above the app's own

**Photos are not affected by this.** They are capped at 1MB and resized in the browser
before they leave it, an order of magnitude under any proxy limit. This is about
`MAX_UPLOAD_MB`, which governs attachments and defaults to 10.

Vercel documents a 4.5 MB request-body limit on Vercel Functions; rewrites to an external
origin are handled in the routing layer rather than by a function, so the limit may not
apply to proxied uploads, and Vercel's own documentation does not settle it either way.
Verified separately: proxied requests get a 120-second timeout, which is not a concern at
these sizes.

Rather than reason about it, test it — attach a ~9 MB PDF on the first deploy. If it returns
413 `FUNCTION_PAYLOAD_TOO_LARGE`, set `MAX_UPLOAD_MB=4` on the Railway API so the app
rejects oversized files itself with a field error the visitor can act on, instead of the
proxy rejecting them with an opaque 413. Record which way it went; it changes the answer for
whoever sets up staging.

There is no such ceiling on the Azure path, so this is a dev-server constraint rather than a
product one.

## Environment variable reference

### Railway API

Required. The app will not start, or will not work, without these.

| Variable | Value on the dev server | Notes |
| --- | --- | --- |
| `ENVIRONMENT` | `production` | Turns on the startup secret check, HSTS and `Secure` cookies. "Dev server" describes the data, not the posture. |
| `JWT_SECRET` | 48-byte random | Signs sessions. Rotating logs everyone out. |
| `BADGE_SECRET` | 48-byte random, different | Signs badge codes and visitor reference codes. Rotating invalidates issued badges. |
| `MONGO_URI` | Atlas SRV string, password substituted, no database in the path | The whole credential. See 1.4 for the rotation order. |
| `MONGO_DB` | `visitor_log_dev` | A different name from production, so a misdirected connection string cannot land on real data. |
| `CORS_ORIGINS` | `[]` | JSON. Empty is correct: with the Vercel proxy the browser never makes a cross-origin call. Populate it only if you decide to let the browser call the API directly. |
| `ALLOWED_HOSTS` | `["api-x.up.railway.app"]` | JSON. `TrustedHostMiddleware` only installs itself when this is not `["*"]`. Worth setting now that the API is publicly routed. |
| `AZURE_STORAGE_CONNECTION_STRING` | dev storage account | Not optional. Empty falls back to `.local-blob/` on the container filesystem: visitor photographs, lost on every restart, backed up by nothing. The non-root user in the image makes that fallback fail loudly rather than quietly. |
| `AZURE_BLOB_CONTAINER` | `visitor-files-dev` | Separate container from production. Keep it private. |
| `PUBLIC_APP_URL` | `https://<vercel-domain>` | What badge links and emails point at. Read from settings, not from the request. |
| `SITE_TIMEZONE` | `Asia/Kolkata` | How "3 Aug, 14:30" from a visitor becomes the UTC instant the calendar sorts by. |
| `SEED_ADMIN_EMAIL` | a real address you control | Cannot use `.test`, `.local` or `.internal`; `EmailStr` rejects reserved TLDs. |
| `SEED_ADMIN_PASSWORD` | strong, one-time | Change it from the Users screen after first login. |
| `SEED_ADMIN_NAME` | e.g. `Platform Admin` | |

Optional, with the defaults from [config.py](../backend/app/config.py). Set only what you
mean to change.

| Variable | Default | What it does |
| --- | --- | --- |
| `RESEND_API_KEY` | empty | The test-deployment provider, and it takes precedence over SendGrid — do not set it on a production service. Without a verified Resend domain, `EMAIL_FROM` must be `onboarding@resend.dev` and only the Resend account owner's address is accepted; anything else returns `550` and is logged as a send failure. |
| `SENDGRID_API_KEY` | empty | Production. Both keys empty logs emails instead of sending them, which is often what you want on a dev server. To send: SendGrid → API Keys with *Mail Send* only, and verify the sender in `EMAIL_FROM` — an unverified sender is accepted by the relay and then silently dropped, which looks exactly like the app not sending. |
| `EMAIL_FROM` | `noreply@example.com` | Must be the verified sender. |
| `EMAIL_FROM_NAME` | `Visitor Desk` | |
| `ORG_NAME` | `thinkbridge` | Badge and email branding. |
| `SESSION_HOURS` | `12` | |
| `JWT_ALGORITHM` | `HS256` | No reason to change. |
| `SAS_TTL_MINUTES` | `15` | Read window on blob URLs. The badge email link is deliberately longer (24h) so a visitor can open it on the morning of the visit. |
| `MAX_UPLOAD_MB` | `10` | **Attachments only.** A visitor photograph has its own cap, set on the Photos screen and bounded at 1MB in code. See the Vercel ceiling above. |
| `PHOTO_RETENTION_DAYS` | `90` | **Initial value only.** It seeds the policy row on first read; after that, retention is a runtime setting a super admin owns (Administration → Photos) and this variable is ignored. Changing it on a running deployment does nothing. |
| `PUBLIC_REQUEST_RATE` | `5/hour` | Raise on dev; see above. |
| `PUBLIC_UPLOAD_RATE` | `10/hour` | |
| `PUBLIC_CODE_RATE` | `20/hour` | |
| `DEFAULT_VISIT_MINUTES` | `120` | Offered to an approving admin. |
| `MAX_VISIT_MINUTES` | `1440` | Ceiling for one approval. Extending an active visit is a separate action. |
| `SITE_CLOSE_TIME` | `19:00` | Wall clock in `SITE_TIMEZONE`. Expiry for multiple-entry badges, and the line past which anyone still on site is stamped out — a register that says people never left is worse than no register. |

Set by Railway, do not define: `PORT`.

### Vercel project

| Variable | Value | Notes |
| --- | --- | --- |
| `NEXT_PUBLIC_API_URL` | `/api` | Build-time, inlined into the client bundle. |
| `API_ORIGIN` | `https://<railway-api-domain>` | Build-time on Vercel. No trailing slash. Changing it needs a redeploy. |

Nothing else. No secrets belong here — the frontend holds none, and anything named
`NEXT_PUBLIC_*` is shipped to the browser in plain text by definition.

### MongoDB Atlas

No application variables. What needs to be true of the cluster is in 1.1: a `readWrite`
user scoped to one database, a `_dev` database name distinct from production, and a network
access rule that a platform with dynamic egress can actually satisfy.

Indexes are declared on the Beanie documents and built by `init_beanie` on startup, so
there is nothing to create by hand. On an M0 cluster the first start after adding an index
takes a few seconds longer; that is the index build, not a hang.

## Local check before you push

The backend image builds and runs locally, which is a faster loop than a Railway deploy:

```bash
docker build -t vlm-api ./backend
docker run --rm -p 8000:8000 --env-file backend/.env vlm-api
curl http://localhost:8000/health
```

To exercise the proxy path without deploying, run the frontend the way the container does.
`next start` warns and defers to the standalone server under `output: "standalone"`, so go
straight to `server.js`:

```bash
cd frontend
API_ORIGIN=http://localhost:8000 NEXT_PUBLIC_API_URL=/api npm run build
cp -r public .next/standalone/ && cp -r .next/static .next/standalone/.next/
API_ORIGIN=http://localhost:8000 node .next/standalone/server.js
curl http://localhost:3000/api/health
```

If that returns the health JSON, the rewrite and the client base URL agree and what remains
is platform configuration rather than anything in the code. If it returns 500, the rewrite
is installed but the destination is unreachable — check the backend is up on 8000.

## What changes on Azure App Service

**The frontend moves off Vercel and into a container.**
[frontend/Dockerfile](../frontend/Dockerfile) is already there for this: multi-stage,
`output: "standalone"`, and it bakes `NEXT_PUBLIC_API_URL=/api` at build time so the
Vercel environment variable has no equivalent to forget. Push both images to Azure
Container Registry and run them as Web Apps for Containers. Set `WEBSITES_PORT` to the port
each container listens on; the images bind `::` so both IP stacks are covered.

**Routing.** Two options, and the choice is about the same cookie as before.

The direct translation is to keep the single origin: give only the frontend a custom
domain, restrict the API with access restrictions or a private endpoint so only the
frontend can reach it, and point `API_ORIGIN` at its internal address. Everything above
carries over unchanged, `CORS_ORIGINS` stays empty, and `--forwarded-allow-ips` becomes
defensible again because the API is no longer publicly routable.

The alternative is two hostnames under one registrable domain —
`visitors.example.com` and `api.visitors.example.com`. Those are same-*site*, so the
`SameSite=Lax` cookie still travels, and the browser calls the API directly. That removes
the proxy hop, removes the upload ceiling question, and gives slowapi the visitor's real
address through App Service's `X-Forwarded-For`, restoring per-visitor rate limiting. The
costs are that CORS becomes real configuration
(`CORS_ORIGINS=["https://visitors.example.com"]`, and `allow_credentials=True` means it can
never be a wildcard) and that `--forwarded-allow-ips` must name the App Service front-end
addresses rather than `*`. Take this one if the public portal's rate limits matter, which on
a production visitor register they do.

**Variables that must change, not carry over.** Fresh `JWT_SECRET` and `BADGE_SECRET`; a
production Atlas cluster, user and `MONGO_URI`, with `MONGO_DB=visitor_log`; a production
storage account and container; `PUBLIC_APP_URL` on the real domain; `ALLOWED_HOSTS` on the
real hostname; the public rate limits back to their defaults. Hold all of them in Key Vault
and reference them, rather than in App Service application settings — the set includes a
database credential and two signing keys.

**Atlas network access gets done properly here.** The `0.0.0.0/0` rule that is defensible
on a dev cluster is not defensible on production data. Use a Private Endpoint from the App
Service VNet, which is what the paid Atlas tier is for, and take the dev cluster's open
rule as a thing that exists only because Railway has no static egress to allow-list.

**The seed runs once**, by hand, not on every start. See 1.5.

**Photo retention needs a decision recorded, not just a number set.** The sweep runs and
the window is enforced (see below), but the *value* is a policy choice: how long this
organisation keeps photographs of its visitors, and on what basis. Set it on the Photos
screen before production takes real visitors, and record who decided it — the audit row
captures who changed it and when, which is the evidence a data protection request asks for.

**Still open, and not settled by anything in this document.** Recorded here because a
deployment runbook is where these otherwise get forgotten:

- The retention sweep is an in-process task, so with more than one App Service instance
  every instance sweeps. That is harmless — the work is idempotent and delete-if-present —
  but it is wasted, and it means the sweep stops if the app is scaled to zero. Move to a
  single scheduled trigger against `POST /photo-policy/purge` if either matters.
- FastAPI serves `/docs`, `/redoc` and `/openapi.json` unauthenticated. Useful on a dev
  server, an unnecessary disclosure on a public production API — `FastAPI(docs_url=None,
  redoc_url=None, openapi_url=None)` when `settings.is_prod`, if you want it gone.
