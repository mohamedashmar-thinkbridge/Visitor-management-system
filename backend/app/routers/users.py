from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.auth import hash_password, require_super_admin
from app.models import Department, User, utcnow
from app.schemas import UserCreateIn, UserOut, UserUpdateIn
from app.services import audit

router = APIRouter(prefix="/users", tags=["users"], dependencies=[Depends(require_super_admin)])


def _out(user: User) -> UserOut:
    return UserOut(
        id=str(user.id),
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        departments=user.departments,
        is_active=user.is_active,
        access_status=user.access_status,
        show_as_host=user.show_as_host,
    )


async def _check_departments(ids: list[str]) -> None:
    """Reject unknown department ids at the boundary. An id that does not resolve
    would silently make the admin's `$in` filter match nothing, and the symptom --
    "I am an HR admin but my queue is empty" -- points nowhere near the cause."""
    for department_id in ids:
        try:
            found = await Department.get(department_id)
        except Exception:  # noqa: BLE001 -- malformed ObjectId
            found = None
        if found is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Unknown department: {department_id}")


@router.get("", response_model=list[UserOut])
async def list_users():
    return [_out(u) for u in await User.find_all().sort("+email").to_list()]


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: UserCreateIn, request: Request, actor: User = Depends(require_super_admin)
):
    email = payload.email.lower()
    if await User.find_one(User.email == email):
        raise HTTPException(status.HTTP_409_CONFLICT, "A user with that email already exists")
    await _check_departments(payload.departments)

    user = await User(
        email=email,
        password_hash=await hash_password(payload.password),
        full_name=payload.full_name,
        role=payload.role,
        # A department admin is scoped by this list; a super admin isn't, but may
        # still carry one purely as a label of what they primarily handle -- a
        # receptionist is the only role for which the list would be dead data.
        departments=payload.departments if payload.role in ("admin", "super_admin") else [],
    ).insert()
    await audit.log(
        "user_created",
        "user",
        str(user.id),
        actor=actor,
        request=request,
        role=payload.role,
        departments=user.departments,
    )
    return _out(user)


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(user_id: str, request: Request, actor: User = Depends(require_super_admin)):
    """Remove an account outright, whatever its role.

    A hard delete rather than a flag because `is_active` already exists for the
    reversible case: someone on leave, or an account being held. Delete is for an
    account that should not be in the list at all -- someone who left, or one created by
    mistake -- and leaving those as rows the list has to explain is what makes a user
    admin screen untrustworthy.

    Visit history survives it. Every reference a submission holds to a user -- who
    submitted it, who reviewed it, which approver it was routed to -- is stored beside a
    denormalised name or email, so an old record still reads correctly with the account
    gone. Their sessions die immediately: `current_user` re-reads the account on every
    request and 401s when it is missing.

    No separate "last super admin" guard: the actor cannot delete themselves, so a super
    admin is always left standing.
    """
    try:
        user = await User.get(user_id)
    except Exception:  # noqa: BLE001 -- malformed ObjectId from the path
        user = None
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    if str(user.id) == str(actor.id):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "You cannot delete your own account")

    # Logged before the delete, and with the identifying fields inline: afterwards there
    # is no document left to resolve the id against, and an audit entry that says only
    # "user_deleted 6a71..." answers nothing anybody asks later.
    await audit.log(
        "user_deleted",
        "user",
        str(user.id),
        actor=actor,
        request=request,
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        departments=user.departments,
    )
    await user.delete()


@router.patch("/{user_id}", response_model=UserOut)
async def update_user(
    user_id: str, payload: UserUpdateIn, request: Request, actor: User = Depends(require_super_admin)
):
    user = await User.get(user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")

    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    if password := changes.pop("password", None):
        user.password_hash = await hash_password(password)
    if "departments" in changes:
        await _check_departments(changes["departments"])
    demoted = "role" in changes and changes["role"] != user.role
    for key, value in changes.items():
        setattr(user, key, value)
    if user.role not in ("admin", "super_admin"):
        user.departments = []  # see create_user

    # End the sessions already issued to this account. A password reset that leaves the
    # old cookie working has not reset anything, and a demoted admin holding a token
    # minted as an admin keeps approving until it expires.
    if password or demoted:
        user.credentials_changed_at = utcnow()

    # A super admin locking or demoting themselves would strand the platform.
    # access_status is in here for the same reason as is_active: declining your own
    # account locks you out just as completely, and there is no route back in.
    if str(user.id) == str(actor.id) and (
        user.role != "super_admin" or not user.is_active or user.access_status != "approved"
    ):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "You cannot demote or disable yourself")

    await user.save()
    await audit.log(
        "user_updated",
        "user",
        str(user.id),
        actor=actor,
        request=request,
        fields=sorted(changes.keys()) + (["password"] if password else []),
    )
    return _out(user)
