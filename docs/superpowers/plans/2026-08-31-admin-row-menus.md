# Admin row action menus (Users / Departments) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the per-action buttons on the Users and Departments admin tables with a
three-dot menu (Edit / Deactivate-Reactivate / Delete), add the editing capability
neither table has today, and add department deletion — currently impossible — with a
choice to reassign or orphan the submissions that reference it.

**Architecture:** Two new generic UI primitives (`Menu`/`MenuItem`, `Modal`) added to
the shared `components/ui.tsx`. One new backend route,
`DELETE /departments/{department_id}`, that reassigns-or-orphans linked
`FormSubmission`s before deleting the `Department`. `PATCH /departments/{id}` gains
`slug` as an editable field. No other backend routes change — `PATCH`/`DELETE
/users/{id}` already support everything the Users menu needs.

**Tech Stack:** FastAPI + Beanie/Mongo (backend), Next.js + React Query + Tailwind
(frontend), pytest + httpx `AsyncClient` (backend tests). No new dependency on either
side — the menu uses `react-dom`'s `createPortal` (already part of `react-dom`) and the
modal uses the native `<dialog>` element.

Spec: `docs/superpowers/specs/2026-08-31-admin-row-menus-design.md`

---

## Task 1: Backend — department `slug` becomes editable

**Files:**
- Modify: `backend/app/schemas.py:81-84` (`DepartmentUpdateIn`)
- Modify: `backend/app/routers/departments.py:54-82` (`update_department`)
- Test: `backend/tests/test_api.py` (extends `test_only_a_super_admin_manages_departments`, around line 1056)

- [ ] **Step 1: Write the failing test**

Open `backend/tests/test_api.py` and replace the body of
`test_only_a_super_admin_manages_departments` (currently lines 1056-1071) with the same
content plus a new block at the end:

```python
async def test_only_a_super_admin_manages_departments(admin, hr, desk, depts):
    for client in (hr, desk):
        assert (await client.get("/departments")).status_code == 403
        assert (await client.post("/departments", json={"name": "X", "slug": "x"})).status_code == 403

    created = await admin.post("/departments", json={"name": "Legal", "slug": "legal"})
    assert created.status_code == 201
    assert created.json()["approvers"] == []  # nobody assigned yet, and it shows

    duplicate = await admin.post("/departments", json={"name": "Legal 2", "slug": "legal"})
    assert duplicate.status_code == 409

    # Deactivated, never orphaned by a toggle: submissions hold a department_id forever
    # until an explicit delete (see the department-deletion tests below) decides what
    # happens to them.
    patched = await admin.patch(f"/departments/{created.json()['id']}", json={"is_active": False})
    assert patched.status_code == 200 and patched.json()["is_active"] is False
    assert (await admin.get("/departments")).json()  # still listed for the owner

    # Name, slug and description are all editable after creation.
    renamed = await admin.patch(
        f"/departments/{created.json()['id']}",
        json={"name": "Legal Affairs", "slug": "legal-affairs", "description": "Contracts and disputes."},
    )
    assert renamed.status_code == 200
    body = renamed.json()
    assert body["name"] == "Legal Affairs"
    assert body["slug"] == "legal-affairs"
    assert body["description"] == "Contracts and disputes."

    # A slug collision on edit is rejected the same way it is on create.
    collide = await admin.patch(
        f"/departments/{created.json()['id']}", json={"slug": "hr"}
    )
    assert collide.status_code == 409
```

The collision check at the end reuses the `hr` department the `depts` fixture already
inserted (`depts["hr"].slug == "hr"`), which is why `depts` is now a parameter.

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd backend && uv run pytest tests/test_api.py -k test_only_a_super_admin_manages_departments -v`
Expected: FAIL — the rename assertions fail (slug is silently ignored, `pydantic`
strips unknown fields) and/or the collision check returns 200 instead of 409.

- [ ] **Step 3: Implement**

In `backend/app/schemas.py`, change `DepartmentUpdateIn` (currently):

```python
class DepartmentUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    is_active: bool | None = None
```

to:

```python
class DepartmentUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    slug: str | None = Field(default=None, pattern=r"^[a-z0-9-]+$", max_length=80)
    description: str | None = Field(default=None, max_length=500)
    is_active: bool | None = None
```

In `backend/app/routers/departments.py`, change `update_department` (currently lines
54-82) to check for a slug collision before applying changes:

```python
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
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `cd backend && uv run pytest tests/test_api.py -k test_only_a_super_admin_manages_departments -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/schemas.py backend/app/routers/departments.py backend/tests/test_api.py
git commit -m "feat: allow editing a department's slug"
```

---

## Task 2: Backend — `DELETE /departments/{id}` with reassign-or-orphan

**Files:**
- Modify: `backend/app/models.py:208-213` (`Department` docstring)
- Modify: `backend/app/routers/departments.py` (add the new route + imports)
- Test: `backend/tests/test_api.py` (new tests, placed after
  `test_only_a_super_admin_manages_departments`)

- [ ] **Step 1: Write the failing tests**

Add these to `backend/tests/test_api.py`, directly after
`test_only_a_super_admin_manages_departments`:

```python
async def test_deleting_a_department_with_no_submissions_just_deletes_it(admin, depts):
    legal = await Department(name="Legal", slug="legal").insert()

    deleted = await admin.delete(f"/departments/{legal.id}")
    assert deleted.status_code == 204

    remaining = {d["slug"] for d in (await admin.get("/departments")).json()}
    assert "legal" not in remaining

    entry = await AuditLog.find_one({"action": "department_deleted", "entity_id": str(legal.id)})
    assert entry is not None
    assert entry.meta["submissions_affected"] == 0
    assert entry.meta["reassigned_to"] is None


async def test_deleting_a_department_can_reassign_its_submissions(public, admin, seeded, depts):
    request = await _request_from_visitor(public, seeded, depts, department="hr")
    hr_id = str(depts["hr"].id)
    isms_id = str(depts["isms"].id)

    deleted = await admin.delete(f"/departments/{hr_id}?reassign_to={isms_id}")
    assert deleted.status_code == 204

    submission = await FormSubmission.get(request["id"])
    assert submission.department_id == isms_id
    assert submission.department_name == "ISMS"

    entry = await AuditLog.find_one({"action": "department_deleted", "entity_id": hr_id})
    assert entry.meta["submissions_affected"] == 1
    assert entry.meta["reassigned_to"] == isms_id


async def test_deleting_a_department_can_orphan_its_submissions(public, admin, seeded, depts):
    request = await _request_from_visitor(public, seeded, depts, department="hr")
    hr_id = str(depts["hr"].id)

    deleted = await admin.delete(f"/departments/{hr_id}")
    assert deleted.status_code == 204

    submission = await FormSubmission.get(request["id"])
    assert submission.department_id is None
    # The name survives the id: the record stays readable, it just belongs to nobody.
    assert submission.department_name == "HR"


async def test_deleting_a_department_rejects_bad_reassignment_targets(admin, depts):
    hr_id = str(depts["hr"].id)

    self_reassign = await admin.delete(f"/departments/{hr_id}?reassign_to={hr_id}")
    assert self_reassign.status_code == 400

    unknown = await admin.delete(f"/departments/{hr_id}?reassign_to=000000000000000000000000")
    assert unknown.status_code == 404

    # Neither attempt actually deleted it.
    assert (await admin.get(f"/departments")).json()


async def test_deleting_a_department_requires_super_admin(hr, depts):
    assert (await hr.delete(f"/departments/{depts['hr'].id}")).status_code == 403
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd backend && uv run pytest tests/test_api.py -k test_deleting_a_department -v`
Expected: FAIL with 404/405 (no such route exists yet).

- [ ] **Step 3: Implement**

In `backend/app/models.py`, replace the `Department` docstring (currently lines
208-213):

```python
class Department(Document):
    """HR, ISMS, SDLC ... Created by a super admin, approved for by its admins.

    Never deleted, only deactivated: a submission keeps its department_id forever
    and a dangling id would make old records unreadable.
    """
```

with:

```python
class Department(Document):
    """HR, ISMS, SDLC ... Created by a super admin, approved for by its admins.

    Deactivating just hides it from the visitor portal. Deleting it outright is also
    possible -- see routers/departments.py::delete_department -- but only after every
    submission that named it has been reassigned to another department or had its
    department_id cleared; a submission is never left pointing at an id that no longer
    resolves to anything.
    """
```

In `backend/app/routers/departments.py`, change the imports at the top from:

```python
from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.auth import require_super_admin
from app.models import Department, User
from app.schemas import ApproverOut, DepartmentIn, DepartmentOut, DepartmentUpdateIn
from app.services import audit
from app.services.routing import approvers_by_department, approvers_for
```

to:

```python
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.auth import require_super_admin
from app.models import Department, FormSubmission, User
from app.schemas import ApproverOut, DepartmentIn, DepartmentOut, DepartmentUpdateIn
from app.services import audit
from app.services.routing import approvers_by_department, approvers_for
```

Then append this route at the end of the file, after `update_department`:

```python
@router.delete("/{department_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_department(
    department_id: str,
    request: Request,
    reassign_to: str | None = Query(default=None),
    actor: User = Depends(require_super_admin),
):
    """Delete outright. Every submission that pointed at this department is updated
    first -- reassigned to `reassign_to` if given, otherwise its department_id is
    cleared to None while department_name (already denormalised on FormSubmission,
    the same way template_snapshot is) keeps the record readable. Loops and saves one
    submission at a time rather than a bulk update, matching services/purge.py's own
    style for the same reason: this is an infrequent super-admin action, not a hot
    path, and a per-document loop is what the rest of this codebase already does."""
    department = await Department.get(department_id)
    if department is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Department not found")

    target = None
    if reassign_to is not None:
        if reassign_to == department_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Cannot reassign a department to itself")
        target = await Department.get(reassign_to)
        if target is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Reassignment target not found")

    affected = 0
    async for submission in FormSubmission.find(FormSubmission.department_id == department_id):
        if target is not None:
            submission.department_id = str(target.id)
            submission.department_name = target.name
        else:
            submission.department_id = None
        await submission.save()
        affected += 1

    await department.delete()
    await audit.log(
        "department_deleted",
        "department",
        department_id,
        actor=actor,
        request=request,
        name=department.name,
        slug=department.slug,
        reassigned_to=reassign_to,
        submissions_affected=affected,
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd backend && uv run pytest tests/test_api.py -k "test_deleting_a_department or test_only_a_super_admin_manages_departments" -v`
Expected: PASS, all 6 tests.

- [ ] **Step 5: Run the full backend suite to check nothing else broke**

Run: `cd backend && uv run pytest -q`
Expected: PASS (same pass count as before this task, plus the 5 new tests).

- [ ] **Step 6: Commit**

```bash
git add backend/app/models.py backend/app/routers/departments.py backend/tests/test_api.py
git commit -m "feat: allow deleting a department, reassigning or orphaning its submissions"
```

---

## Task 3: Frontend — shared `Menu`/`MenuItem`/`Modal` primitives and API client

**Files:**
- Modify: `frontend/components/ui.tsx`
- Modify: `frontend/lib/api.ts:119-120` (departments section)

- [ ] **Step 1: Add the primitives to `ui.tsx`**

At the top of `frontend/components/ui.tsx`, change:

```tsx
import { cva, type VariantProps } from "class-variance-authority";
import * as React from "react";

import { cn } from "@/lib/utils";
```

to:

```tsx
import { cva, type VariantProps } from "class-variance-authority";
import { MoreVertical, X } from "lucide-react";
import * as React from "react";
import { createPortal } from "react-dom";

import { cn } from "@/lib/utils";
```

Then append these two exports at the end of the file (after `EmptyState`):

```tsx
/** A three-dot trigger and a dropdown of `MenuItem`s.
 *
 * Portaled to `document.body` rather than positioned inline: both tables that use
 * this wrap in `overflow-x-auto` for horizontal scroll, which would clip an
 * absolutely-positioned dropdown living inside it. Position is computed from the
 * trigger's own bounding box on open, so it tracks wherever the row happens to be. */
export function Menu({ label, children }: { label: string; children: React.ReactNode }) {
  const [open, setOpen] = React.useState(false);
  const [pos, setPos] = React.useState({ top: 0, left: 0 });
  const buttonRef = React.useRef<HTMLButtonElement>(null);
  const menuRef = React.useRef<HTMLDivElement>(null);

  React.useEffect(() => {
    if (!open) return;
    function onPointerDown(event: MouseEvent) {
      const target = event.target as Node;
      if (menuRef.current?.contains(target) || buttonRef.current?.contains(target)) return;
      setOpen(false);
    }
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  const toggle = () => {
    if (!open && buttonRef.current) {
      const rect = buttonRef.current.getBoundingClientRect();
      setPos({ top: rect.bottom + 4, left: rect.right });
    }
    setOpen((current) => !current);
  };

  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={toggle}
        className="inline-flex h-9 w-9 items-center justify-center rounded-lg text-ink-soft hover:bg-lavender hover:text-ink"
      >
        <MoreVertical className="h-4 w-4" />
      </button>
      {open &&
        createPortal(
          <div
            ref={menuRef}
            role="menu"
            style={{ position: "fixed", top: pos.top, left: pos.left, transform: "translateX(-100%)" }}
            className="z-50 min-w-[10rem] overflow-hidden rounded-lg border border-line bg-white py-1 shadow-lg"
            onClick={() => setOpen(false)}
          >
            {children}
          </div>,
          document.body,
        )}
    </>
  );
}

export function MenuItem({
  danger,
  className,
  ...props
}: React.ComponentProps<"button"> & { danger?: boolean }) {
  return (
    <button
      type="button"
      role="menuitem"
      className={cn(
        "block w-full px-3 py-2 text-left text-sm text-ink hover:bg-lavender disabled:pointer-events-none disabled:opacity-50",
        danger && "text-rose-700 hover:bg-rose-50",
        className,
      )}
      {...props}
    />
  );
}

/** A form-holding confirmation the plain `window.confirm()` used elsewhere in these
 * screens can't express. Wraps the native `<dialog>` element rather than hand-rolling
 * a backdrop and focus trap -- both come free with `showModal()`. */
export function Modal({
  open,
  onClose,
  title,
  children,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  children: React.ReactNode;
}) {
  const ref = React.useRef<HTMLDialogElement>(null);

  React.useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) dialog.close();
  }, [open]);

  return (
    <dialog
      ref={ref}
      onClose={onClose}
      onCancel={onClose}
      className="w-full max-w-md rounded-xl border border-line bg-white p-6 shadow-xl backdrop:bg-ink/40"
    >
      <div className="flex items-start justify-between gap-4">
        <h2 className="text-lg font-bold text-ink">{title}</h2>
        <button type="button" aria-label="Close" onClick={onClose} className="text-ink-soft hover:text-ink">
          <X className="h-5 w-5" />
        </button>
      </div>
      <div className="mt-4">{children}</div>
    </dialog>
  );
}
```

- [ ] **Step 2: Add the delete-department API call**

In `frontend/lib/api.ts`, change:

```ts
  updateDepartment: (id: string, payload: Record<string, unknown>) =>
    request<Department>(`/departments/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
```

to:

```ts
  updateDepartment: (id: string, payload: Record<string, unknown>) =>
    request<Department>(`/departments/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteDepartment: (id: string, reassignTo: string | null) =>
    request<void>(`/departments/${id}${reassignTo ? `?reassign_to=${reassignTo}` : ""}`, {
      method: "DELETE",
    }),
```

- [ ] **Step 3: Type-check**

Run: `cd frontend && npx tsc --noEmit`
Expected: no new errors (the primitives and the new API call are unused so far, which
`tsc` does not flag — only `eslint`'s `no-unused-vars` would, and these are exported,
not local unused bindings).

- [ ] **Step 4: Commit**

```bash
git add frontend/components/ui.tsx frontend/lib/api.ts
git commit -m "feat: add Menu/MenuItem/Modal primitives and deleteDepartment API call"
```

---

## Task 4: Frontend — Users page menu + Edit modal

**Files:**
- Modify: `frontend/app/(app)/admin/users/page.tsx`

- [ ] **Step 1: Update imports and add edit-modal state**

Change the import line (currently line 7):

```tsx
import { Alert, Button, Card, Input, Label, Select, Spinner, StatusBadge } from "@/components/ui";
```

to:

```tsx
import { Alert, Button, Card, Input, Label, Menu, MenuItem, Modal, Select, Spinner, StatusBadge } from "@/components/ui";
```

In the `UsersPage` component, after the existing `const [failure, setFailure] = useState<string | null>(null);` (line 17), add:

```tsx
  const [editingUser, setEditingUser] = useState<User | null>(null);
```

- [ ] **Step 2: Replace the action cell**

Replace the whole action `<td>` block (currently lines 288-344, from
`<td className="px-4 py-3">` through its closing `</td>`) with:

```tsx
                    <td className="px-4 py-3">
                      <div className="flex justify-end gap-1">
                        {/* A declined request would otherwise be a dead end -- the row
                            sits there with no way back short of deleting it. */}
                        {user.access_status === "rejected" && (
                          <Button
                            variant="ghost"
                            size="sm"
                            disabled={update.isPending}
                            onClick={() =>
                              update.mutate({
                                id: user.id,
                                changes: { access_status: "approved" },
                              })
                            }
                          >
                            Approve
                          </Button>
                        )}
                        <Menu label={`Actions for ${user.full_name}`}>
                          <MenuItem disabled={isMe} onClick={() => setEditingUser(user)}>
                            Edit
                          </MenuItem>
                          <MenuItem
                            disabled={isMe || update.isPending}
                            onClick={() =>
                              update.mutate({
                                id: user.id,
                                changes: { is_active: !user.is_active },
                              })
                            }
                          >
                            {user.is_active ? "Deactivate" : "Reactivate"}
                          </MenuItem>
                          {/* Deactivate is the reversible one and stays first. Delete is
                              not, so it asks -- window.confirm rather than another modal,
                              and it cannot be missed. */}
                          <MenuItem
                            danger
                            disabled={isMe || remove.isPending}
                            onClick={() => {
                              if (
                                window.confirm(
                                  `Delete ${user.full_name} (${user.email})?\n\n` +
                                    "Their access ends immediately, including any session they " +
                                    "have open. Visits they submitted or approved stay on the " +
                                    "record. This cannot be undone — use Deactivate if you may " +
                                    "want the account back.",
                                )
                              )
                                remove.mutate(user.id);
                            }}
                          >
                            Delete
                          </MenuItem>
                        </Menu>
                      </div>
                    </td>
```

- [ ] **Step 3: Render the Edit modal**

Immediately after the closing `</div>` of the `{data && (...)}`  block that renders the
table (currently ending at line 351, `</div>` before the final `</div>\n    </div>\n  );`
of the component), add the modal invocation. The end of the component currently reads:

```tsx
        </div>
      )}
    </div>
  );
}
```

Change it to:

```tsx
        </div>
      )}

      <Modal
        open={editingUser !== null}
        onClose={() => setEditingUser(null)}
        title="Edit user"
      >
        {editingUser && (
          <EditUserForm
            key={editingUser.id}
            user={editingUser}
            busy={update.isPending}
            onSave={(changes) =>
              update.mutate(
                { id: editingUser.id, changes },
                { onSuccess: () => setEditingUser(null) },
              )
            }
          />
        )}
      </Modal>
    </div>
  );
}
```

- [ ] **Step 4: Add the `EditUserForm` component**

At the end of the file, after the `DepartmentPicker` function (after its closing `}`),
add:

```tsx
/** Full name and an optional password reset. Role and departments stay on the table's
 * own inline controls -- this modal only covers what nothing else on the page already
 * edits. Local state, reset per user via the `key={editingUser.id}` the caller passes,
 * the same trick `RetentionCard` in settings/page.tsx uses to reset on a fresh value. */
function EditUserForm({
  user,
  busy,
  onSave,
}: {
  user: User;
  busy: boolean;
  onSave: (changes: { full_name: string; password?: string }) => void;
}) {
  const [fullName, setFullName] = useState(user.full_name);
  const [password, setPassword] = useState("");
  const passwordInvalid = password.length > 0 && password.length < 8;

  return (
    <div className="space-y-4">
      <div>
        <Label htmlFor="edit-u-name">Full name</Label>
        <Input
          id="edit-u-name"
          className="mt-1.5"
          value={fullName}
          onChange={(event) => setFullName(event.target.value)}
        />
      </div>
      <div>
        <Label htmlFor="edit-u-password">New temporary password</Label>
        <Input
          id="edit-u-password"
          type="password"
          className="mt-1.5"
          invalid={passwordInvalid}
          value={password}
          onChange={(event) => setPassword(event.target.value)}
        />
        <p className="mt-1 text-xs text-ink-soft">
          Leave blank to keep their current password. At least 8 characters if set.
        </p>
      </div>
      <Button
        disabled={busy || !fullName.trim() || passwordInvalid}
        onClick={() =>
          onSave({ full_name: fullName.trim(), ...(password ? { password } : {}) })
        }
      >
        {busy ? "Saving..." : "Save"}
      </Button>
    </div>
  );
}
```

- [ ] **Step 5: Type-check**

Run: `cd frontend && npx tsc --noEmit`
Expected: no errors.

- [ ] **Step 6: Commit**

```bash
git add "frontend/app/(app)/admin/users/page.tsx"
git commit -m "feat: three-dot action menu and edit modal on the Users table"
```

---

## Task 5: Frontend — Departments page menu, Edit modal, Delete-with-reassign modal

**Files:**
- Modify: `frontend/app/(app)/admin/departments/page.tsx`

- [ ] **Step 1: Update imports and add modal state**

Change the import lines (currently lines 3-8):

```tsx
"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Alert, Button, Card, Input, Label, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import type { Department } from "@/lib/types";
```

to:

```tsx
"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Alert, Button, Card, Input, Label, Menu, MenuItem, Modal, Select, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import type { Department } from "@/lib/types";
```

In `DepartmentsPage`, after `const [form, setForm] = useState({ name: "", slug: "", description: "" });` (line 19), add:

```tsx
  const [editingDepartment, setEditingDepartment] = useState<Department | null>(null);
  const [deletingDepartment, setDeletingDepartment] = useState<Department | null>(null);
```

- [ ] **Step 2: Add the delete mutation**

After the existing `update` mutation (ending at line 56, right before the `return (`),
add:

```tsx
  const deleteDept = useMutation({
    mutationFn: ({ id, reassignTo }: { id: string; reassignTo: string | null }) =>
      api.deleteDepartment(id, reassignTo),
    onSuccess: () => {
      setFailure(null);
      setDeletingDepartment(null);
      invalidate();
    },
    onError,
  });
```

- [ ] **Step 3: Replace the action cell**

Replace the action `<td>` block (currently lines 178-192, from
`<td className="px-4 py-3 text-right">` through its closing `</td>`) with:

```tsx
                  <td className="px-4 py-3 text-right">
                    <Menu label={`Actions for ${department.name}`}>
                      <MenuItem onClick={() => setEditingDepartment(department)}>Edit</MenuItem>
                      <MenuItem
                        disabled={update.isPending}
                        onClick={() =>
                          update.mutate({
                            id: department.id,
                            changes: { is_active: !department.is_active },
                          })
                        }
                      >
                        {department.is_active ? "Deactivate" : "Reactivate"}
                      </MenuItem>
                      <MenuItem danger onClick={() => setDeletingDepartment(department)}>
                        Delete
                      </MenuItem>
                    </Menu>
                  </td>
```

- [ ] **Step 4: Render the two modals**

The component currently ends (lines 198-201):

```tsx
      )}
    </div>
  );
}
```

Change it to:

```tsx
      )}

      <Modal
        open={editingDepartment !== null}
        onClose={() => setEditingDepartment(null)}
        title="Edit department"
      >
        {editingDepartment && (
          <EditDepartmentForm
            key={editingDepartment.id}
            department={editingDepartment}
            busy={update.isPending}
            onSave={(changes) =>
              update.mutate(
                { id: editingDepartment.id, changes },
                { onSuccess: () => setEditingDepartment(null) },
              )
            }
          />
        )}
      </Modal>

      <Modal
        open={deletingDepartment !== null}
        onClose={() => setDeletingDepartment(null)}
        title={`Delete ${deletingDepartment?.name ?? ""}`}
      >
        {deletingDepartment && (
          <DeleteDepartmentForm
            key={deletingDepartment.id}
            department={deletingDepartment}
            departments={data}
            busy={deleteDept.isPending}
            onConfirm={(reassignTo) =>
              deleteDept.mutate({ id: deletingDepartment.id, reassignTo })
            }
          />
        )}
      </Modal>
    </div>
  );
}
```

- [ ] **Step 5: Add `EditDepartmentForm` and `DeleteDepartmentForm`**

At the end of the file, after the `slugify` function, add:

```tsx
/** Name, slug and description -- the same three fields the create form above takes,
 * prefilled. Local state reset per department via the `key={editingDepartment.id}`
 * the caller passes. */
function EditDepartmentForm({
  department,
  busy,
  onSave,
}: {
  department: Department;
  busy: boolean;
  onSave: (changes: { name: string; slug: string; description: string | null }) => void;
}) {
  const [name, setName] = useState(department.name);
  const [slug, setSlug] = useState(department.slug);
  const [description, setDescription] = useState(department.description ?? "");

  return (
    <div className="space-y-4">
      <div>
        <Label htmlFor="edit-d-name">Name</Label>
        <Input
          id="edit-d-name"
          className="mt-1.5"
          value={name}
          onChange={(event) => setName(event.target.value)}
        />
      </div>
      <div>
        <Label htmlFor="edit-d-slug">Slug</Label>
        <Input
          id="edit-d-slug"
          className="mt-1.5"
          value={slug}
          onChange={(event) => setSlug(slugify(event.target.value))}
        />
        <p className="mt-1 text-xs text-ink-soft">Lowercase letters, numbers and dashes.</p>
      </div>
      <div>
        <Label htmlFor="edit-d-desc">Description</Label>
        <Input
          id="edit-d-desc"
          className="mt-1.5"
          value={description}
          onChange={(event) => setDescription(event.target.value)}
        />
      </div>
      <Button
        disabled={busy || !name.trim() || !slug.trim()}
        onClick={() =>
          onSave({ name: name.trim(), slug: slug.trim(), description: description.trim() || null })
        }
      >
        {busy ? "Saving..." : "Save"}
      </Button>
    </div>
  );
}

/** Previews how many visitor requests reference this department before deleting it,
 * and -- only when that count is above zero -- asks what should happen to them: move
 * to another active department, or lose the reference (the request itself is
 * untouched; only department_id is cleared, and department_name, already stored
 * independently on every submission, keeps the row readable).
 *
 * Reuses the same preview-before-destroy shape the records-purge feature in
 * settings/page.tsx already established (`PurgeSection`, `page_size: 1` against the
 * existing submissions list, reading `total`) rather than a bespoke counting route. */
function DeleteDepartmentForm({
  department,
  departments,
  busy,
  onConfirm,
}: {
  department: Department;
  departments: Department[] | undefined;
  busy: boolean;
  onConfirm: (reassignTo: string | null) => void;
}) {
  const { data: preview, isFetching } = useQuery({
    queryKey: ["department-submission-count", department.id],
    queryFn: () => api.listSubmissions({ department_id: department.id, page_size: 1 }),
  });
  const total = preview?.total ?? 0;

  const alternatives = (departments ?? []).filter(
    (candidate) => candidate.id !== department.id && candidate.is_active,
  );
  const [reassignTo, setReassignTo] = useState<string>(alternatives[0]?.id ?? "");
  const [orphan, setOrphan] = useState(alternatives.length === 0);

  if (isFetching) return <Spinner label="Checking linked visitor requests" />;

  if (total === 0) {
    return (
      <div className="space-y-4">
        <p className="text-sm text-ink-soft">
          No visitor requests reference this department. This cannot be undone.
        </p>
        <Button variant="danger" disabled={busy} onClick={() => onConfirm(null)}>
          {busy ? "Deleting..." : "Delete"}
        </Button>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <Alert tone="warning">
        {total} visitor request{total === 1 ? "" : "s"} reference this department. Choose what
        happens to them before it is deleted.
      </Alert>

      <div className="space-y-2">
        <label className="flex items-start gap-2 text-sm">
          <input
            type="radio"
            name="delete-department-choice"
            className="mt-1"
            checked={!orphan}
            disabled={alternatives.length === 0}
            onChange={() => setOrphan(false)}
          />
          <span className="flex-1">
            <span className="font-semibold text-ink">Reassign them to</span>
            <Select
              className="mt-1.5 h-10 text-sm"
              value={reassignTo}
              disabled={orphan || alternatives.length === 0}
              onChange={(event) => setReassignTo(event.target.value)}
            >
              {alternatives.length === 0 && <option value="">No other active department</option>}
              {alternatives.map((candidate) => (
                <option key={candidate.id} value={candidate.id}>
                  {candidate.name}
                </option>
              ))}
            </Select>
          </span>
        </label>
        <label className="flex items-center gap-2 text-sm font-semibold text-ink">
          <input
            type="radio"
            name="delete-department-choice"
            checked={orphan}
            onChange={() => setOrphan(true)}
          />
          Leave them unassigned
        </label>
      </div>

      <Button
        variant="danger"
        disabled={busy || (!orphan && !reassignTo)}
        onClick={() => onConfirm(orphan ? null : reassignTo)}
      >
        {busy ? "Deleting..." : `Delete ${department.name}`}
      </Button>
    </div>
  );
}
```

- [ ] **Step 6: Type-check**

Run: `cd frontend && npx tsc --noEmit`
Expected: no errors.

- [ ] **Step 7: Commit**

```bash
git add "frontend/app/(app)/admin/departments/page.tsx"
git commit -m "feat: three-dot action menu, edit modal, and delete-with-reassign on the Departments table"
```

---

## Task 6: Manual verification

**No files change in this task** — it exercises what Tasks 3-5 built, since this
frontend has no test suite (matching the rest of this codebase — see the spec's
Testing section).

- [ ] **Step 1: Start the app**

Use the `run` skill (or, if unavailable, `cd backend && uv run uvicorn app.main:app --reload`
in one terminal and `cd frontend && npm run dev` in another) and sign in as a seeded
super admin.

- [ ] **Step 2: Users page**

Go to `/admin/users`. For an existing user:
- Open the `⋯` menu, click **Edit**, change the full name, leave the password blank,
  Save. Confirm the table row shows the new name and no session was invalidated
  (`credentials_changed_at` untouched — the row's role dropdown should still work
  without re-login).
- Open the menu again, click **Edit**, set a new password (8+ chars), Save. Confirm no
  error.
- Click **Deactivate** from the menu; confirm the State badge flips to the inactive
  style, and the same menu item now reads **Reactivate**.
- Click **Delete**, confirm the browser `confirm()` dialog, confirm the row disappears.
- Confirm the menu on your own row has Edit/Deactivate/Delete all disabled (you can't
  act on yourself), matching the pre-existing guard.
- Scroll the table horizontally on a narrow window and confirm the dropdown is not
  clipped, and that clicking outside it or pressing Escape closes it.

- [ ] **Step 3: Departments page**

Go to `/admin/departments`.
- Create a department with no visitors routed to it yet. Open its `⋯` menu, click
  **Delete** — confirm the modal shows the zero-submissions message (no reassignment
  UI) and deletes on confirm.
- Create another department, submit a visitor request against it from the public
  portal (`/`) so it has a linked submission, then open **Delete** on it from the admin
  page — confirm the modal shows the "N visitor request(s)" warning with a
  pre-selected reassignment target; complete the reassignment and confirm the request
  (visible on the Requests screen) now shows the target department.
- Repeat with a department that has a linked submission, but this time choose **Leave
  them unassigned** — confirm the request's department shows as blank/"—" on the
  Requests screen (wherever `department_name` is null-rendered) while its recorded
  department name field, if displayed anywhere read-only, still shows the original
  name.
- Open **Edit** on a department, change its name/slug/description, Save, confirm the
  row updates.
- Click **Deactivate**/**Reactivate** from the menu and confirm the State badge
  updates.

- [ ] **Step 4: Report results**

Note any deviation from the above in the session — this plan does not create a
follow-up file for it; fix inline and re-verify the affected step.
