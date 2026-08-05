# Deploying to Azure App Service

Two Linux containers in one App Service plan: the Next.js frontend and the FastAPI
backend. Straight-line steps, with the reasoning where a step is not obvious.

```
browser ──► <web>.azurewebsites.net ──► /api/* rewrite ──► <api>.azurewebsites.net ──► Mongo
                                                                      │
                                                                      └──► Azure Blob
```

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
redeploy. See [Part 7](#part-7--what-you-set-in-the-app-not-in-azure).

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
([Part 7](#part-7--what-you-set-in-the-app-not-in-azure) explains why those are one-time).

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
| `API_ORIGIN` | `https://<api>.azurewebsites.net` — **no trailing slash** |
| `PORT` / `WEBSITES_PORT` | `3000` |

```bash
az webapp config appsettings set --resource-group $RG --name $WEB --settings \
  API_ORIGIN="https://$API.azurewebsites.net" PORT=3000 WEBSITES_PORT=3000
```

No trailing slash on `API_ORIGIN`: the rewrite destination is `${API_ORIGIN}/:path*`, and
one stray slash turns every API call into `//auth/login` and a 404 that reads as a routing
bug. `next.config.ts` strips trailing slashes defensively, but the value is read at
**start-up**, so changing it needs a restart.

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

A `404 {"detail":"Not Found"}` on the third while the first two are fine means the rewrite
reached the API at the wrong path — almost always a trailing slash on `API_ORIGIN`, making
`//health`. Confirm by requesting `//health` on the API directly; same 404.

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
