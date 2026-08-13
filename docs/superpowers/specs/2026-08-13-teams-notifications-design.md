# Microsoft Teams notifications

Status: approved for planning
Date: 2026-08-13
Sub-project 2 of 2 (sub-project 1: unlisted-host visitor requests, designed separately —
this one reuses its `announce_unlisted_host`)

## Problem

Staff-facing notifications (a new request awaiting approval, a visitor checking in, an
unlisted host being named) currently only ever arrive by email. The building runs on a
Microsoft Teams group chat ("Reception Desk") staff already watch, and a request sitting
in an inbox is easier to miss than one that lands where they're already looking.

## Scope

Mirrors three existing notifications into that one shared Teams chat, each behind its own
event trigger point that already exists — no new triggers, no per-department routing (one
chat, one webhook, everyone in it sees everything, exactly as described):

1. New request awaiting approval (`notify.announce_new_request`)
2. Visitor checked in (`notify.announce_checkin`)
3. Unlisted host named (`notify.announce_unlisted_host`, sub-project 1)

Visitor-facing mail (acknowledgement, badge, rejection) is unaffected — those name an
external person, not staff, and have no reason to post into an internal chat.

## Where the webhook URL lives, and why

This codebase already draws a hard line between a *sending credential* and a *policy
toggle*: `RESEND_API_KEY`/`SMTP_*` live only in environment variables, set at deploy time,
and the Settings > Emails screen is explicit about why — *"a sending credential doesn't
belong in the database... this can't be turned on from this screen, on purpose."*

A Teams webhook URL is the same shape of secret: anyone holding it can post into that
chat. So it follows the same rule rather than becoming a Settings text field:

- `settings.teams_webhook_url: str = ""` (`backend/app/config.py`, `TEAMS_WEBHOOK_URL` in
  the environment) — deploy-time only, never returned by any API response, never editable
  from the UI.
- `NotificationSettings.teams_enabled: bool = False` — the actual on/off switch, live in
  Settings, toggleable by a super admin at any time, independent of whether the URL is
  configured.

If `teams_enabled` is on but `teams_webhook_url` is empty, delivery no-ops and logs
`"TEAMS NOT SENT (no TEAMS_WEBHOOK_URL)"` — same shape as `email.send`'s unconfigured-provider
path. The Settings > Teams section shows the same kind of "nothing is being delivered, ask
your technical team" banner the Emails section already shows for that case.

## Backend

New module `backend/app/services/teams.py`, modelled directly on `services/email.py`'s
transport shape:

- `_post(card: dict) -> None` — `urllib.request` POST off the event loop
  (`asyncio.to_thread`), same as `email._post_resend`. No new HTTP client dependency.
- `async def _send(card: dict) -> bool` — the public-facing entry each `notify_*` function
  calls. Logs and returns `False` if unconfigured or disabled; otherwise hands the POST to
  a background task via the same fire-and-forget, bounded-timeout, log-don't-raise pattern
  as `email.send`/`email._guarded` (`DELIVERY_TIMEOUT_SECONDS`-equivalent constant local to
  this module). A Teams outage must never stall a visitor's request any more than a mail
  server outage does today.
- `notify_new_request(visitor_name, department_name, when, review_url) -> bool`
- `notify_checkin(visitor_name, host_name) -> bool`
- `notify_unlisted_host(visitor_name, host_email, when, review_url) -> bool`

Each builds a plain Adaptive Card (title, a handful of fact rows, and — for the two that
staff with logins would act on — an `Action.OpenUrl` button to the dashboard). No emojis,
no filler, matching the tone of the existing emails. Exact envelope (bare Adaptive Card
JSON vs. the `attachments` wrapper some Teams connector types expect) gets nailed down
against a real webhook URL during implementation — both are simple POST bodies, this is a
verification detail, not a design fork.

`services/notify.py` changes: `announce_new_request`, `announce_checkin`, and
`announce_unlisted_host` (sub-project 1) each gain one line — after the existing
email fan-out, `if (await current()).teams_enabled: await teams.notify_*(...)`. Same
single place that already decides "who gets told" now also decides "does Teams get
told," rather than a second copy of that decision living somewhere else.

## Frontend

`frontend/app/(app)/settings/page.tsx`: new small section, **Microsoft Teams**, same
`Section` + single-checkbox shape as the existing toggles:

- An info/warning banner: configured vs. not, read from a `teams_configured: bool` field
  added to the `NotificationSettings` API response (mirrors `email_configured`) — derived
  from whether `settings.teams_webhook_url` is set, never the URL itself.
- One checkbox: **Post to the Reception Desk chat** → `teams_enabled`, with body text
  listing the three events it covers.

No URL field anywhere in the frontend.

## Testing

- `teams._send` no-ops (and logs) when disabled or unconfigured, without raising.
- Each `notify_*` builds a card containing the expected visitor/host/when fields.
- `notify.announce_new_request`/`announce_checkin`/`announce_unlisted_host` call
  `teams.notify_*` iff `teams_enabled` is true (monkeypatched, same style as the existing
  `mailbox` fixture in `test_api.py`).
- A failed POST is logged and does not propagate (mirrors
  `test_a_failed_delivery_is_logged_and_not_raised`).

## Out of scope (explicitly deferred)

- Per-department Teams channels/webhooks.
- Mirroring visitor-facing emails (acknowledgement, badge, rejection) to Teams.
- Parsing replies or reactions inside the Teams chat back into the system — this is
  outbound notification only, same as the ad-hoc host email in sub-project 1.
