# Three-dot action menus for Users and Departments

Status: approved for planning
Date: 2026-08-31

## Problem

The Users and Departments admin tables spell out every row action as its own button
(Disable/Enable, Delete, Deactivate/Reactivate). Neither table has a way to edit a
record after creation — the create form is the only place `full_name` or a
department's `name`/`slug`/`description` can be set. Departments also have no delete
at all today, by design (`routers/departments.py::update_department`'s docstring: "no
delete route exists: submissions hold a department_id forever, and deleting one would
orphan every record it owns").

This replaces the button rows with a single three-dot menu per row (Edit, Delete,
Deactivate/Reactivate) and adds the two missing capabilities: editing, and a
department delete that handles its linked submissions instead of refusing to exist.

## Shared UI primitives (`frontend/components/ui.tsx`)

Two additions, no new dependency:

- **`Menu`/`MenuItem`** — a three-dot trigger button and a dropdown list. The dropdown
  is rendered through `createPortal(..., document.body)` and positioned in `fixed`
  coordinates computed from the trigger's `getBoundingClientRect()` on open, closing on
  outside-click or Escape. A normally-positioned (non-portaled) dropdown would be
  clipped by the tables' `overflow-x-auto` wrapper, so portaling is required, not
  cosmetic.
- **`Modal`** — a thin wrapper around the native `<dialog>` element (`showModal()` /
  `close()` driven by an `open` prop), used only where a form needs to live inside a
  confirmation (Edit forms, the department delete/reassign dialog). Plain
  destructive-but-fieldless confirms (delete user, deactivate/reactivate either entity)
  keep using `window.confirm()`, matching the existing pattern — no reason to move
  those into a modal.

Both are generic (no Users/Departments-specific logic) and used identically by both
pages, which is what justifies adding them to the shared primitives file rather than
one page's local component.

## Users page (`frontend/app/(app)/admin/users/page.tsx`)

Action column becomes: `[Approve]` (unchanged, only for a rejected row) followed by a
single `[⋯]` menu. The "you" guard (disabling actions against your own account) is
unchanged, just moved from per-button `disabled` onto the equivalent menu items.

Menu items, top to bottom:

1. **Edit** — opens a `Modal` with two fields: full name (prefilled) and an optional
   new temporary password (blank = leave unchanged, same `min 8 chars` rule as create).
   Submits via the existing `PATCH /users/{id}` (`UserUpdateIn` already accepts
   `full_name` and `password` — no backend change). Role and department assignment
   stay exactly where they are today: the inline `<Select>`/`DepartmentPicker` in the
   table, unrelated to this menu.
2. **Deactivate** / **Reactivate** — same `is_active` toggle mutation as today, moved
   from its own button into the menu; label follows `user.is_active` as before.
3. **Delete** — same `window.confirm(...)` with the existing warning text, then
   `DELETE /users/{id}`, moved from its own button into the menu.

No backend changes for Users — `update_user`/`delete_user` already support everything
this needs.

## Departments page (`frontend/app/(app)/admin/departments/page.tsx`)

Action column becomes a single `[⋯]` menu (no more single Deactivate/Reactivate
button).

Menu items:

1. **Edit** — opens a `Modal` with name, slug, description prefilled (same fields and
   validation as the create form: slug pattern `^[a-z0-9-]+$`, name required). Submits
   via the existing `PATCH /departments/{id}` (`DepartmentUpdateIn` gains `slug` — see
   backend section below; `name`/`description` already supported).
2. **Deactivate** / **Reactivate** — same `is_active` toggle as today, moved into the
   menu.
3. **Delete** (new) — opens a `Modal`:
   - On open, fetch a count of submissions referencing this department via the
     existing `GET /submissions?department_id={id}&page_size=1` (reads the response's
     `total`). This mirrors the exact preview-before-destroy pattern the records-purge
     feature already uses in `frontend/app/(app)/settings/page.tsx` (`PurgeSection`,
     `["purge-preview", from, to]` query against `page_size: 1`).
   - **0 linked submissions**: a plain confirmation ("Delete {name}? This cannot be
     undone.") and a Delete button.
   - **N > 0 linked submissions**: text stating the count, plus a choice:
     - a `<Select>` of the *other* active departments ("Reassign {N} request(s) to:"),
       or
     - a "Leave unassigned" option (radio-style toggle between the two, defaulting to
       the reassign option pre-selected to the first available active department when
       one exists, otherwise defaulting to "Leave unassigned" since there is nothing to
       reassign to).
   - Confirm calls the new `DELETE /departments/{id}` (below) with `reassign_to` set to
     the chosen department id, or omitted when "Leave unassigned" is chosen.
   - On success: close the modal, invalidate `["departments"]` and `["users"]` (matches
     the existing `invalidate()` used by create/update), show nothing further — the row
     disappearing from the table is the confirmation.

## Backend changes

`backend/app/schemas.py`

- `DepartmentUpdateIn` gains `slug: str | None = Field(default=None, pattern=r"^[a-z0-9-]+$", max_length=80)`.
- New `DepartmentDeleteResult` isn't needed — the route returns 204, matching
  `delete_user`.

`backend/app/routers/departments.py`

- `update_department`: no code change needed beyond the schema gaining `slug` — it
  already applies `payload.model_dump(exclude_unset=True)` generically. Add a 409 if
  the new slug collides with a different department (same check `create_department`
  already does for creation, reused here: `Department.find_one(Department.slug ==
  payload.slug)` and compare the found id against the one being edited).
- New route:

  ```python
  @router.delete("/{department_id}", status_code=status.HTTP_204_NO_CONTENT)
  async def delete_department(
      department_id: str,
      request: Request,
      reassign_to: str | None = Query(default=None),
      actor: User = Depends(require_super_admin),
  ):
  ```

  Behavior:
  1. 404 if `department_id` doesn't resolve to a `Department`.
  2. If `reassign_to` is given: 400 if it equals `department_id` (can't reassign to
     itself); 404 if it doesn't resolve to a `Department`.
  3. Bulk-update every `FormSubmission` with `department_id == department_id`:
     - reassign path: set `department_id` and `department_name` to the target
       department's id/name (same denormalization `create_submission` already
       performs — this is not a new concept, just applied in bulk).
     - orphan path (`reassign_to` omitted): set `department_id = None` only.
       `department_name` is left as-is — it is already stored on every submission
       independently (see `models.py::FormSubmission.department_name`), so the
       record stays human-readable exactly the way the `Department` docstring's
       "a dangling id would make old records unreadable" concern describes wanting
       to avoid. Setting `department_id` to `None` (a value the field already
       allows) rather than leaving a dangling, now-nonexistent id is what keeps
       `_load_for`'s existing `None`-department handling (already exercised by the
       unlisted-host-request feature) correct for these rows going forward.
  4. Delete the `Department` document.
  5. `audit.log("department_deleted", "department", department_id, actor=actor,
     request=request, name=..., slug=..., reassigned_to=reassign_to,
     submissions_affected=<count from step 3>)` — logged with the identifying fields
     inline, same reasoning `delete_user` already documents for why (no document left
     to resolve the id against afterward).

  No change to `Department`'s docstring claim about deletion being impossible needs to
  survive — it's updated to describe the reassign-or-orphan behavior instead of "never
  deleted".

No change to `routers/users.py` — already supports everything the Users menu needs.

## What's explicitly out of scope

- No email editing for users (backend has no email-update support today; adding it —
  uniqueness re-check, etc. — was considered and declined).
- No bulk actions (multi-select delete/deactivate).
- No cleanup of an admin user's `departments` list when one of their assigned
  departments is deleted — the existing `DepartmentPicker` already renders an unknown
  id as "Unknown department" with a working remove (×) button, so a stale id is
  self-healing through UI already in place, not a dangling reference nobody can see or
  fix.
- No change to who can reach these pages/menus (still super-admin-only, unchanged
  route guards).

## Testing

- Backend (`backend/tests/test_api.py` or a new `test_departments.py`-style module,
  following existing test file conventions):
  - `PATCH /departments/{id}` with a new slug succeeds; with a slug colliding with
    another department 409s.
  - `DELETE /departments/{id}` with no linked submissions: department gone, 204.
  - `DELETE /departments/{id}?reassign_to={other}`: submissions that had
    `department_id == id` now have `department_id == other` and
    `department_name == other.name`.
  - `DELETE /departments/{id}` with no `reassign_to` and linked submissions:
    submissions now have `department_id is None`, `department_name` unchanged from
    before.
  - `DELETE /departments/{id}?reassign_to={id}` (self) → 400.
  - `DELETE /departments/{id}?reassign_to={unknown}` → 404.
  - Non-super-admin callers 403 on the new route (matches the router's existing
    dependency-level check — one assertion is enough to confirm it's wired the same
    way as the other routes here).
  - `audit_log` gains a `department_deleted` entry with `submissions_affected`
    matching the count actually changed.
- Frontend: no existing frontend test suite to extend (matches this codebase's current
  practice — see the unlisted-host-requests spec's testing section). Manual check via
  the `run` flow: open both admin pages, exercise Edit/Deactivate/Reactivate/Delete
  from the new menu on a department with zero, and then with several, linked
  submissions, and on a user; confirm the portaled menu isn't clipped by the table's
  horizontal scroll, and that Escape/outside-click close it.
