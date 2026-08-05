"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Alert, Button, Card, Input, Label, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import type { Department } from "@/lib/types";

/** Super admin only. Departments own approval: a request goes to the department the
 * visitor picked, and any of its admins can act on it.
 *
 * There is no delete. Submissions carry a department_id forever, so removing one
 * would orphan every record it owns -- deactivating takes it off the visitor portal,
 * which is what "remove" means here. */
export default function DepartmentsPage() {
  const queryClient = useQueryClient();
  const [failure, setFailure] = useState<string | null>(null);
  const [form, setForm] = useState({ name: "", slug: "", description: "" });

  const { data, isLoading, error } = useQuery<Department[]>({
    queryKey: ["departments"],
    queryFn: api.listDepartments,
  });

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["departments"] });
    queryClient.invalidateQueries({ queryKey: ["users"] });
  };
  const onError = (mutationError: unknown) =>
    setFailure(mutationError instanceof Error ? mutationError.message : "Action failed");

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
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={update.isPending}
                      onClick={() =>
                        update.mutate({
                          id: department.id,
                          changes: { is_active: !department.is_active },
                        })
                      }
                    >
                      {department.is_active ? "Deactivate" : "Reactivate"}
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function slugify(value: string): string {
  return value
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");
}
