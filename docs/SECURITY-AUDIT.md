# Security audit — visitor log platform

Whitebox review of the backend API and frontend, 4 August 2026. Static review plus
targeted runtime verification of the two exploitable findings. Baseline: `pytest` 96
passed before any change.

Scope: `backend/app/**`, `frontend/**`, dependency manifests, git-tracked secrets.
Not in scope: live deployment, Azure/Atlas configuration, network perimeter.

## Summary

| # | Severity | Finding | Location | Status |
|---|----------|---------|----------|--------|
| 1 | **High** | Visitor reference codes are sequential — unauthenticated tampering with any visit scheduled today | `services/visits.py:53`, `routers/public.py:235-279` | Fixed |
| 2 | Medium | Check-in / check-out / extend skip the department gate — any authenticated user mutates any visit | `routers/submissions.py:309-374` | Fixed |
| 3 | Medium | Unescaped HTML in outbound email with attacker-chosen recipient — branded phishing relay | `services/email.py:69-110` | Fixed |
| 4 | Medium | No production startup guard — default JWT secret and non-Secure cookies ship silently | `config.py:10`, `main.py` | Fixed |
| 5 | Medium | Unbounded input accepted on the public form | `validation.py:195-214` | Fixed |
| 6 | Medium | ReDoS via admin-authored field regex on public input | `validation.py:207-213` | Fixed |
| 7 | Low-Med | Rate limiter and audit log key on the proxy's IP behind a load balancer | `ratelimit.py:7`, `services/audit.py:26` | Documented |
| 8 | Low | Windows path escape in the local-disk storage fallback | `validation.py:186-192`, `services/storage.py:59` | Fixed |
| 9 | Low | Malformed ObjectId returns 500 instead of 404 on several routes | `routers/forms.py:81`, `submissions.py:311,331,356` | Fixed |
| 10 | Low | Badge HMAC reuses the JWT secret and never expires | `services/badge.py:52-67` | Key split; expiry deferred |
| 11 | Low | No account lockout, no session revocation, no self-service password change | `routers/auth.py`, `routers/users.py` | Revocation fixed; rest deferred |
| 12 | Low | Missing CSP and host allow-listing; audit write failures swallowed | `main.py:41-49`, `services/audit.py:28` | Fixed |

Line numbers refer to the code as audited, before the fixes below. Remediation detail is
in [What was fixed](#what-was-fixed); the deployment-layer items are in
[DEPLOYMENT-SECURITY.md](DEPLOYMENT-SECURITY.md).

---

## 1. Sequential visitor reference codes — High

`reference()` returns the last 8 hex characters of the submission's ObjectId. Those
characters are one byte of the per-process random value plus the 3-byte counter, and
the counter increments by one per inserted document. Verified locally:

```
6a71cdcf0b3c0df5e4a195d7 -> E4A195D7
6a71cdcf0b3c0df5e4a195d8 -> E4A195D8
6a71cdcf0b3c0df5e4a195d9 -> E4A195D9
```

Consecutive references differ by one. A visitor is handed their own reference three
ways — the portal's submit response, the badge email, and `ID XXXXXXXX` printed on the
badge — so anyone who submits one request through the public portal can compute the
references of the requests created around theirs.

`find_by_reference` matches only against visits scheduled today, which bounds the
search, but it does not need to be searched: the codes are derivable. Three
unauthenticated routes accept a reference with no other proof of identity:

- `POST /public/visit` — read someone else's visit state
- `POST /public/visit/check-in` — mark a visitor as arrived when they have not
- `POST /public/visit/check-out` — close out a visitor who is still on site

The read is a lesser concern because `GET /public/today` already publishes today's
names, companies and hosts by design. The writes are the problem. `check_in` enforces
one entry per badge, so a forged check-in makes the real visitor's arrival fail at the
desk and stamps a false arrival time on the record. A forged check-out removes a person
who is physically still in the building from the on-site register and from the overdue
sweep — the two things this platform exists to keep correct.

Rate limiting is 20/hour per IP on these routes, which does not help: the attack needs
one request per target, not a search.

The badge QR path is not affected — `badge.sign()` is a proper HMAC. The typed
reference is a parallel entry point to the same state transitions with no signature and
no secret behind it.

**Fix.** Derive the reference from an HMAC of the submission id instead of from the id
itself, truncated and base32-encoded to stay readable down a phone line:

```python
def reference(submission: FormSubmission) -> str:
    digest = hmac.new(settings.jwt_secret.encode(), str(submission.id).encode(), sha256).digest()
    return base64.b32encode(digest)[:8].decode()
```

One function body. No new field, no unique index, no migration — everything downstream
(badge print, email, portal lookup, `find_by_reference`) keeps working because it all
goes through `reference()` already. 40 bits of entropy over a few hundred visits a day
makes both guessing and collision negligible.

Two consequences to accept: any badge already issued carries an old-style code and
stops resolving, and `find_by_reference` still scans today's set in Python (unchanged,
still correct at this scale). If pre-issued badges matter, keep the old derivation as a
fallback behind a flag for one visit cycle.

Optional defence in depth: require the visitor's email alongside the code on the three
public routes. Email is the one field `GET /public/today` does not publish.

## 2. Check-in, check-out and extend skip the department gate — Medium

`_load_for()` is the platform's authorisation boundary for a single submission, and it
is correct: super admin sees everything, department admin is scoped to their
departments, receptionist to their own submissions, and it returns 404 rather than 403
so ids cannot be enumerated. Every read route and both review routes go through it.

These three do not:

```python
# routers/submissions.py:309, 329, 347
submission = await FormSubmission.get(submission_id)
```

The comment above `/overdue` explains that the badge-scanning routes deliberately skip
the rule because holding the badge is the authorisation. That reasoning holds for
`POST /submissions/verify`, which requires a valid HMAC. It does not hold for these
three, which take a bare `submission_id` from the path — no badge is involved.

So any authenticated user of any role can check in, check out, or extend any visit in
any department. For a receptionist that is close to the intended model (they staff one
door for the whole building). For a department admin it is a cross-department write that
contradicts the isolation `_load_for` enforces everywhere else, and `extend_visit` has
no role restriction at all.

**Fix.** Route all three through a shared loader that allows any receptionist and
super admin, and scopes an `admin` to their own departments. Roughly:

```python
async def _load_for_desk(user: User, submission_id: str) -> FormSubmission:
    submission = await _load_any(submission_id)          # 404 on missing/malformed
    if user.role == "admin" and submission.department_id not in user.departments:
        raise HTTPException(404, "Submission not found")
    return submission
```

This also closes finding 9 for these routes.

## 3. Email HTML is unescaped and the recipient is attacker-chosen — Medium

`send_acknowledgement` interpolates the visitor's own name answer straight into an HTML
body:

```python
f"<p>Hello {name or 'there'},</p>"
```

`name` is `first_value(..., "text")` — the first text answer on the form, free text with
no max length by default (see finding 5). The recipient is `first_value(..., "email")`,
also supplied by the same anonymous caller.

Together that is an open relay for organisation-branded HTML email: submit a public
request whose email field is the target's address and whose name field is a phishing
body, and the platform sends it from your own `EMAIL_FROM`, through your SendGrid
reputation, with your `_shell()` styling around it. `send_rejection` has the same gap
on the admin's `note`.

Rate limited to 5/hour per IP, which limits volume and not the technique.

**Fix.** `html.escape()` every interpolated value in the three send functions. Five
call sites. Cap the name at a sane display length while there.

## 4. No production startup guard — Medium

`JWT_SECRET` defaults to `"dev-only-insecure-secret"` and nothing checks it at boot.
Deploy without that variable set and every session cookie — and every badge HMAC, which
shares the key — is forgeable by anyone who has read this repository.

The same shape of problem sits on `ENVIRONMENT`: cookie `Secure` and the HSTS header are
both keyed off `settings.is_prod`. Leave `ENVIRONMENT` at its default in production and
session cookies go out over plaintext with no HSTS, silently. Both fail open on a
missing environment variable.

**Fix.** One assertion in `lifespan`, before `init_db`: if `is_prod`, refuse to start
when `jwt_secret` is the default or shorter than 32 characters. Invert the default for
`environment` if you would rather fail closed on that too — `production` as the default
means a forgotten variable produces a broken local dev run instead of an insecure
deployment.

## 5. Unbounded input on the public form — Medium

In `_validate_scalar`, `min_length` and `max_length` are optional and default to `None`,
so a text or textarea field carries no size cap unless a super admin set one in the
builder. `max_items` on a group is the same. There is no request body limit in front of
the app either.

An unauthenticated caller can therefore post megabytes per field, five times an hour per
IP, and every byte is stored in Mongo and echoed back into every submission list and
badge render.

**Fix.** A ceiling in the validator rather than a per-field setting: default
`max_length` to something like 500 for text and 5000 for textarea when the field does
not specify one, and default `max_items` to 20. Add a body size limit at the reverse
proxy for the general case.

## 6. ReDoS via admin-authored field regex — Medium

```python
if field.regex:
    if not re.match(field.regex, value):
```

The pattern comes from the form builder, the value from the submitter, and Python's `re`
has no timeout and no backtracking limit. A catastrophic pattern such as `(a+)+$` saved
onto a field of the public form turns each public submission into an event-loop stall.
Single-process uvicorn means the whole API stops answering, not just that request.

Not attacker-controlled end to end — it needs a super admin to save the pattern, by
accident or otherwise — which is why this is Medium and not High.

**Fix.** Finding 5's length cap removes most of the exponent and is most of the value
for none of the work. Beyond that, validate patterns at template-save time by running
them against a generated worst-case string under a deadline, and reject ones that do not
return promptly.

## 7. Rate limiter and audit log see the proxy, not the client — Low-Medium

`get_remote_address` and `audit.log` both read `request.client.host`, and nothing
configures proxy header handling. Behind a load balancer or ingress that is the
balancer's address for every request, so all public traffic shares one 5/hour bucket —
the first five visitors of the hour lock out everyone else — and every audit row records
the same internal IP.

**Fix.** Run uvicorn with `--proxy-headers --forwarded-allow-ips=<balancer IP>`. Set the
allow-list explicitly; leaving it at `*` lets any client spoof `X-Forwarded-For` and
sidestep the limiter entirely, which is worse than the current state.

## 8. Windows path escape in the local storage fallback — Low

The `image` case in the validator rejects `..`, a leading `/` or `\`, and `://`. It
accepts a drive-anchored Windows path, and `pathlib` discards the base when the right
operand has a drive:

```
Path('.local-blob') / 'C:/Windows/win.ini'   ->  WindowsPath('C:/Windows/win.ini')
```

Reached through `badge.render` → `storage.download(photo_path)`. Exploitability is
genuinely poor: it only applies to the local-disk fallback (empty
`AZURE_STORAGE_CONNECTION_STRING`, so dev machines), the read is wrapped in a bare
`except` that draws "photo unavailable", and Pillow rejects anything that is not an
image — so there is no clean read primitive. The validation gap is still one line.

**Fix.** Validate the value against the `SAFE_PATH` pattern already defined in
`routers/files.py:24` instead of the deny-list. That is the shape the server itself
generates, so anything else is wrong by definition.

## 9. Malformed ObjectId returns 500 — Low

`FormTemplate.get(form_id)` and `FormSubmission.get(submission_id)` raise `InvalidId`
on a non-hex path parameter. Several routes wrap it (`_load_for`, `resolve_routing`,
`public_approvers`); these do not: `routers/forms.py:81`, `submissions.py:311`, `:331`,
`:356`, and `submissions.py:106` for the body's `template_id`.

Cosmetic — a 500 instead of a 404 — but it inflates error-rate alarms and a 500 for a
malformed id versus a 404 for a well-formed one is a weak oracle for id format.

**Fix.** The shared loader from finding 2 covers the submission routes. One `try` in
`get_form` and `create_submission` covers the rest.

## 10. Badge HMAC reuses the JWT secret and never expires — Low

`badge.sign()` keys its HMAC on `settings.jwt_secret`, the same key that signs session
cookies, and the signed payload is the bare submission id with no timestamp. So a badge
code stays valid forever, and rotating the JWT secret to expire sessions silently
invalidates every badge in circulation (and vice versa — you cannot rotate one without
the other).

Impact is bounded by `visits.check_in` refusing anything not `approved` and already
checked in, so an old code buys a lookup rather than an entry.

**Fix.** A separate `BADGE_SECRET` setting, defaulting to the JWT secret so nothing
breaks on upgrade. Add the approval date to the signed payload and reject codes older
than a visit cycle if badge replay ever matters.

## 11. Authentication lifecycle gaps — Low

- Login is rate limited 10/minute per IP with no per-account lockout or backoff.
  Distributed guessing against one known email is not meaningfully slowed. Argon2id
  hashing means offline cracking is not the risk; online guessing against weak
  passwords is.
- Sessions are stateless JWTs with a 12-hour life. Changing a user's password or
  demoting their role does not invalidate tokens already issued — only `is_active`
  is rechecked per request, so deactivation works and demotion does not.
- There is no self-service password change. Only a super admin can set a password
  (`PATCH /users/{id}`), so a user who believes their password is compromised has to
  ask an administrator, and no route requires the current password.

**Fix.** Per-account attempt counter on top of the IP limit; a `password_changed_at`
stamp on the user compared against the token's `iat` in `current_user` (two lines, and
it covers role changes too if you stamp on any privilege edit); a
`POST /auth/password` requiring the current password.

## 12. Hardening gaps — Low

- No `Content-Security-Policy` and no `Permissions-Policy` on responses. The frontend
  renders no user-supplied HTML anywhere (verified: no `dangerouslySetInnerHTML`, no
  `innerHTML`), so this is defence in depth rather than a live exposure — but the app
  requests camera access, and `Permissions-Policy` is the header that scopes that.
- No `TrustedHostMiddleware`, so the app answers on any `Host` header.
- `audit.log` swallows every exception. Deliberate and documented, and correct in that
  an audit failure must not roll back the user's action — but it means the audit trail
  can go silently empty. The existing `ponytail:` note already flags wiring this to
  structured logging.
- `GET /health` returns the environment name unauthenticated. Trivial.

---

## Checked and found sound

Recording these so the next reviewer does not redo the work:

- **No XSS surface.** No `dangerouslySetInnerHTML`, no `innerHTML`, no `eval`. All
  user data flows through React's escaping. Emails are the one HTML sink and they are
  finding 3.
- **Session handling.** httpOnly cookie, no token in `localStorage` or
  `sessionStorage`, `SameSite=Lax` — which makes the absent CSRF token a non-issue for
  the cross-site case, since Lax withholds the cookie on cross-site POSTs.
- **Password storage.** Argon2id at library defaults, correct `verify` with a
  mismatch-only except clause, identical error message and comparable work on both
  failure paths in `login`.
- **Upload handling.** Content type decided by magic bytes, never by extension or the
  client's `Content-Type`; server-generated storage paths so the client filename never
  reaches disk; size capped by reading `max + 1` rather than trusting a declared
  length; PDFs rejected on photo fields; private container with short-lived SAS reads.
- **NoSQL injection.** Not reachable. Beanie typed documents throughout, no `$where`,
  no `$expr`, and the one dynamic query — the search box in `list_submissions` — is an
  anchored `re.escape`'d prefix pattern.
- **Authorisation model.** `department_filter` and `_load_for` centralise the
  visibility rule in one place each, `department_id` narrows and never widens in the
  submissions list, 404 rather than 403 throughout to avoid id enumeration, and the
  `$in: []` fail-closed behaviour for an unassigned admin is deliberate and correct.
  Finding 2 is the one set of routes that bypasses it.
- **Public payload shapes.** `PublicVisitOut` and `ApproverOut` are genuinely narrow —
  no staff email, no visitor email or phone, no photo, no form answers.
- **Dependencies.** All current *as of this review*; superseded by the August 2026 scan
  below, which found five advisories that landed after it. `python-jose` is gone
  entirely — see that section. `starlette 1.3.1`, `pillow 12.3.0`, `cryptography 50.0.0`
  still clean.
- **Secrets.** None committed. `.gitignore` covers `.env*` at three levels plus the
  `.local-blob/` upload directory, with a comment explaining why.

## What was fixed

All twelve findings are addressed: nine in code, three as deployment configuration that
no code change can settle. `pytest` went from 96 passing to **117 passing** — the 21 new
tests are in `backend/tests/test_security.py`, one per finding, each verified to fail
against the code as audited.

### Code

**1 — reference codes are signed, not derived.** `visits.reference()` returns
`base32(hmac(badge_key, submission_id))[:8]`. One function body: no new field, no unique
index, no migration, because every caller — the submit response, the badge print, the
portal lookup — already went through it. 40 bits, base32 so 8 characters carry more
entropy than hex and the alphabet has no 0/O or 1/I to misread down a phone line.
`badge.render` now calls `visits.reference` instead of re-deriving the printed ID, since
the duplicated one-liner was what would have drifted.

*Consequence to accept:* any badge already printed or emailed carries an old-style code
and no longer resolves. Free while nothing is live; a re-issue if it is.

**2 — one loader for the desk routes.** `_load_for_desk` allows any receptionist and
super admin (reception staffs the whole building — that is the job) and scopes an
`admin` to their own departments. `check-in`, `check-out` and `extend` go through it.
`_load_for` and the new `_load_any` share the missing-or-malformed handling, which
closes 9 for these routes at the same time.

**3 — every interpolated value in an email is escaped.** One `_text()` helper in
`services/email.py`, applied to the visitor's name, the form name, the rejection note
and the badge URL, with the display name cut to 120 characters. `_shell` is documented
as trusting its arguments so the boundary is where callers can see it.

**4 — the app refuses to start on a forgeable key.** `production_secret_problem()` in
`config.py`, called from `lifespan`. With `ENVIRONMENT=production` a `JWT_SECRET` left
at the built-in value or under 32 characters is a start-up failure with a message that
says how to generate one. Separately, HSTS and the session cookie's `Secure` flag now
key off `request.url.scheme` as well as `is_prod`, so an https deployment is protected
even if `ENVIRONMENT` was forgotten — which was the fail-open half of this finding.

**5 — ceilings in the validator.** 500 characters for text, 5000 for textarea, 20 rows
for a group, applied only when the template does not set its own. An explicit
`max_length` in the builder still wins in both directions.

**6 — patterns are vetted when saved, not when matched.** `pattern_problem()` rejects a
pattern that will not compile and one that nests a quantifier inside a repeating group,
called from the form builder's `_check_keys`. Match time cannot be made safe — `re` has
no timeout — so save time is the only place to stand. The nested-quantifier check is a
heuristic and says so in a `ponytail:` comment; the upgrade path is `google-re2`.

**8 — `image` answers are allow-listed.** `BLOB_PATH_RE` in `validation.py` is now the
single definition of what a storage path looks like, shared with `routers/files.py`,
which held the stricter copy. The deny-list it replaced accepted `C:/Windows/win.ini`.

**9 — malformed ids are 404s.** `_load_any` for submissions, plus a `try` in `get_form`
and in `create_submission` for the body's `template_id`.

**10 (part) — `BADGE_SECRET` is its own setting**, falling back to `JWT_SECRET` when
unset so an existing deployment is unaffected. Session keys and badge keys can now be
rotated independently. Badge expiry is still not implemented — see below.

**11 (part) — sessions end when the credentials behind them change.**
`User.credentials_changed_at` is stamped on a password change or a role change, and
`current_user` rejects a token minted before it. `is_active` only ever covered
deactivation, so a demoted admin kept approving until their cookie expired.

**12 — `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'`** on API
responses, which is the honest policy for something serving JSON and image bytes. The
frontend gets its own headers in `next.config.ts`, including a `Permissions-Policy` that
scopes `camera` to same-origin and denies the microphone, geolocation, payment and USB
the app never asks for — relevant for a kiosk left on a lobby desk. Host allow-listing is
wired as `ALLOWED_HOSTS` and installs `TrustedHostMiddleware` when set to anything other
than the open default, so restricting it is a config change rather than a code change.
`audit.log` still swallows its exceptions — that part is correct, since a failed audit
write must not roll back the user's action — but it now logs the failure instead of
passing silently, because a trail that can go quietly empty is the worse failure.

### Configuration, in [DEPLOYMENT-SECURITY.md](DEPLOYMENT-SECURITY.md)

**7** needs `--proxy-headers` with an explicit `--forwarded-allow-ips`, because the
correct value is the proxy's address and `*` would let any client choose its own
rate-limit bucket. Note this one is currently an availability bug as much as a weakness:
un-fixed behind a balancer, the first five visitors of the hour lock out everyone after
them.

That leaves **7 as the only finding with nothing in code**, and it is the only one where
that is the right answer: the flags belong to whatever defines the deployment, and this
repository has no Dockerfile, compose file or production start command yet — only the
development `--reload` invocation in the README.

The deployment doc records three things left undone on purpose. **Per-account login lockout**
would slow distributed guessing and would also let anyone lock the front desk out of
their own system by failing logins against a known address; NIST SP 800-63B prefers
throttling, which is what the existing 10/minute already is. **Self-service password
change** is a few lines of endpoint and a screen that does not exist yet. **Badge code
expiry** buys little while `check_in` refuses anything not approved and refuses a second
entry. Also flagged there and not a code change: `PHOTO_RETENTION_DAYS` is declared but
nothing enforces it, so visitor photographs are currently kept indefinitely — worth a
privacy review before the platform takes real visitors.

---

# SAST scan — 14 August 2026

Automated scan (semgrep, gitleaks, osv-scanner, plus the tool's own config-secrets
regex pass). 23 findings: 0 critical, 17 high, 6 medium. Report id `27bfa82b`.

Eight were real and are fixed. Fifteen were false positives. That ratio is the reason
this section exists — a scan that reports twelve synthetic test passwords as HIGH
"Secret exposed" trains people to skim, and the one real leak goes with them. Every
finding below has a disposition so the next scan is a diff and not a re-triage.

## Real — fixed

| Finding | Disposition |
|---|---|
| `GHSA-wj6h-64fc-37mp`, `PYSEC-2026-1325` — Minerva timing attack in `ecdsa 0.19.2` | **Dependency removed.** See below. |
| `GHSA-2v37-7h3g-55p8` — `nanoid < 3.3.18` infinite loop | `nanoid 3.3.18`. |
| `GHSA-6g55-p6wh-862q`, `-r28c-9q8g-f849`, `-fxqj-rqcc-2cmp`, `-qx2v-qp2m-jg93` — `postcss 8.4.31` sourceMappingURL path traversal and stringify XSS | `next`'s vendored copy is now `postcss 8.5.23`; the top-level one was already `8.5.25`. Build-time only, on our own CSS — not attacker-reachable here, fixed because "not reachable today" is not a property worth relying on. |
| `GHSA-f88m-g3jw-g9cj` — `sharp 0.34.5` inherited libvips CVEs | `sharp 0.35.3`. |
| **Not in the report:** `next 16.2.12` itself | `npm audit` flagged it and the scan did not. `next 16.3.1`, which is also what fixed postcss and sharp. Worth noting the scan missed a vulnerable direct dependency. |

**On `ecdsa`.** The report says "upgrade python-ecdsa". There is nothing to upgrade to —
constant-time P-256 is out of scope for a pure-Python implementation and its maintainers
have said so, which makes this a permanent finding for anyone who keeps the package. It
arrived transitively through `python-jose[cryptography]`. Nothing here signs with ECDSA:
the session cookie is HS256 (`config.jwt_algorithm`), and the Entra `id_token` is read
without signature verification on purpose (`services/entra._identity`), so the flaw was
never reachable. The fix is to stop shipping it: `python-jose` → `PyJWT`, which drops
`ecdsa`, `rsa`, `pyasn1` and `six` from the lockfile — four packages nothing called. The
swap is `jwt.encode`/`jwt.decode` unchanged, `JWTError` → `PyJWTError`, and
`get_unverified_claims` → `decode(..., options={"verify_signature": False})`.

One thing the swap surfaced: PyJWT warns when an HMAC key is under 32 bytes.
`config.MIN_SECRET_LENGTH` is already 32 and enforced for production by
`production_secret_problem`, so the warning cannot fire on a real deployment.

## Real — fixed, though the rule that found it was pointing elsewhere

**`services/email.py` — visitor addresses written to logs in clear.** Semgrep flagged
`logger-credential-leak` on the string `"EMAIL NOT SENT (no RESEND_API_KEY / SMTP_HOST)"`,
which is a false positive: those are the *names* of settings an operator has to go and
fill in, and naming them is the point of the line. But the same three log statements
wrote the full recipient address, and every recipient on the public path is a visitor who
filled in the portal. Logs travel further than the database — stdout, a platform log
pane, whatever aggregator gets pointed at it later — and "who visited this building" is
exactly what the narrow response shapes in `routers/public.py` exist to withhold.

Addresses now go through `email._masked()`: `v***r@example.com`. The domain survives
because that is what tells you which tenant stopped accepting mail; the local part does
not. Covered by `test_email.py::test_a_failed_delivery_is_logged_and_not_raised`, which
asserts both halves — the masked form present, the clear address absent.

## False positives — no code change is the right answer

**`services/email.py` — `dynamic-urllib-use-detected`.** The rule's concern is a
caller-controlled URL reaching `urllib`, which also speaks `file://`. There is no URL
parameter: `RESEND_ENDPOINT` is a module-level `https://` literal and only the request
body varies. Marked `# nosemgrep` with that reasoning inline.

**`lib/rhf-rules.ts` — `detect-non-literal-regexp`.** This is finding 6 above, seen from
the client. `validation.pattern_problem` already rejects nested quantifiers when a
template is saved, which is the server-side fix. The client had no equivalent, so a
pattern predating that guard — or one its heuristic misses, which its own comment admits
is not nothing — would freeze the browser's main thread, and that browser is a reception
tablet with a visitor standing at it. Not a false positive so much as a finding already
tracked: `NESTED_QUANTIFIER` in `rhf-rules.ts` now mirrors `NESTED_QUANTIFIER_RE`. Keep
the two in step.

**Twelve × "Secret exposed: Password Exposed in Config File" in `backend/tests/`.** All
synthetic fixture passwords against an in-memory Mongo the `db` fixture throws away.
None has existed in a deployment. The CWE-89 (SQL injection) mapping on these is wrong
in a way worth noticing, as is the recommendation — moving fixture passwords to
`os.getenv('DB_PASSWORD')` would make the suite depend on ambient CI config for no gain.

**These findings will recur, and that is the correct outcome.** The rule matches
`"password": <any token of 8+ characters>`, so it fires on a literal, on a constant name,
and on `credentials[1]` alike. There is no way to write a login test that does not trip
it. The passwords were renamed `test-pw-*` and consolidated into `conftest` anyway —
nine copies of one string was worth fixing on its own merits — but nobody should read
that as having cleared the finding. **Do not reshape test code further to dodge this
regex.** The scanner needs a path exclusion for `backend/tests/`; the tool has no ignore
file today, which is the actual gap.

Same disposition for `test_security.py:194`, a `mongodb+srv://` canary flagged as a leaked
URI. It lives in the test that asserts secrets never reach a `Settings` repr — a test
that exists to protect secrets, reported as one leaking them.

**Two hits under `frontend/.next/`** are minified React internals (`"password"===e.type`)
in build output. `.next/` is gitignored and only scannable because a build had been run;
the scanner skips `dist/` and `build/` but not `.next/`. Scan a clean tree, or exclude it.

## Verification

`pytest` 300 passed. `tsc --noEmit` clean, `next build` clean on 16.3.1, `npm audit`
reports 0 vulnerabilities. One pre-existing lint error remains in
`app/(app)/admin/forms/[id]/page.tsx` (`react-hooks/set-state-in-effect`) — unrelated to
this scan and untouched here.
