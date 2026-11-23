"""Where a visit request goes, and the one function that writes one.

Two routes create submissions -- the staff form and the public portal -- and they
must agree on routing, on the frozen template snapshot and on how scheduled_at is
derived. Sharing the code is the only way to guarantee they keep agreeing.
"""

from beanie import PydanticObjectId
from fastapi import HTTPException, status

from app.models import (
    Department,
    FileRef,
    FormSubmission,
    FormTemplate,
    HostRule,
    SubmissionSource,
    User,
    local_to_utc,
)
from app.services.visits import reference_of
from app.validation import ValidationFailed, first_value


async def approvers_for(department_id: str) -> list[User]:
    """Active department admins who can approve for this department.

    Super admins are not listed. They *can* approve anything, but offering the
    platform owner as the person a visitor is coming to see is wrong, and the
    approver picker is a routing hint, not a permission grant.
    """
    return (
        await User.find({"role": "admin", "is_active": True, "departments": department_id})
        .sort("+full_name")
        .to_list()
    )


async def approvers_by_department() -> dict[str, list[User]]:
    """Every active department admin, grouped by the departments they approve for.

    One query and a grouping pass, for any caller that needs approvers for more than one
    department. approvers_for in a loop is a round trip per department paid in series --
    which is what the super admin's Departments page and the visitor portal's department
    picker were both doing, on the first screen a visitor loads.
    """
    admins = await User.find({"role": "admin", "is_active": True}).sort("+full_name").to_list()
    grouped: dict[str, list[User]] = {}
    for admin in admins:
        for department_id in admin.departments:
            grouped.setdefault(department_id, []).append(admin)
    return grouped


# Who a visitor may pick as their host. Not the same question as "who can approve":
# an admin hidden from the picker still approves and is still notified. Admins are
# listed unless show_as_host is False; super admins only when it is True.
HOSTS_FILTER = {
    "is_active": True,
    "$or": [
        {"role": "admin", "show_as_host": {"$ne": False}},
        {"role": "super_admin", "show_as_host": True},
    ],
}


async def hosts_for(department_id: str) -> list[User]:
    return (
        await User.find({**HOSTS_FILTER, "departments": department_id})
        .sort("+full_name")
        .to_list()
    )


async def hosts_by_department() -> dict[str, list[User]]:
    """hosts_for for every department in one query -- see approvers_by_department."""
    grouped: dict[str, list[User]] = {}
    for user in await User.find(HOSTS_FILTER).sort("+full_name").to_list():
        for department_id in user.departments:
            grouped.setdefault(department_id, []).append(user)
    return grouped


async def resolve_routing(
    department_id: str | None, approver_id: str | None
) -> tuple[Department | None, User | None]:
    """Validate a (department, approver) pair before it is written to a submission.

    The pairing is the part a hand-rolled request could forge -- naming an HR
    admin against the ISMS department would route the request to people who
    cannot see it. Checked server-side for that reason, not for UX.
    """
    if not department_id:
        return None, None

    try:
        department = await Department.get(department_id)
    except Exception:  # noqa: BLE001 -- malformed ObjectId from an untrusted body
        department = None
    if department is None or not department.is_active:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That department is not available")

    if not approver_id:
        return department, None

    approver = next((u for u in await hosts_for(department_id) if str(u.id) == approver_id), None)
    if approver is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"That person does not approve visits for {department.name}",
        )
    return department, approver


def allowed_department_ids(rules: list[HostRule], answers: dict) -> set[str] | None:
    """The departments the Host picker may offer for these answers, or None for all.

    The first rule whose field holds its value wins. Mirrored in the frontend
    (lib/rhf-rules.ts::allowedDepartmentIds) to filter the picker; this is the copy
    that decides.
    """
    for rule in rules:
        if answers.get(rule.field) == rule.equals:
            return set(rule.department_ids)
    return None


def enforce_host_rules(
    rules: list[HostRule], answers: dict, department: Department | None, host_email: str | None
) -> None:
    """Refuse a host the template's rules do not allow for these answers. The picker
    hides the others, but that is UX. An unlisted host by email would sidestep the
    rule, so it is refused too. No department at all (a staff walk-in not routed yet)
    is allowed."""
    allowed = allowed_department_ids(rules, answers)
    if allowed is None:
        return
    if host_email or (department is not None and str(department.id) not in allowed):
        raise ValidationFailed(
            {"requested_approver_id": "That host is not available for this purpose of visit."}
        )


async def validate_unlisted_host(
    email: str | None, *, department_id: str | None, approver_id: str | None
) -> None:
    """Shared by the visitor portal and the staff walk-in form: an unlisted host is
    named by email instead of picked from the list, never both, and only once an
    office admin is configured to receive it.

    Local import of notify: notify imports `approvers_for` from this module at
    module level, so importing notify back at module level here would be circular.
    """
    if not email:
        return
    from app.services import notify

    if department_id or approver_id:
        raise ValidationFailed(
            {"requested_host_email": 'Choose either a listed host or "someone else", not both.'}
        )
    prefs = await notify.current()
    if not (prefs.office_admin_user_id or prefs.office_admin_email):
        raise ValidationFailed(
            {
                "requested_host_email": "Requests to someone not on the list are "
                "not accepted yet. Please choose from the list, or call reception."
            }
        )
    domain = email.rpartition("@")[2].lower()
    allowed = {d.lower() for d in prefs.allowed_host_email_domains}
    if domain not in allowed:
        names = " or ".join(prefs.allowed_host_email_domains)
        raise ValidationFailed(
            {"requested_host_email": f"Please use a {names} email address for your host."}
        )


async def create_submission(
    template: FormTemplate,
    cleaned: dict,
    files: list[FileRef],
    *,
    department: Department | None,
    approver: User | None,
    submitted_by: str | None,
    submitted_by_email: str | None,
    source: SubmissionSource,
    # The only defaulted argument here, unlike the required-even-when-None ones above:
    # a host named by email instead of picked from the approver list is the portal's
    # case alone, and the staff route has no such answer to state either way.
    requested_host_email: str | None = None,
) -> FormSubmission:
    # The id is minted here instead of by the insert, so the visitor's reference is
    # derived from it and stored by the same write. Deriving it afterwards would need a
    # second save, and the gap between the two is a submission nobody can look up.
    submission_id = PydanticObjectId()
    return await FormSubmission(
        id=submission_id,
        template_id=str(template.id),
        template_name=template.name,
        # The whole point: freeze the field definitions with the answers.
        template_snapshot=template.fields,
        data=cleaned,
        files=files,
        department_id=str(department.id) if department else None,
        department_name=department.name if department else None,
        requested_approver_id=str(approver.id) if approver else None,
        requested_approver_name=approver.full_name if approver else None,
        requested_host_email=requested_host_email,
        # Asked of the snapshot by type, not by field name -- templates are
        # user-defined and a form need not call its date field "visit_date".
        scheduled_at=local_to_utc(
            first_value(template.fields, cleaned, "date"),
            first_value(template.fields, cleaned, "time"),
        ),
        # What the visitor quotes to read their status, and what the badge prints.
        reference=reference_of(submission_id),
        source=source,
        submitted_by=submitted_by,
        submitted_by_email=submitted_by_email,
    ).insert()
