#!/usr/bin/env bash
#
# Deploy both containers to Azure App Service. This is Parts 4, 5 and 6 of
# docs/DEPLOYMENT-AZURE.md in one idempotent run -- read that document first, it explains
# why each setting is what it is. Re-running with the same TAG is safe.
#
#   usage:  scripts/deploy-azure.sh [TAG]
#
# TAG defaults to a UTC timestamp. Never "latest": App Service caches by digest, so a
# re-pushed tag is the classic "I deployed and nothing changed".
#
# Secrets are read from the environment and never written to this file, echoed, or logged.
# Set them in your shell, or source a file you keep out of git:
#
#   export JWT_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(48))")
#   export BADGE_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(48))")
#   export MONGO_URI='mongodb+srv://...'            # no database in the path
#   export AZURE_STORAGE_CONNECTION_STRING='...'
#   export SENDGRID_API_KEY='...'                   # or RESEND_API_KEY, not both
#   export EMAIL_FROM='visitors@yourdomain.com'
#
set -euo pipefail

# Names from docs/DEPLOYMENT-AZURE.md Part 0. App Service hostnames are globally unique,
# so API and WEB will need to be yours.
RG=${RG:-visitor-log-rg}
LOC=${LOC:-centralindia}
PLAN=${PLAN:-visitor-log-plan}
SKU=${SKU:-B1}
ACR=${ACR:-visitorlogacr}
API=${API:-visitor-log-api}
WEB=${WEB:-visitor-log-web}
MONGO_DB=${MONGO_DB:-visitor_log}

TAG=${1:-$(date -u +%Y%m%d%H%M%S)}
REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

say() { printf '\n==> %s\n' "$*"; }

# ---------------------------------------------------------------------------------------
# Preflight. Fail here, with everything that is wrong, rather than half-deploying.
# ---------------------------------------------------------------------------------------

missing=()
for var in JWT_SECRET BADGE_SECRET MONGO_URI AZURE_STORAGE_CONNECTION_STRING EMAIL_FROM; do
  [[ -n ${!var:-} ]] || missing+=("$var")
done

# One mail provider. The app picks Resend when both are present, and Resend's sandbox
# refuses every recipient but the account owner -- which looks exactly like mail not working.
if [[ -n ${SENDGRID_API_KEY:-} && -n ${RESEND_API_KEY:-} ]]; then
  echo "error: set SENDGRID_API_KEY or RESEND_API_KEY, not both -- Resend would win silently." >&2
  exit 1
fi
if [[ -z ${SENDGRID_API_KEY:-} && -z ${RESEND_API_KEY:-} ]]; then
  missing+=("SENDGRID_API_KEY (or RESEND_API_KEY)")
fi

# The app refuses to start in production on a short or default signing key, because a
# forgeable key is the one misconfiguration with no visible symptom. Catch it here instead.
for var in JWT_SECRET BADGE_SECRET; do
  v=${!var:-}
  if [[ -n $v && ${#v} -lt 32 ]]; then
    echo "error: $var is ${#v} characters; production requires at least 32." >&2
    exit 1
  fi
done

if ((${#missing[@]})); then
  echo "error: these must be set in the environment before deploying:" >&2
  printf '  - %s\n' "${missing[@]}" >&2
  echo "See the header of this script, and docs/DEPLOYMENT-AZURE.md Part 6." >&2
  exit 1
fi

command -v az >/dev/null || { echo "error: the az CLI is not on PATH." >&2; exit 1; }
command -v docker >/dev/null || { echo "error: docker is not on PATH." >&2; exit 1; }
az account show >/dev/null 2>&1 || { echo "error: not logged in -- run 'az login'." >&2; exit 1; }

# ---------------------------------------------------------------------------------------
# Registry and plan. Every create here is a no-op when the resource already exists.
# ---------------------------------------------------------------------------------------

say "Resource group $RG in $LOC"
az group create --name "$RG" --location "$LOC" --output none

say "Container registry $ACR"
# No --admin-enabled: the web apps pull with a managed identity below, so admin credentials
# would be a second, longer-lived way in that nothing uses.
az acr create --resource-group "$RG" --name "$ACR" --sku Basic --output none 2>/dev/null \
  || echo "    already exists"
LOGIN_SERVER=$(az acr show --name "$ACR" --query loginServer --output tsv)

say "App Service plan $PLAN ($SKU, Linux)"
# B1 is the floor. Always On does not exist below it, and without Always On the container
# unloads when idle -- which stops the in-process photo-retention sweep.
az appservice plan create --resource-group "$RG" --name "$PLAN" \
  --is-linux --sku "$SKU" --output none

# ---------------------------------------------------------------------------------------
# The API image only. The web image needs the API's real hostname as a build argument --
# `next build` freezes the /api rewrite into the bundle and the running container never
# re-reads API_ORIGIN -- and App Service only reveals that hostname once the app exists.
# So the web image is built further down, after the API is deployed.
# ---------------------------------------------------------------------------------------

say "Building the API image at tag $TAG"
az acr login --name "$ACR" --output none
docker build --tag "$LOGIN_SERVER/visitor-api:$TAG" "$REPO_ROOT/backend"
docker push "$LOGIN_SERVER/visitor-api:$TAG"

# ---------------------------------------------------------------------------------------
# The two web apps.
# ---------------------------------------------------------------------------------------

deploy_app() {
  local name=$1 image=$2
  if az webapp show --resource-group "$RG" --name "$name" --output none 2>/dev/null; then
    say "Updating $name to $image"
    az webapp config container set --resource-group "$RG" --name "$name" \
      --container-image-name "$image" --output none
  else
    say "Creating $name from $image"
    az webapp create --resource-group "$RG" --plan "$PLAN" --name "$name" \
      --deployment-container-image-name "$image" --output none
  fi

  az webapp identity assign --resource-group "$RG" --name "$name" --output none
  local principal acr_id existing
  principal=$(az webapp identity show --resource-group "$RG" --name "$name" \
    --query principalId --output tsv)
  acr_id=$(az acr show --name "$ACR" --query id --output tsv)
  existing=$(az role assignment list --assignee "$principal" --scope "$acr_id" \
    --role AcrPull --query "[0].id" --output tsv 2>/dev/null || true)
  if [[ -z $existing ]]; then
    az role assignment create --assignee "$principal" --role AcrPull --scope "$acr_id" \
      --output none
  fi
  az webapp config set --resource-group "$RG" --name "$name" \
    --generic-configurations '{"acrUseManagedIdentityCreds": true}' --output none

  az webapp config set --resource-group "$RG" --name "$name" \
    --always-on true --min-tls-version 1.2 --http20-enabled true --output none
  az webapp update --resource-group "$RG" --name "$name" --https-only true --output none
}

deploy_app "$API" "$LOGIN_SERVER/visitor-api:$TAG"

# Ask App Service for the hostname rather than composing one. A bare
# <name>.azurewebsites.net does not resolve any more: the platform appends a per-app suffix
# and a region, e.g. visitor-api-a1b2c3d4.southindia-01.azurewebsites.net.
API_HOST=$(az webapp show --resource-group "$RG" --name "$API" \
  --query defaultHostName --output tsv)

# No trailing slash: the rewrite destination is "${API_ORIGIN}/:path*", so one stray slash
# turns every call into //auth/login and a 404 that reads as a routing bug. The Dockerfile
# refuses to build without this argument, because an image built without it answers the
# Next 404 page to every API call while still serving its pages perfectly.
say "Building the web image at tag $TAG against https://$API_HOST"
docker build --build-arg "API_ORIGIN=https://$API_HOST" \
  --tag "$LOGIN_SERVER/visitor-web:$TAG" "$REPO_ROOT/frontend"
docker push "$LOGIN_SERVER/visitor-web:$TAG"

deploy_app "$WEB" "$LOGIN_SERVER/visitor-web:$TAG"
WEB_HOST=$(az webapp show --resource-group "$RG" --name "$WEB" \
  --query defaultHostName --output tsv)

az webapp config set --resource-group "$RG" --name "$API" \
  --health-check-path "/health" --output none

# ---------------------------------------------------------------------------------------
# App settings, batched -- every change restarts the app, so this is one call each.
#
# The API's settings go in via a 0600 temporary file rather than command arguments, to keep
# the connection strings and signing keys out of the process table.
# ---------------------------------------------------------------------------------------

# Escape for a JSON string literal. These values are connection strings, URIs and
# base64url secrets; backslash and double quote are the only characters that occur.
json_escape() {
  local s=${1//\\/\\\\}
  printf '%s' "${s//\"/\\\"}"
}

settings_file=$(umask 077 && mktemp)
trap 'rm -f "$settings_file"' EXIT

{
  printf '['
  printf '{"name":"ENVIRONMENT","value":"production"}'
  printf ',{"name":"JWT_SECRET","value":"%s"}' "$(json_escape "$JWT_SECRET")"
  printf ',{"name":"BADGE_SECRET","value":"%s"}' "$(json_escape "$BADGE_SECRET")"
  printf ',{"name":"MONGO_URI","value":"%s"}' "$(json_escape "$MONGO_URI")"
  printf ',{"name":"MONGO_DB","value":"%s"}' "$(json_escape "$MONGO_DB")"
  # ALLOWED_HOSTS and CORS_ORIGINS are parsed as JSON lists by pydantic-settings. A bare
  # hostname is a start-up error, not a warning -- hence the brackets and inner quotes.
  # The real hostnames, suffix and region included. A composed <name>.azurewebsites.net is
  # not the host the browser sends, so ALLOWED_HOSTS would reject every request as an
  # invalid host header.
  printf ',{"name":"ALLOWED_HOSTS","value":"[\\"%s\\"]"}' "$API_HOST"
  printf ',{"name":"CORS_ORIGINS","value":"[\\"https://%s\\"]"}' "$WEB_HOST"
  # Every badge QR code and email link is built from this. Wrong here means dead links
  # already in people's inboxes, which no redeploy recalls.
  printf ',{"name":"PUBLIC_APP_URL","value":"https://%s"}' "$WEB_HOST"
  printf ',{"name":"AZURE_STORAGE_CONNECTION_STRING","value":"%s"}' \
    "$(json_escape "$AZURE_STORAGE_CONNECTION_STRING")"
  printf ',{"name":"EMAIL_FROM","value":"%s"}' "$(json_escape "$EMAIL_FROM")"
  # if/fi rather than `[[ ... ]] &&`, which under `set -e` exits the script when the test
  # is false instead of skipping the line.
  if [[ -n ${SENDGRID_API_KEY:-} ]]; then
    printf ',{"name":"SENDGRID_API_KEY","value":"%s"}' "$(json_escape "$SENDGRID_API_KEY")"
  fi
  if [[ -n ${RESEND_API_KEY:-} ]]; then
    printf ',{"name":"RESEND_API_KEY","value":"%s"}' "$(json_escape "$RESEND_API_KEY")"
  fi
  # Read once, on the very first boot, to seed the settings rows -- and validated at every
  # start-up, so a zone name Python cannot resolve stops the app rather than surfacing as a
  # 500 on the first submission. Change it on the Settings screen afterwards, not here.
  if [[ -n ${SITE_TIMEZONE:-} ]]; then
    printf ',{"name":"SITE_TIMEZONE","value":"%s"}' "$(json_escape "$SITE_TIMEZONE")"
  fi
  # Both containers read PORT; App Service routes by WEBSITES_PORT. When those disagree the
  # container starts, listens on one port, and the platform health-checks the other: a 504
  # with clean application logs. Pin both, leave nothing to a default.
  printf ',{"name":"PORT","value":"8000"}'
  printf ',{"name":"WEBSITES_PORT","value":"8000"}'
  printf ']'
} > "$settings_file"

say "API settings"
az webapp config appsettings set --resource-group "$RG" --name "$API" \
  --settings "@$settings_file" --output none

say "Web settings"
# API_ORIGIN is deliberately not here. It is a build argument (see the web image build
# above): `next build` evaluates the rewrite and freezes it into the bundle, and
# output: "standalone" ships no next.config for the server to re-read. Setting it here
# would look right in the portal and change nothing.
az webapp config appsettings set --resource-group "$RG" --name "$WEB" --settings \
  PORT=3000 WEBSITES_PORT=3000 --output none

# ---------------------------------------------------------------------------------------

cat <<EOF

Deployed tag $TAG.

Verify in this order -- each step fails differently, so a failure tells you where you are:

  curl https://$API_HOST/health       # app is up, no database involved
  curl https://$API_HOST/public/form  # proves Mongo: the published template
  curl https://$WEB_HOST/api/health   # proves the rewrite lands on the right path

On the third, while the first two are fine:
  an HTML 404 page  -- the web image was built without API_ORIGIN, so no rewrite exists
  {"detail":"Not Found"} -- the rewrite reached the API at the wrong path, usually a
                            trailing slash on API_ORIGIN making //health
  502 or 504        -- the rewrite exists and its destination did not answer
A 504 on the first, with nothing in the log, is a PORT / WEBSITES_PORT mismatch.

If this is a first deployment, seed the database next -- docs/DEPLOYMENT-AZURE.md Part 7 --
then work through "Verification, in this order" in a browser.

  az webapp log tail --resource-group $RG --name $API
EOF
