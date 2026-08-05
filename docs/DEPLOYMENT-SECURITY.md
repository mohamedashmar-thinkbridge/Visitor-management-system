# Deployment security

The controls that live in configuration rather than in code. Findings 7 and 12 of
[SECURITY-AUDIT.md](SECURITY-AUDIT.md) are here because no code change can settle them —
they depend on what sits in front of the app.

## Run behind a proxy with `--proxy-headers`

Both the rate limiter (`slowapi`, via `get_remote_address`) and the audit log read
`request.client.host`. Behind a load balancer, an ingress controller or App Service,
that is the balancer's address for every request. Two consequences, and the first is an
outage rather than a weakness:

- The public portal's limits (`5/hour` on requests, `10/hour` on uploads, `20/hour` on
  reference codes) become **per building, not per visitor**. The first five visitors of
  the hour lock out everyone after them.
- Every audit row records the same internal IP, so the trail cannot answer "where did
  this come from".

Run uvicorn so it trusts the proxy, and name the proxy explicitly:

```bash
uvicorn app.main:app --proxy-headers --forwarded-allow-ips="10.0.0.4"
```

`--forwarded-allow-ips` must be the proxy's address, not `*`. With `*`, any client can
send its own `X-Forwarded-For` and pick its own rate-limit bucket — worse than the
problem it fixes, because the limiter then looks like it is working.

This also fixes the `Strict-Transport-Security` header and the session cookie's `Secure`
flag: both key off `request.url.scheme` as well as `ENVIRONMENT`, and TLS terminating at
the proxy means the app only sees `https` when it is reading `X-Forwarded-Proto`.

## Set the secrets, and let the app check them

`ENVIRONMENT=production` makes the app refuse to start unless `JWT_SECRET` is a real
value of at least 32 characters (and the same of `BADGE_SECRET`, if set). Generate them
separately:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Rotating `JWT_SECRET` logs everybody out. Rotating `BADGE_SECRET` invalidates every
badge and reference code in circulation, including badges already printed and emailed —
so treat it as an incident response step, not routine hygiene. Leaving `BADGE_SECRET`
empty makes it follow `JWT_SECRET`, which couples the two.

## Restrict the host header

Wired, and open by default because the correct value is the deployment's own hostname.
Set it and `TrustedHostMiddleware` installs itself:

```bash
ALLOWED_HOSTS=["visitors.example.com"]
```

Left at `["*"]` the app answers on any `Host` header, which matters most for anything
building an absolute URL from the request. `PUBLIC_APP_URL` is read from settings rather
than from the request, so badge links are not exposed this way.

## Set CORS to the real frontend origin

`CORS_ORIGINS` is an explicit list and must stay one — `allow_credentials=True` with a
wildcard is refused by browsers, and the app relies on the cookie travelling. Update it
to the deployed frontend origin; a stale `http://localhost:3000` entry is harmless but
means the deployed frontend cannot call the API at all.

## Storage and retention

- Keep the blob container private. Reads go through short-lived SAS URLs
  (`SAS_TTL_MINUTES`, default 15); the badge email link is deliberately longer at 24
  hours so a visitor can still open it on the morning of the visit.
- The local-disk fallback (`.local-blob/`) is for development only. It holds visitor
  photographs and badges — personal data — and is git-ignored for that reason. An empty
  `AZURE_STORAGE_CONNECTION_STRING` in production silently writes visitor photos to the
  container filesystem, where they are lost on restart and backed up by nothing.
- Photo retention **is** enforced, as of the Photos policy screen. A super admin sets the
  window (Administration → Photos, default 90 days); a daily in-process sweep deletes
  photographs and printed badges past it and keeps the visit record, so the register stays
  complete without holding on to anyone's face. Every change to the window is audited, and
  so is every sweep. `PHOTO_RETENTION_DAYS` now only seeds the initial value.

  Two limits worth knowing. The sweep runs in the app process, so it does not run while the
  app is scaled to zero and it runs once per instance when scaled out — idempotent, so
  harmless, but move to a single scheduled trigger against `POST /photo-policy/purge` if
  either matters. And a super admin can switch enforcement off entirely; that is a
  deliberate escape hatch, and the screen says what choosing it means. Still flagging for
  review rather than offering a compliance conclusion: what the window *should* be is not a
  question this code can answer.

- Uploaded photographs are decoded and re-encoded server side before storage
  (`services/photos.py`), not merely sniffed. Magic bytes prove the header; they say nothing
  about the rest of the file, and a valid JPEG header followed by a payload is a real
  technique. Re-encoding means what reaches blob storage is an image this process produced.
  It also strips EXIF, which is where camera serial numbers and GPS coordinates live.
  Photos are restricted to JPEG and PNG; attachments still accept PDF, GIF and WEBP, which
  are *not* re-encoded — a malicious PDF stored and later handed to a browser is a real
  exposure, and the mitigation there is that reads go through short-lived SAS URLs to a
  private container rather than a permalink.

## Deliberately not implemented

Recorded so the next reviewer knows these were decisions rather than oversights.

**Per-account login lockout.** Login is throttled at 10/minute per IP. A per-account
counter on top of it would slow distributed guessing, and it would also hand anybody a
way to lock the front desk out of the system by failing logins against a known staff
address — on a lobby platform whose whole job is to be available when someone is
standing at the door. NIST SP 800-63B prefers throttling to lockout for this reason.
Revisit if credential stuffing is actually observed in the audit log, and prefer
per-account throttling with a short window over a lockout that needs an administrator
to clear.

**Self-service password change.** Only a super admin can set a password
(`PATCH /users/{id}`), so a user who suspects their password is compromised has to ask.
The endpoint is a few lines; the reason it is not here is that it needs a screen to go
with it, and half a feature is worse than a known gap. Sessions are now revoked when a
password changes, so the admin-driven path at least ends the compromised session.

**Badge code expiry.** Badge signatures carry no timestamp, so a code stays valid as
long as the key does. `visits.check_in` refuses anything not `approved` and refuses a
second entry, so an old code buys a lookup and not an entry. Add an issued-at to the
signed payload if badge replay becomes a concern.
