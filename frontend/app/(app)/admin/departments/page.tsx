"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Alert, Button, Card, Input, Label, Menu, MenuItem, Modal, Select, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import type { Department } from "@/lib/types";

/** Super admin only. Departments own approval: a request goes to the department the
 * visitor picked, and any of its admins can act on it.
 *
 * Deactivating takes it off the visitor portal without touching anything it owns.
 * Deleting it outright is also possible, but only through a dialog that first asks
 * what should happen to the submissions that named it -- see DeleteDepartmentForm. */
export default function DepartmentsPage() {
  const queryClient = useQueryClient();
  const [failure, setFailure] = useState<string | null>(null);
  const [form, setForm] = useState({ name: "", slug: "", description: "" });
  const [editingDepartment, setEditingDepartment] = useState<Department | null>(null);
  const [deletingDepartment, setDeletingDepartment] = useState<Department | null>(null);

  const { data, isLoading, error } = useQuery<Department[]>({
    queryKey: ["departments"],
    queryFn: api.listDepartments,
  });

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["departments"] });
    queryClient.invalidateQueries({ queryKey: ["users"] });
  };
  const onError = (mutationError: unknown) => setFailure(errorMessage(mutationError));

  const create = useMutation({
    mutationFn: () =>
      api.createDepartment({
        name: form.name.trim(),
        slug: form.slug.trim(),
        description: form.description.trim() || null,
      }),
    onSuccess: () => {
      setForm({ name: "", slug: "", description: "" });
      setFailure(null);
      invalidate();
    },
    onError,
  });

  const update = useMutation({
    mutationFn: ({ id, changes }: { id: string; changes: Record<string, unknown> }) =>
      api.updateDepartment(id, changes),
    onSuccess: () => {
      setFailure(null);
      invalidate();
    },
    onError,
  });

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

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-bold">Departments</h1>
        <p className="mt-1 max-w-3xl text-ink-soft">
          A visitor picks one of these, and its admins approve the request. Assign admins on the
          Users screen.
        </p>
      </header>

      {failure && <Alert>{failure}</Alert>}

      <Card className="space-y-4">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-ink-soft">
          Add a department
        </h2>
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <Label htmlFor="d-name">Name</Label>
            <Input
              id="d-name"
              className="mt-1.5"
              placeholder="HR"
              value={form.name}
              onChange={(event) => {
                const name = event.target.value;
                setForm((current) => ({
                  ...current,
                  name,
                  // Suggest a slug while the field is untouched. Typing in it stops
                  // the suggestion, so a hand-picked slug is never overwritten.
                  slug: current.slug === slugify(current.name) ? slugify(name) : current.slug,
                }));
              }}
            />
          </div>
          <div>
            <Label htmlFor="d-slug">Slug</Label>
            <Input
              id="d-slug"
              className="mt-1.5"
              placeholder="hr"
              value={form.slug}
              onChange={(event) => setForm({ ...form, slug: slugify(event.target.value) })}
            />
            <p className="mt-1 text-xs text-ink-soft">Lowercase letters, numbers and dashes.</p>
          </div>
          <div className="sm:col-span-2">
            <Label htmlFor="d-desc">Description</Label>
            <Input
              id="d-desc"
              className="mt-1.5"
              placeholder="People, recruitment and interviews."
              value={form.description}
              onChange={(event) => setForm({ ...form, description: event.target.value })}
            />
          </div>
        </div>
        <Button
          onClick={() => create.mutate()}
          disabled={create.isPending || !form.name.trim() || !form.slug.trim()}
        >
          {create.isPending ? "Creating..." : "Create department"}
        </Button>
      </Card>

      {error && <Alert>{(error as Error).message}</Alert>}
      {isLoading && <Spinner label="Loading departments" />}

      {data && (
        <div className="overflow-x-auto rounded-xl border border-line">
          <table className="w-full min-w-[40rem] text-left text-sm">
            <thead className="bg-lavender text-xs uppercase tracking-wide text-ink-soft">
              <tr>
                <th className="px-4 py-3 font-semibold">Department</th>
                <th className="px-4 py-3 font-semibold">Approvers</th>
                <th className="px-4 py-3 font-semibold">State</th>
                <th className="px-4 py-3" />
              </tr>
            </thead>
            <tbody>
              {data.map((department) => (
                <tr key={department.id} className="border-t border-line align-top">
                  <td className="px-4 py-3">
                    <p className="font-semibold text-ink">{department.name}</p>
                    <p className="text-xs text-ink-soft">{department.slug}</p>
                    {department.description && (
                      <p className="mt-1 max-w-sm text-ink-soft">{department.description}</p>
                    )}
                  </td>
                  <td className="px-4 py-3">
                    {department.approvers.length > 0 ? (
                      <ul className="space-y-0.5">
                        {department.approvers.map((approver) => (
                          <li key={approver.id} className="text-ink">
                            {approver.full_name}
                          </li>
                        ))}
                      </ul>
                    ) : (
                      /* Not cosmetic: with nobody assigned, the portal hides this
                         department entirely, because a request here would go unread. */
                      <span className="font-semibold text-amber-700">
                        Nobody assigned — hidden from visitors
                      </span>
                    )}
                  </td>
                  <td className="px-4 py-3">
                    {/* Not StatusBadge: its vocabulary is approved/rejected, and a
                        department reading "Approved" is nonsense. */}
                    <span
                      className={`inline-flex rounded-full px-2.5 py-1 text-xs font-semibold ${
                        department.is_active
                          ? "bg-emerald-50 text-emerald-700"
                          : "bg-lavender text-ink-soft"
                      }`}
                    >
                      {department.is_active ? "Active" : "Inactive"}
                    </span>
                  </td>
                  <td className="px-4 py-3 text-right">
                    <Menu label={`Actions for ${department.name}`}>
                      <MenuItem
                        onClick={() => {
                          update.reset();
                          setEditingDepartment(department);
                        }}
                      >
                        Edit
                      </MenuItem>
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
                      <MenuItem
                        danger
                        onClick={() => {
                          deleteDept.reset();
                          setDeletingDepartment(department);
                        }}
                      >
                        Delete
                      </MenuItem>
                    </Menu>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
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
            error={update.isError ? errorMessage(update.error) : null}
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
            error={deleteDept.isError ? errorMessage(deleteDept.error) : null}
            onConfirm={(reassignTo) =>
              deleteDept.mutate({ id: deletingDepartment.id, reassignTo })
            }
          />
        )}
      </Modal>
    </div>
  );
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Action failed";
}

function slugify(value: string): string {
  return value
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");
}

/** Name, slug and description -- the same three fields the create form above takes,
 * prefilled. Local state reset per department via the `key={editingDepartment.id}`
 * the caller passes. */
function EditDepartmentForm({
  department,
  busy,
  error,
  onSave,
}: {
  department: Department;
  busy: boolean;
  error: string | null;
  onSave: (changes: { name: string; slug: string; description: string | null }) => void;
}) {
  const [name, setName] = useState(department.name);
  const [slug, setSlug] = useState(department.slug);
  const [description, setDescription] = useState(department.description ?? "");

  return (
    <div className="space-y-4">
      {error && <Alert>{error}</Alert>}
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
  error,
  onConfirm,
}: {
  department: Department;
  departments: Department[] | undefined;
  busy: boolean;
  error: string | null;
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
        {error && <Alert>{error}</Alert>}
        <p className="text-sm text-ink-soft">
          No visitor requests reference this department. Click Delete below to remove it
          permanently -- this cannot be reversed once done.
        </p>
        <Button variant="danger" disabled={busy} onClick={() => onConfirm(null)}>
          {busy ? "Deleting..." : "Delete"}
        </Button>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {error && <Alert>{error}</Alert>}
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
