# Deploying to Azure App Service

Two Linux containers in one App Service plan: the Next.js frontend and the FastAPI
backend. Straight-line steps, with the reasoning where a step is not obvious.

```
browser ──► <web>.azurewebsites.net ──► /api/* rewrite ──► <api>.azurewebsites.net ──► Mongo
                                                                      │
                                                                      └──► Azure Blob
```

**Container deployment, not code deployment.** App Service has two modes and only one of them
works here. Do not point it at this repository and let it build: App Service's Oryx builder
reads `pyproject.toml` and `package.json`, infers a build and a start command, and gets both
wrong. The backend installs with `uv sync --frozen` against a lockfile Oryx does not read, and
the frontend runs `.next/standalone/server.js`, which only exists because
[frontend/next.config.ts](../frontend/next.config.ts) sets `output: "standalone"`. Deployment
appears to succeed and the container then fails at runtime.

Build the two images yourself ([Part 4](#part-4--build-and-push-the-images)) and give App
Service an image reference ([Part 5](#part-5--the-two-web-apps)). In the portal that is
**Deployment Center → Container registry**, not **Code**; on the CLI it is
`--deployment-container-image-name`. Both Dockerfiles are used unchanged — there is no startup
command to write and nothing about the repository layout to work around. If you would rather
run one command than transcribe three parts, use
[scripts/deploy-azure.sh](../scripts/deploy-azure.sh).

**One origin in the browser, deliberately.** The session is a `SameSite=Lax` cookie
([backend/app/auth.py](../backend/app/auth.py)). Lax means the browser will not attach it
to a cross-site request, and `<web>.azurewebsites.net` and `<api>.azurewebsites.net` are
different sites — a direct browser→API call would log in and then 401 on everything after.
The rewrite in [frontend/next.config.ts](../frontend/next.config.ts) proxies `/api` from
the frontend's own origin, which fixes that and removes CORS from the deployment entirely.

Most of what used to be an environment variable is now a setting inside the app. There are
**twelve** app settings on the API and two on the web app; everything else — the site's
name, timezone, closing time, visit lengths, session length, upload caps, which emails go
out, photo retention — is on the **Settings** screen, changed by a super admin with no
redeploy. See [Part 8](#part-8--what-you-set-in-the-app-not-in-azure).

## Part 0 — What you need

- An Azure subscription, and `az` logged in (`az login`).
- Docker locally, to build the two images.
- A Mongo database ([Part 2](#part-2--the-database)) and a storage account
  ([Part 3](#part-3--blob-storage)).

```bash
# Names used throughout. Pick your own; App Service hostnames are globally unique.
RG=visitor-log-rg
LOC=centralindia
PLAN=visitor-log-plan
ACR=visitorlogacr            # 5-50 alphanumerics, no hyphens
API=visitor-log-api
WEB=visitor-log-web

az group create --name $RG --location $LOC
```

## Part 1 — The App Service plan

```bash
az appservice plan create --resource-group $RG --name $PLAN \
  --is-linux --sku B1
```

**B1 is the floor, not a preference.** The photo-retention sweep is a daily loop started
by the app's lifespan ([backend/app/services/photos.py](../backend/app/services/photos.py)),
not a cron job or a separate service. It only runs while the container is running, and
**Always On** — the setting that keeps it running — does not exist below B1. On the free
tier the app unloads when idle, visitor photographs then outlive their retention window,
and that is a data-protection problem before it is a disk problem.

Use P0v3 or better if this is going to carry real traffic; see
[Scaling out](#scaling-out-read-this-before-you-set-instance-count-above-1) first.

## Part 2 — The database

**MongoDB Atlas** is the tested path. Follow
[DEPLOYMENT-RAILWAY.md §1.1](DEPLOYMENT-RAILWAY.md#11-the-atlas-cluster) unchanged, with
one Azure-specific note: App Service does not give you a single stable egress IP on a
shared plan, so either allow `0.0.0.0/0` on the Atlas access list and treat the database
user's password as the entire credential, or use VNet integration with a NAT gateway and
allow only its address. If you allow `0.0.0.0/0`, make the password long and rotate it by
creating a second user and switching `MONGO_URI` rather than editing the first in place.

If it must be Azure-native, use **Azure Cosmos DB for MongoDB (vCore)**. Do not use the
RU-based Cosmos MongoDB API: this app is Beanie 2 on the native async driver, it creates
its own compound indexes at start-up ([backend/app/models.py](../backend/app/models.py))
and the reporting endpoints use aggregation pipelines. The RU API's 4.2 wire compatibility
does not cover all of that, and what breaks breaks at start-up or on the audit screen
rather than in the connection.

## Part 3 — Blob storage

Visitor photographs and rendered badges live in Blob Storage. This is not optional: an App
Service container filesystem is replaced on every restart and deploy, and the local-disk
fallback in [backend/app/services/storage.py](../backend/app/services/storage.py) exists
for local development only.

```bash
SA=visitorlogstore$RANDOM
az storage account create --resource-group $RG --name $SA \
  --location $LOC --sku Standard_LRS --min-tls-version TLS1_2 \
  --allow-blob-public-access false

az storage container create --account-name $SA --name visitor-files \
  --auth-mode login

az storage account show-connection-string --resource-group $RG --name $SA --output tsv
```

`--allow-blob-public-access false` matters. The app serves every file through a
short-lived SAS URL; a container that is publicly readable would make those URLs
decorative.

## Part 4 — Build and push the images

```bash
az acr create --resource-group $RG --name $ACR --sku Basic --admin-enabled true
az acr login --name $ACR

docker build -t $ACR.azurecr.io/visitor-api:1 backend
docker build -t $ACR.azurecr.io/visitor-web:1 frontend
docker push $ACR.azurecr.io/visitor-api:1
docker push $ACR.azurecr.io/visitor-web:1
```

Tag with a version, never only `latest`. App Service caches by digest and a re-pushed
`latest` is the classic "I deployed and nothing changed".

The web image bakes `NEXT_PUBLIC_API_URL=/api` at build time — `NEXT_PUBLIC_*` is inlined
into the client bundle, not read at runtime. That relative value is the same in every
environment, which is why there is no per-deploy build argument to get wrong.

## Part 5 — The two web apps

```bash
az webapp create --resource-group $RG --plan $PLAN --name $API \
  --deployment-container-image-name $ACR.azurecr.io/visitor-api:1
az webapp create --resource-group $RG --plan $PLAN --name $WEB \
  --deployment-container-image-name $ACR.azurecr.io/visitor-web:1

# Let App Service pull from ACR with a managed identity rather than admin credentials.
az webapp identity assign --resource-group $RG --name $API
az webapp identity assign --resource-group $RG --name $WEB
ACR_ID=$(az acr show --name $ACR --query id --output tsv)
for APP in $API $WEB; do
  PRINCIPAL=$(az webapp identity show --resource-group $RG --name $APP --query principalId --output tsv)
  az role assignment create --assignee $PRINCIPAL --role AcrPull --scope $ACR_ID
  az webapp config set --resource-group $RG --name $APP --generic-configurations '{"acrUseManagedIdentityCreds": true}'
done
```

Then, for both apps:

```bash
for APP in $API $WEB; do
  az webapp config set --resource-group $RG --name $APP \
    --always-on true --min-tls-version 1.2 --http20-enabled true
  az webapp update --resource-group $RG --name $APP --https-only true
done

az webapp config set --resource-group $RG --name $API --health-check-path "/health"
```

### Ports — the one that wastes an afternoon

Both containers read `PORT` and default to 8000 (API) and 3000 (web). App Service decides
where to route with `WEBSITES_PORT`. If the platform's injected `PORT` and your
`WEBSITES_PORT` disagree, the container starts happily, listens on one port, and the
platform health-checks another: you get a 504 with clean application logs.

Pin both, so nothing is left to a default:

```bash
az webapp config appsettings set --resource-group $RG --name $API \
  --settings PORT=8000 WEBSITES_PORT=8000
az webapp config appsettings set --resource-group $RG --name $WEB \
  --settings PORT=3000 WEBSITES_PORT=3000
```

## Part 6 — App settings

Generate the two secrets on your own machine, not in a browser generator:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"   # JWT_SECRET
python -c "import secrets; print(secrets.token_urlsafe(48))"   # BADGE_SECRET
```

With `ENVIRONMENT=production` the app **refuses to start** if either is missing, too short
or still the built-in development value. That check exists because a forgeable signing key
is the one misconfiguration with no visible symptom: the app comes up, logins work, and
every session cookie and badge code on it can be minted by anyone who has read the repo.

### The API

| Setting | Value |
| --- | --- |
| `ENVIRONMENT` | `production` |
| `JWT_SECRET` | from above |
| `BADGE_SECRET` | from above |
| `MONGO_URI` | the Atlas SRV string, password substituted, **no database in the path** |
| `MONGO_DB` | `visitor_log` |
| `ALLOWED_HOSTS` | `["<api>.azurewebsites.net"]` — JSON, see below |
| `CORS_ORIGINS` | `["https://<web>.azurewebsites.net"]` — JSON |
| `PUBLIC_APP_URL` | `https://<web>.azurewebsites.net`. Every badge QR code and every email link is built from this. Wrong here means a thousand dead links you cannot recall |
| `AZURE_STORAGE_CONNECTION_STRING` | from [Part 3](#part-3--blob-storage) |
| `SENDGRID_API_KEY` | a key with the **Mail Send** permission only. App Service allows outbound 587, so the SMTP path works here — unlike Render, where it silently times out |
| `EMAIL_FROM` | a sender verified in SendGrid. An unverified sender is accepted and then dropped, which looks exactly like the app not sending |
| `PORT` / `WEBSITES_PORT` | `8000`, from [Part 5](#ports--the-one-that-wastes-an-afternoon) |

Optional, and only for the first boot: `SEED_ADMIN_EMAIL`, `SEED_ADMIN_PASSWORD`,
`SEED_ADMIN_NAME`, plus `SITE_TIMEZONE` if the site is not on `Asia/Kolkata`
([Part 8](#part-8--what-you-set-in-the-app-not-in-azure) explains why those are one-time).

`RESEND_API_KEY` is the alternative to SendGrid and goes over HTTPS instead of SMTP. Do not
set both: Resend wins if you do, and its sandbox refuses every recipient except the account
owner's own address.

```bash
az webapp config appsettings set --resource-group $RG --name $API --settings \
  ENVIRONMENT=production \
  JWT_SECRET='...' \
  BADGE_SECRET='...' \
  MONGO_URI='mongodb+srv://...' \
  MONGO_DB=visitor_log \
  ALLOWED_HOSTS='["'$API'.azurewebsites.net"]' \
  CORS_ORIGINS='["https://'$WEB'.azurewebsites.net"]' \
  PUBLIC_APP_URL="https://$WEB.azurewebsites.net" \
  AZURE_STORAGE_CONNECTION_STRING='...' \
  SENDGRID_API_KEY='...' \
  EMAIL_FROM='visitors@yourdomain.com'
```

**`ALLOWED_HOSTS` and `CORS_ORIGINS` are JSON**, brackets and double quotes included. A
bare hostname is a start-up error, not a warning. In the portal's Application settings
blade, paste `["visitor-log-api.azurewebsites.net"]` exactly like that.

Put the secrets in Key Vault and reference them if you have a vault:
`@Microsoft.KeyVault(SecretUri=https://<vault>.vault.azure.net/secrets/jwt-secret/)`. App
Service resolves those at start-up with the app's managed identity, so no secret sits in
the configuration blade where anyone with Reader can see it.

### The web app

| Setting | Value |
| --- | --- |
| `PORT` / `WEBSITES_PORT` | `3000` |

```bash
az webapp config appsettings set --resource-group $RG --name $WEB --settings \
  PORT=3000 WEBSITES_PORT=3000
```

**`API_ORIGIN` is not an app setting.** It is a Docker build argument, and this is the one
piece of this deployment that cannot be corrected after the image is built:

```bash
docker build --build-arg API_ORIGIN="https://$(az webapp show -g $RG -n $API \
  --query defaultHostName -o tsv)" --tag $ACR.azurecr.io/visitor-web:1 frontend
```

`next build` evaluates the `rewrites()` in `next.config.ts` and freezes the result into
`.next/routes-manifest.json`; `output: "standalone"` ships no `next.config` at all, so the
running server has nothing to re-read the variable from. Set it in the portal and it will
sit there looking correct while every `/api/*` request is answered by the Next 404 page —
pages render, the API is healthy, and login fails with `Not Found`. The Dockerfile refuses
to build without it for that reason.

No trailing slash: the rewrite destination is `${API_ORIGIN}/:path*`, so one stray slash
turns every API call into `//auth/login`. `next.config.ts` strips them defensively.

Use the **full default hostname**, suffix and region included —
`visitor-api-a1b2c3d4.southindia-01.azurewebsites.net`. App Service no longer hands out a
bare `<name>.azurewebsites.net`; that form does not resolve, and the same applies to
`ALLOWED_HOSTS`, `CORS_ORIGINS` and `PUBLIC_APP_URL` on the API. Read it with
`az webapp show -g $RG -n $API --query defaultHostName -o tsv` rather than composing it.

> Every app-setting change restarts the app. Batch them; do not save one at a time on a
> deployment that is serving people.

## Part 7 — Seed the database

The first admin, the starter departments and the published Visitor Registration template
come from `python -m app.seed`, which is idempotent. The API image has no SSH server, so
run it against the same database from your own machine:

```bash
docker run --rm \
  -e MONGO_URI='mongodb+srv://...' -e MONGO_DB=visitor_log \
  -e SEED_ADMIN_EMAIL='you@yourdomain.com' \
  -e SEED_ADMIN_PASSWORD='<a real password>' \
  -e SEED_ADMIN_NAME='Platform Admin' \
  $ACR.azurecr.io/visitor-api:1 python -m app.seed
```

The alternative is **Configuration → General settings → Startup Command** set to
`sh -c "python -m app.seed && uvicorn app.main:app --host :: --port 8000 --proxy-headers --forwarded-allow-ips='*'"`,
then removing it again. Do not leave that in place: it re-promotes the seeded account to
`super_admin` on every restart, and that should be an event, not a habit.

**Change the seeded password at first login.**

## Part 8 — What you set in the app, not in Azure

This is the part that used to be environment variables. Sign in as the super admin and open
**Settings**:

| Section | What it holds |
| --- | --- |
| **Site** | Organisation name (printed on every badge), timezone, closing time, default and maximum visit length, attachment size limit, how long staff stay signed in |
| **Emails** | Which of the four automated emails go out, and whether delivery is configured at all |
| **Visitor photos** | Maximum stored photo size, retention window, the automatic-delete switch, and a button to run the sweep now |

Changes take effect immediately and are written to the audit log with who made them. No
redeploy, no restart, and no App Service role needed for the person making them.

A handful of the corresponding environment variables still exist, and are **read once** —
they seed those rows the first time the platform starts and are ignored afterwards:
`SITE_TIMEZONE`, `SITE_CLOSE_TIME`, `ORG_NAME`, `DEFAULT_VISIT_MINUTES`,
`MAX_VISIT_MINUTES`, `MAX_UPLOAD_MB`, `SESSION_HOURS`, `PHOTO_RETENTION_DAYS`. Setting one
on a running deployment does nothing, which is the trap: change it on the screen.

`SITE_TIMEZONE` is still validated at start-up — the app refuses to boot on a zone name it
cannot resolve, because a bad one used to surface only as a 500 on the first submission
while logins and every list read kept working.

## Verification, in this order

Each step fails differently, so a failure tells you where you are.

```bash
curl https://$API.azurewebsites.net/health         # the app is up, no database involved
curl https://$API.azurewebsites.net/public/form    # proves Mongo: the published template
curl https://$WEB.azurewebsites.net/api/health     # the rewrite lands on the right path
```

The third one distinguishes the two ways the proxy fails, and they look identical in a
browser:

- **An HTML 404 page** (Next's own, `content-type: text/html`) — the web image was built
  without `API_ORIGIN`, so no rewrite exists. Nothing was proxied at all. Rebuild with the
  build argument; no app setting or restart will fix it.
- **`404 {"detail":"Not Found"}`** — the rewrite reached the API at the wrong path, almost
  always a trailing slash on `API_ORIGIN` making `//health`. Confirm by requesting
  `//health` on the API directly; same 404.
- **502 or 504** — the rewrite exists and its destination did not answer. Wrong hostname,
  usually a composed `<name>.azurewebsites.net` instead of the real default hostname.

A 504 on the first, with nothing in the application log, is the port mismatch from
[Part 5](#ports--the-one-that-wastes-an-afternoon).

Then in a browser:

1. Sign in at `https://<web>.azurewebsites.net/login`. A login that succeeds and then 401s
   on the next screen means the browser is talking to the API directly — the web image was
   built without `NEXT_PUBLIC_API_URL=/api`.
2. Open **Settings** and set the timezone and closing time. The timezone field shows the
   current time in the zone you typed; if it does not, the name is wrong.
3. Submit a request on the public portal, as a visitor would.
4. Check that the department's approvers got the "awaiting approval" email, and the visitor
   got their acknowledgement. If Settings → Emails says delivery is not configured, the
   provider key is missing — that one is an app setting, not a screen.
5. Approve it, open the badge PDF from the email, and check the QR code opens the check-in
   screen. If it opens nothing, `PUBLIC_APP_URL` is wrong.
6. Check in with the reference code on the portal, then check out.

## Operating notes

### The public portal's limits, and the one thing to verify

The portal is the only surface on the internet that writes without a session, and one
request there sends an acknowledgement to an address the caller typed plus an alert to every
admin of the department they picked. Four things bound that; three need nothing from you,
and one is a two-minute check you should not skip.

**The check.** Per-IP throttling is keyed on the address the App Service front end observed,
taken from the rightmost `X-Forwarded-For` entry
([backend/app/ratelimit.py](../backend/app/ratelimit.py)). That is correct for a single
appending proxy, which is what App Service is — but it is a claim about your topology, not a
fact about the code, and it is worth confirming once rather than assuming for a year:

1. Submit a request from the portal.
2. As the super admin, read the newest row in the audit trail. `ip` must be your public
   address, not `169.254.*` and not `127.0.0.1`.
3. Send one yourself with `X-Forwarded-For: 1.2.3.4` and confirm the recorded address does
   **not** change.

If you later put Azure Front Door or a CDN in front of the API, this stops holding — the
rightmost entry becomes the middle hop. See
[DEPLOYMENT-SECURITY.md](DEPLOYMENT-SECURITY.md#who-the-app-thinks-you-are) for what to
change.

**The three that need nothing.** A per-address quota and an exact-duplicate collapse, a
two-stage hourly ceiling, and per-recipient caps on outbound mail. All are counted in the
database or in process, none depends on the caller's address, and all ship with working
defaults. Their variables are documented in
[backend/.env.example](../backend/.env.example) under *Public portal abuse limits*; the only
one worth setting deliberately is `PUBLIC_HOURLY_CEILING`, because a stranger can trip it for
an hour and it needs headroom over your real traffic.

Two behaviours to recognise before you think they are bugs. Past half the ceiling the portal
keeps recording requests and stops emailing about them, which shows up as requests appearing
on the dashboard with no alert — there is a `public_notifications_suppressed` audit row for
each. And the live visitor form cannot be saved without a required email field: the badge is
emailed, and every per-address limit is keyed on that answer.

### Cost, and why not Container Apps

Container Apps is the obvious alternative — the same two images, no App Service quirks — and
it is regularly proposed for exactly that reason. It is also two to five times the bill for
this application, because the feature that makes it cheap is one this app cannot use.

Container Apps is inexpensive when it scales to zero. Scale to zero here and the daily
photo-retention sweep stops running: it is an `asyncio` loop started in the app's lifespan
([backend/app/services/photos.py](../backend/app/services/photos.py)), not a cron job, so
visitor photographs outlive their retention window — a data-protection problem before it is a
disk one. In-flight email goes with it; sends are fire-and-forget with no queue and no retry
([backend/app/services/email.py](../backend/app/services/email.py)). That forces
`minReplicas: 1`, which bills continuously, which was the whole saving. It is the same
constraint that makes B1 the floor here ([Part 1](#part-1--the-app-service-plan)).

Order-of-magnitude monthly figures, USD, one region, light traffic. Check the Azure pricing
calculator before putting a number in front of anyone who approves budgets:

| | ~USD/month |
| --- | --- |
| App Service B1 Linux, **both apps on one plan** | ~13 |
| Container Apps, 2 apps × `minReplicas: 1`, 0.25 vCPU / 0.5 GiB | ~30–40 |
| Container Apps, 2 apps × `minReplicas: 1`, 0.5 vCPU / 1 GiB | ~55–75 |

App Service bills the **plan**, not the app. The second web app on an existing plan is free,
and that is most of the difference. The two containers then share one vCPU and 1.75 GB, which
is ample for a lobby's traffic and is the same hardware either way.

Container Apps would also cost the tested mail path. App Service permits outbound port 587,
which is why `SENDGRID_API_KEY` is the documented default ([Part 6](#part-6--app-settings));
egress on 587 is unverified on Container Apps, as it is blocked outright on some container
hosts ([backend/app/config.py](../backend/app/config.py)), so a move would mean switching to
`RESEND_API_KEY` over HTTPS and re-verifying delivery.

One thing genuinely argues for Container Apps: with a NAT gateway it gives a single stable
egress address, which is a cleaner answer to Mongo Atlas IP allow-listing than App Service's
shared outbound ranges ([Part 2](#part-2--the-database)). Worth it if a security review will
not accept `0.0.0.0/0` and VNet integration is unwelcome. Not worth it for tidiness.

### Scaling out — read this before you set instance count above 1

The site settings are cached in each worker process and refreshed when that process serves
a read of them or restarts ([backend/app/models.py](../backend/app/models.py), `site()`).
With one instance that is invisible. With several, a change a super admin saves is served
by one instance and the others keep the old value until they next read the row — so closing
time could differ between two requests a second apart.

Until that is replaced with a change stream, either keep the instance count at 1 (the
photo sweep also runs per instance, so several instances means several redundant sweeps) or
**restart the app after changing settings**. The plan can be scaled up freely; it is
scaling *out* that has this caveat.

### Logs

```bash
az webapp log config --resource-group $RG --name $API \
  --docker-container-logging filesystem --application-logging filesystem --level information
az webapp log tail --resource-group $RG --name $API
```

Email failures, the retention sweep's summary and every refused upload land here. Nothing
in this app raises on a failed send — a dead mail server must not fail a visit request
somebody just submitted — so the log is the only place a delivery problem shows up.

### Locking the API down

The API is on a public hostname because the frontend proxies to it over the internet. If
that is not acceptable, put both apps on a VNet, use private endpoints, and add an access
restriction on the API allowing only the web app's outbound addresses:

```bash
az webapp show --resource-group $RG --name $WEB --query possibleOutboundIpAddresses --output tsv
```

Those addresses change when the plan is scaled or moved, which is why this is a deliberate
choice with a maintenance cost rather than a default.

The other way is to collapse the two web apps into one, with the frontend as the main
container and the API as a **sidecar** listening on `localhost:8000`. The API then has no
public hostname at all, `API_ORIGIN` becomes `http://localhost:8000`, `CORS_ORIGINS` stops
mattering, and the health-check path can be `/api/health` — one probe that proves the
frontend, the rewrite and the API together. It costs the same single B1, because the plan is
what is billed.

It is not the default here for one dull reason: a sidecar does not inherit the app's settings
the way the main container does, so all twelve API settings from
[Part 6](#part-6--app-settings) have to be mapped into the sidecar's own environment by hand,
and that is twelve more chances to typo a connection string. The latency saving over an
in-region hop on a keep-alive connection is a couple of milliseconds and is not the reason to
do it. Do it when you want the API off the public internet without taking on VNet
integration.

### Redeploying

```bash
docker build -t $ACR.azurecr.io/visitor-api:2 backend && docker push $ACR.azurecr.io/visitor-api:2
az webapp config container set --resource-group $RG --name $API \
  --container-image-name $ACR.azurecr.io/visitor-api:2
```

For zero-downtime, add a staging slot on a plan that supports them, deploy there, verify
`/health`, then swap. App settings are slot-specific unless you mark them sticky — mark
`MONGO_URI` and the secrets sticky, or a swap will point staging's configuration at
production traffic.
