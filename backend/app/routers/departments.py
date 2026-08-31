from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.auth import require_super_admin
from app.models import Department, User
from app.schemas import ApproverOut, DepartmentIn, DepartmentOut, DepartmentUpdateIn
from app.services import audit
from app.services.routing import approvers_by_department, approvers_for

router = APIRouter(
    prefix="/departments", tags=["departments"], dependencies=[Depends(require_super_admin)]
)


def _out(d: Department, approvers: list[User]) -> DepartmentOut:
    return DepartmentOut(
        id=str(d.id),
        name=d.name,
        slug=d.slug,
        description=d.description,
        is_active=d.is_active,
        approvers=[ApproverOut(id=str(u.id), full_name=u.full_name) for u in approvers],
    )


@router.get("", response_model=list[DepartmentOut])
async def list_departments():
    """Every department, active or not, each with the admins assigned to it -- the
    super admin needs to see the gap when a department has nobody."""
    departments = await Department.find_all().sort("+name").to_list()
    # Two queries, not one per department. The grouping moved to routing.py once the
    # visitor portal turned out to need the same thing on the first screen it loads.
    by_department = await approvers_by_department()
    return [_out(d, by_department.get(str(d.id), [])) for d in departments]


@router.post("", response_model=DepartmentOut, status_code=status.HTTP_201_CREATED)
async def create_department(
    payload: DepartmentIn, request: Request, actor: User = Depends(require_super_admin)
):
    if await Department.find_one(Department.slug == payload.slug):
        raise HTTPException(status.HTTP_409_CONFLICT, "A department with that slug already exists")
    department = await Department(**payload.model_dump()).insert()
    await audit.log(
        "department_created",
        "department",
        str(department.id),
        actor=actor,
        request=request,
        slug=department.slug,
    )
    return _out(department, [])


@router.patch("/{department_id}", response_model=DepartmentOut)
async def update_department(
    department_id: str,
    payload: DepartmentUpdateIn,
    request: Request,
    actor: User = Depends(require_super_admin),
):
    """Rename, redescribe, re-slug, or deactivate. Deleting one is a separate route --
    see delete_department below -- because it has to decide what happens to every
    submission that named this department first."""
    department = await Department.get(department_id)
    if department is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Department not found")

    changes = payload.model_dump(exclude_unset=True)
    if "slug" in changes and changes["slug"] != department.slug:
        existing = await Department.find_one(Department.slug == changes["slug"])
        if existing is not None and str(existing.id) != department_id:
            raise HTTPException(status.HTTP_409_CONFLICT, "A department with that slug already exists")

    for key, value in changes.items():
        setattr(department, key, value)
    await department.save()

    await audit.log(
        "department_updated",
        "department",
        str(department.id),
        actor=actor,
        request=request,
        fields=sorted(changes.keys()),
    )
    return _out(department, await approvers_for(str(department.id)))
