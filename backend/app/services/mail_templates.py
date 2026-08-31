"""The words in every email, and a super admin's right to change them.

Each built-in mail has three editable parts -- subject, heading, body -- and a set of
placeholders it may use. The defaults below are the copy this platform shipped with, so a
deployment that never opens the screen sends byte-identical mail to what it sent before
this module existed. An override is a MailTemplate row; there is no seeding step, and
reverting is a delete.

**What is deliberately not editable.** The branded shell and the "do not reply" footer
(services/email._shell), the badge PDF attachment, and the Cc on the unlisted-host
notice. Those are not copy -- they are how the message works, and an operator who
reworded the badge email should not be able to accidentally stop the badge going with it.

**Two kinds of placeholder.** Most are values: text from a visitor's form, escaped on the
way in, because the same anonymous caller who typed the name also chose the recipient and
an unescaped body would make this platform a relay for organisation-branded HTML. The
rest are `BLOCKS` -- fragments this app composed, already HTML, and empty when there is
nothing to say. That is what makes a conditional sentence editable: `{{note_block}}` is a
tinted box when a host left a note and nothing at all when they did not, which is not
something a template author can express by hand.

**The body is HTML, and a super admin may write HTML in it.** They can already change who
has an account and what the site is called; markup in an email they authored is not an
escalation. The values interpolated into it are the untrusted half, and those are escaped.
"""

import re
from dataclasses import dataclass
from html import escape

from app.models import (
    MAX_MAIL_BODY,
    MAX_MAIL_HEADING,
    MAX_MAIL_SUBJECT,
    MailTemplate,
    site,
)

# Placeholders whose value is HTML this app composed -- a styled block, a pre-joined
# sentence fragment, or an empty string when the thing it describes is absent. Everything
# else is escaped. A name in here is a promise by the *call site* that it has escaped
# whatever it interpolated, so adding one means reading the code that fills it.
BLOCKS = frozenset(
    {
        "reference_block",
        "review_button",
        "note_block",
        "changes_list",
        "approved_line",
        "when_suffix",
        "expected_suffix",
        "department_suffix",
    }
)

# `{{ name }}` with any spacing, so a template that reads naturally in the editor still
# resolves. Deliberately not a general expression language: a placeholder is a name.
PLACEHOLDER_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")

@dataclass(frozen=True)
class Builtin:
    """One mail as it ships. `placeholders` is what the editor offers and what a save is
    validated against; `required` is what a save may not drop, because losing it breaks
    the message rather than merely rewording it."""

    key: str
    label: str
    audience: str
    description: str
    subject: str
    heading: str
    body: str
    placeholders: tuple[str, ...]
    required: tuple[str, ...] = ()


# Repeated in four subjects. `{{org}} Desk | <action>` is the shape that makes an inbox
# read as one desk rather than five differently-worded senders, and `{{when_suffix}}`
# carries " for 13 Aug 2026" or nothing -- a bare "for" with no date is what a plain
# {{when}} would leave behind on a request with no scheduled time.
BUILTINS: tuple[Builtin, ...] = (
    Builtin(
        key="acknowledgement",
        label="Request received",
        audience="The visitor, the moment they submit",
        description=(
            "Carries the reference the visitor types into the portal to check their status "
            "and to check themselves in. An acknowledgement without it leaves them nothing "
            "to hold."
        ),
        subject="{{org}} Desk | Request Received{{when_suffix}}",
        heading="Thank you, we have your request",
        body=(
            "<p>Hello {{name}},</p>\n"
            "<p>Thank you for letting us know you are coming. Your <strong>{{form_name}}</strong> "
            "request has been logged and sent to the department you are visiting.</p>\n"
            "{{reference_block}}\n"
            "<p><strong>Status: pending approval.</strong> You will get another email with "
            "your visitor badge as soon as it is approved.</p>\n"
            '<p>Check your status any time at <a href="{{portal_url}}">{{portal_url}}</a> '
            "using the reference above.</p>"
        ),
        placeholders=(
            "org",
            "name",
            "form_name",
            "reference",
            "reference_block",
            "portal_url",
            "when",
            "when_suffix",
        ),
        required=("reference_block",),
    ),
    Builtin(
        key="request_alert",
        label="New request needs approving",
        audience="Department approvers, and super admins if that switch is on",
        description=(
            "A nudge to go and look at the record. Deliberately carries no contact details "
            "and no form answers -- a staff inbox is not the right place for a visitor's "
            "data, and the dashboard has all of it."
        ),
        subject="A visitor has requested your approval",
        heading="A visit request needs approving",
        body=(
            "<p>Hello {{recipient_name}},</p>\n"
            "<p><strong>{{visitor_name}}</strong> has submitted a request to visit "
            "<strong>{{department_name}}</strong>{{when_suffix}}.</p>\n"
            "<p>{{review_button}}</p>\n"
            "<p style='font-size:13px;color:#6b7280'>The request is also available in "
            "your <strong>Teams Visitor Desk bot</strong>. Please review the request and "
            "approve or decline it.</p>\n"
            "<p>Thank you,<br> <strong>{{org}} Desk</strong></p>"
        ),
        placeholders=(
            "org",
            "recipient_name",
            "visitor_name",
            "department_name",
            "department_suffix",
            "when",
            "when_suffix",
            "expected_suffix",
            "review_url",
            "review_button",
        ),
        required=("review_button",),
    ),
    Builtin(
        key="badge",
        label="Approved, with the badge",
        audience="The visitor, when their request is approved",
        description=(
            "The badge PDF is attached by the platform whatever this says -- it cannot be "
            "removed from here, and a visitor who opens this at the door days later still "
            "has a working badge. Use {{approved_line}} for the built-in sentence, which "
            "copes with an approver whose name is not on file, or compose your own from "
            "{{approver_name}}."
        ),
        subject="{{org}} Desk | Request Approved{{when_suffix}}",
        heading="Visit approved",
        body=(
            "<p>Hello {{name}},</p>\n"
            "<p>{{approved_line}} It is attached to this email as a PDF; please bring it "
            "with you to reception, printed or on your phone.</p>\n"
            "{{note_block}}\n"
            "{{reference_block}}"
        ),
        placeholders=(
            "org",
            "name",
            "approver_name",
            "approved_line",
            "note",
            "note_block",
            "reference",
            "reference_block",
            "when",
            "when_suffix",
        ),
        required=("reference_block",),
    ),
    Builtin(
        key="rejection",
        label="Not approved",
        audience="The visitor, when their request is turned down",
        description=(
            "Says no without saying why unless the host wrote a note. {{note_block}} is "
            "that note in a tinted box, and nothing at all when there is none."
        ),
        subject="{{org}} Desk | Request Not Approved{{when_suffix}}",
        heading="Request not approved",
        body=(
            "<p>Hello {{name}},</p>\n"
            "<p>Your <strong>{{form_name}}</strong> request was not approved.</p>\n"
            "{{note_block}}\n"
            "<p>Please contact your host if you believe this is an error.</p>"
        ),
        placeholders=(
            "org",
            "name",
            "form_name",
            "note",
            "note_block",
            "when",
            "when_suffix",
        ),
    ),
    Builtin(
        key="checkin_alert",
        label="Visitor has arrived",
        audience="The host the visitor named, the moment reception scans them in",
        description="Sent when they are in the building, not merely on the calendar.",
        subject="{{org}} Desk | Visitor Checked In",
        heading="Your visitor has arrived",
        body=(
            "<p>Hello {{host_name}},</p>\n"
            "<p><strong>{{visitor_name}}</strong> has checked in and is waiting in the "
            "reception hall for you.</p>"
        ),
        placeholders=("org", "host_name", "visitor_name"),
    ),
    Builtin(
        key="host_visit_notice",
        label="Host who has no account",
        audience="A host a visitor named who is not a registered approver",
        description=(
            "The one email whose recipient cannot sign in, so it deliberately has no "
            "review link -- a button that dead-ends at a login page is worse than none. "
            "Confirmation happens by reply, and the office admin is Cc'd by the platform."
        ),
        subject="{{org}} Desk | New Visit Request{{when_suffix}}",
        heading="A visit request needs confirming",
        body=(
            "<p>Hello,</p>\n"
            "<p><strong>{{visitor_name}}</strong> has asked to visit you"
            "{{expected_suffix}}.</p>\n"
            "<p>If this is expected, please reply to confirm so it can be approved, or "
            "contact <strong>{{office_admin_name}}</strong> directly.</p>"
        ),
        placeholders=(
            "org",
            "visitor_name",
            "office_admin_name",
            "when",
            "when_suffix",
            "expected_suffix",
        ),
    ),
    Builtin(
        key="abuse_policy_changed",
        label="Spam and abuse policy changed",
        audience="Every other super admin",
        description=(
            "The concession that makes the abuse controls safe to edit: a change made from "
            "a compromised session is loud rather than silent. Rewording it is fine; "
            "removing {{changes_list}} means the alert no longer says what changed."
        ),
        subject="{{org}} Desk | Spam & Abuse Policy Updated",
        heading="Spam & abuse protection settings changed",
        body=(
            "<p><strong>{{actor_email}}</strong> changed the following:</p>\n"
            "{{changes_list}}\n"
            "<p>If this was not expected, review it on the Settings screen.</p>"
        ),
        placeholders=("org", "actor_email", "changes_list"),
        required=("changes_list",),
    ),
)

BY_KEY: dict[str, Builtin] = {builtin.key: builtin for builtin in BUILTINS}


def used_in(*parts: str) -> set[str]:
    """Every placeholder named anywhere in a subject, heading or body."""
    return {name for part in parts for name in PLACEHOLDER_RE.findall(part)}


def problems(builtin: Builtin, subject: str, heading: str, body: str) -> list[str]:
    """Why this override may not be saved, or an empty list.

    Checked on the way in rather than at render time, because the alternative is a typo
    that nobody sees until a visitor's badge email says `{{referenc_block}}` -- and by
    then the visitor has it. This is the one place a person is present to be told.
    """
    found: list[str] = []
    if not subject.strip():
        found.append("The subject cannot be empty.")
    if not heading.strip():
        found.append("The heading cannot be empty.")
    if not body.strip():
        found.append("The body cannot be empty.")
    if len(subject) > MAX_MAIL_SUBJECT:
        found.append(f"The subject must be {MAX_MAIL_SUBJECT} characters or fewer.")
    if len(heading) > MAX_MAIL_HEADING:
        found.append(f"The heading must be {MAX_MAIL_HEADING} characters or fewer.")
    if len(body) > MAX_MAIL_BODY:
        found.append(f"The body must be {MAX_MAIL_BODY} characters or fewer.")

    unknown = sorted(used_in(subject, heading, body) - set(builtin.placeholders))
    if unknown:
        found.append(
            "This email has no "
            + ", ".join(f"{{{{{name}}}}}" for name in unknown)
            + " to fill in. Available: "
            + ", ".join(f"{{{{{name}}}}}" for name in builtin.placeholders)
            + "."
        )

    missing = [name for name in builtin.required if name not in used_in(subject, heading, body)]
    if missing:
        found.append(
            "This email will not work without "
            + ", ".join(f"{{{{{name}}}}}" for name in missing)
            + "."
        )
    return found


async def overrides() -> dict[str, MailTemplate]:
    """Every saved override, keyed. One query, because the screen lists all of them."""
    return {row.key: row for row in await MailTemplate.find_all().to_list()}


async def live(key: str) -> tuple[str, str, str]:
    """The subject, heading and body actually in force for one mail."""
    builtin = BY_KEY[key]
    row = await MailTemplate.find_one(MailTemplate.key == key)
    if row is None:
        return builtin.subject, builtin.heading, builtin.body
    return row.subject, row.heading, row.body


def fill(template: str, values: dict[str, str | None], *, as_html: bool) -> str:
    """Substitute placeholders. Values are escaped unless the name is in BLOCKS.

    The division of labour with services/email.py: the call site *truncates* (a visitor
    name is cut to NAME_DISPLAY_LIMIT before it gets here, because a 4KB display name in
    a subject line is a phishing problem long before it is a layout one), and this
    escapes. Neither does the other's job, so neither can be skipped by accident.

    A placeholder with nothing behind it becomes an empty string rather than being left
    on the page: a template referring to something this particular message does not have
    should go quiet, not print braces at a visitor.
    """
    def _one(match: re.Match) -> str:
        name = match.group(1)
        value = values.get(name)
        if not value:
            return ""
        # A subject is a header, never HTML -- escaping it there would put `&amp;` in an
        # inbox list. email._header_safe is what makes a subject safe to be a header.
        if not as_html or name in BLOCKS:
            return str(value)
        return escape(str(value))

    return PLACEHOLDER_RE.sub(_one, template)


async def render(key: str, values: dict[str, str | None]) -> tuple[str, str, str]:
    """(subject, heading, body) for one mail, with every placeholder filled.

    `{{org}}` is filled here rather than by every call site: it is the same answer for
    every message and comes from the site settings, not from the thing being announced.
    """
    subject, heading, body = await live(key)
    filled = {"org": site().org_name or "Visitor", **values}
    return (
        fill(subject, filled, as_html=False),
        # The heading is dropped into an <h2>, so a value interpolated there is in HTML
        # context -- even though every built-in heading is static text today, and a super
        # admin adding {{visitor_name}} to one must not be an escaping hole.
        fill(heading, filled, as_html=True),
        fill(body, filled, as_html=True),
    )
