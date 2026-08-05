from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.auth import require_super_admin
from app.models import Department, User
from app.schemas import ApproverOut, DepartmentIn, DepartmentOut, DepartmentUpdateIn
from app.services import audit
from app.services.routing import approvers_for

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
    # Two queries, not one per department. Every admin's `departments` array is
    # already indexed, so one $in fetch plus a grouping pass in Python replaces the
    # N round trips this used to make -- and a super admin opening the Departments
    # page paid all of them in series.
    admins = await User.find({"role": "admin", "is_active": True}).sort("+full_name").to_list()
    by_department: dict[str, list[User]] = {}
    for admin in admins:
        for department_id in admin.departments:
            by_department.setdefault(department_id, []).append(admin)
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
    """Rename, redescribe, or deactivate. No delete route exists: submissions hold
    a department_id forever, and deleting one would orphan every record it owns.
    Deactivating hides it from the visitor portal, which is what "remove" means
    here."""
    department = await Department.get(department_id)
    if department is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Department not found")

    changes = payload.model_dump(exclude_unset=True)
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
