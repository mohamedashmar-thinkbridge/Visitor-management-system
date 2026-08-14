# Deployment security

The controls that live in configuration rather than in code. Findings 7 and 12 of
[SECURITY-AUDIT.md](SECURITY-AUDIT.md) are here because no code change can settle them —
they depend on what sits in front of the app.

## Who the app thinks you are

The rate limiter and the audit log both need the visitor's address, and behind a proxy
that is not `request.client.host` — that is the proxy. This used to be a deployment
problem that `--forwarded-allow-ips` had to solve, and it is now handled in code, but the
reasoning still matters because it is topology-specific.

`app/ratelimit.client_ip` takes the **rightmost** entry of `X-Forwarded-For`. A proxy
appends, so the address it observed is last and anything the caller injected sits to its
left, ignored. That holds for **exactly one appending proxy in front of the container**,
which is what Azure App Service is.

It does not hold if you change the topology:

- **A CDN or Front Door in front of App Service.** The rightmost entry is then the middle
  hop, not the client.
- **The container reachable without a proxy.** No entry is trustworthy at all.

In either case, stop relying on the rightmost entry and name the proxies instead —
`--forwarded-allow-ips="10.0.0.4,10.0.0.5"` — which makes uvicorn walk the chain in
reverse and skip the hops it knows. Never `*`: uvicorn short-circuits that wildcard to the
*leftmost* entry, the one the caller chose. Measured on the pinned 0.52.1 — given
`X-Forwarded-For: 1.2.3.4, 203.0.113.77`, `--forwarded-allow-ips="*"` yields `1.2.3.4`
while naming the proxies yields `203.0.113.77`. That is precisely the bug this replaced,
and it fails open — the limiter looks like it is working while every bucket is
attacker-selected and every audit row names an address of their choosing.

Keep `--proxy-headers` regardless. It is what makes `request.url.scheme` read `https`
through a TLS-terminating proxy, which the `Strict-Transport-Security` header and the
session cookie's `Secure` flag both key off alongside `ENVIRONMENT`.

**Verify it rather than assuming it.** Submit one request, then read the newest
`audit_logs` row: `ip` must be your public address, and must not change when you send
`X-Forwarded-For: 1.2.3.4` yourself.

## Limits that do not depend on the caller's address

Even with the key correct, an IP is the weakest thing to count on: an abuser changes
networks more easily than the platform changes its mind. So the controls that actually
bound the public portal are counted out of the submissions collection and are configured
in `backend/.env.example` under **Public portal abuse limits**:

- a per-address quota over a short window, and an exact-duplicate collapse
  (`app/services/abuse.py`);
- a two-stage hourly ceiling: the portal stops emailing at half of it and answers 503 at
  all of it, while the authenticated staff routes carry on, so reception can still
  register walk-ins;
- throwaway-inbox domains refused on the portal only (`app/services/reputation.py`);
- per-recipient and global caps on outbound mail (`app/services/email.py`), which is the
  one control an abuser cannot key around — reaching an inbox means naming it.

`PUBLIC_HOURLY_CEILING` is the one to set deliberately. Any stranger can trip it for an
hour, so it needs an order of magnitude of headroom over real traffic; the default of 300
assumes a lobby that sees tens of requests a day.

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

  Two gaps in that sweep were closed after it was written, and both had the same symptom —
  a photograph of a person kept indefinitely with nothing recording that it existed.

  The sweep collected paths from a submission's `files` array and its badge. A request from
  the public portal has **neither**: the browser uploads the photograph as its own request
  and puts the returned path into the form answers, then posts with `files: []`. So every
  photograph submitted through the portal was skipped, and the record was not even a
  candidate because the query filtered on having files or a badge. The sweep now reads
  `image`-typed answers out of the frozen template snapshot as well, including inside a
  group's rows, and tracks what it has already been through with `photos_purged_at` instead
  of that filter. The first sweep after this deploys walks every record older than the
  window once, stamping as it goes; after that it is back to reading only what has newly
  crossed the line.

  Separately, a photograph uploaded and then abandoned — the visitor completes the photo
  step and closes the tab — belongs to no record at all, so no retention window could ever
  apply to it. A second sweep now lists the `photos/` container and deletes anything older
  than `PHOTO_ORPHAN_GRACE_HOURS` (default 24) that no submission points at. It is scoped to
  photographs on purpose: an attachment has no retention policy to be past, and deleting one
  there would be the sweep inventing a policy rather than enforcing one.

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
