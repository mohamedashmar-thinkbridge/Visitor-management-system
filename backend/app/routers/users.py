from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.auth import hash_password, require_admin
from app.models import User
from app.schemas import UserCreateIn, UserOut, UserUpdateIn
from app.services import audit

router = APIRouter(prefix="/users", tags=["users"], dependencies=[Depends(require_admin)])


def _out(user: User) -> UserOut:
    return UserOut(
        id=str(user.id),
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        is_active=user.is_active,
    )


@router.get("", response_model=list[UserOut])
async def list_users():
    return [_out(u) for u in await User.find_all().sort("+email").to_list()]


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def create_user(payload: UserCreateIn, request: Request, actor: User = Depends(require_admin)):
    email = payload.email.lower()
    if await User.find_one(User.email == email):
        raise HTTPException(status.HTTP_409_CONFLICT, "A user with that email already exists")

    user = await User(
        email=email,
        password_hash=hash_password(payload.password),
        full_name=payload.full_name,
        role=payload.role,
    ).insert()
    await audit.log(
        "user_created", "user", str(user.id), actor=actor, request=request, role=payload.role
    )
    return _out(user)


@router.patch("/{user_id}", response_model=UserOut)
async def update_user(
    user_id: str, payload: UserUpdateIn, request: Request, actor: User = Depends(require_admin)
):
    user = await User.get(user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")

    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    if password := changes.pop("password", None):
        user.password_hash = hash_password(password)
    for key, value in changes.items():
        setattr(user, key, value)

    # An admin locking or demoting themselves would strand the platform.
    if str(user.id) == str(actor.id) and (user.role != "admin" or not user.is_active):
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
