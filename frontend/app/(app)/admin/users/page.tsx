"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useState } from "react";

import { Alert, Button, Card, Input, Label, Menu, MenuItem, Modal, Select, Spinner, StatusBadge } from "@/components/ui";
import { api } from "@/lib/api";
import { ROLE_LABELS, type Department, type Role, type User } from "@/lib/types";
import { useSession } from "@/lib/use-session";

const ROLES: Role[] = ["receptionist", "admin", "super_admin"];

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Action failed";
}

export default function UsersPage() {
  const queryClient = useQueryClient();
  const { user: me } = useSession();
  const [failure, setFailure] = useState<string | null>(null);
  const [editingUser, setEditingUser] = useState<User | null>(null);
  const [form, setForm] = useState<{
    email: string;
    password: string;
    full_name: string;
    role: Role;
    departments: string[];
  }>({
    email: "",
    password: "",
    full_name: "",
    role: "receptionist",
    departments: [],
  });

  const { data, isLoading, error } = useQuery<User[]>({
    queryKey: ["users"],
    queryFn: api.listUsers,
  });

  const { data: departments } = useQuery<Department[]>({
    queryKey: ["departments"],
    queryFn: api.listDepartments,
  });

  const invalidate = () => queryClient.invalidateQueries({ queryKey: ["users"] });
  const onError = (mutationError: unknown) => setFailure(errorMessage(mutationError));

  const create = useMutation({
    mutationFn: () => api.createUser(form),
    onSuccess: () => {
      setForm({ email: "", password: "", full_name: "", role: "receptionist", departments: [] });
      setFailure(null);
      invalidate();
    },
    onError,
  });

  const update = useMutation({
    mutationFn: ({ id, changes }: { id: string; changes: Record<string, unknown> }) =>
      api.updateUser(id, changes),
    onSuccess: () => {
      setFailure(null);
      invalidate();
    },
    onError,
  });

  const remove = useMutation({
    mutationFn: (id: string) => api.deleteUser(id),
    onSuccess: () => {
      setFailure(null);
      invalidate();
    },
    onError,
  });

  // Requests are answered in their own card above; the table below is the roll of
  // people who already have an answer, approved or declined.
  const pending = (data ?? []).filter((user) => user.access_status === "pending");
  const settled = (data ?? []).filter((user) => user.access_status !== "pending");

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-bold">Users</h1>
        <p className="mt-1 max-w-3xl text-ink-soft">
          Receptionists register visits and staff the desk. Department admins approve requests for
          the departments you assign them. Super admins own departments, users and forms.
        </p>
      </header>

      {failure && <Alert>{failure}</Alert>}

      <Card className="space-y-4">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-ink-soft">Add a user</h2>
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <Label htmlFor="u-name">Full name</Label>
            <Input
              id="u-name"
              className="mt-1.5"
              value={form.full_name}
              onChange={(event) => setForm({ ...form, full_name: event.target.value })}
            />
          </div>
          <div>
            <Label htmlFor="u-email">Email</Label>
            <Input
              id="u-email"
              type="email"
              className="mt-1.5"
              value={form.email}
              onChange={(event) => setForm({ ...form, email: event.target.value })}
            />
          </div>
          <div>
            <Label htmlFor="u-password">Temporary password</Label>
            <Input
              id="u-password"
              type="password"
              className="mt-1.5"
              value={form.password}
              onChange={(event) => setForm({ ...form, password: event.target.value })}
            />
            <p className="mt-1 text-xs text-ink-soft">At least 8 characters.</p>
          </div>
          <div>
            <Label htmlFor="u-role">Role</Label>
            <Select
              id="u-role"
              className="mt-1.5"
              value={form.role}
              onChange={(event) =>
                setForm({ ...form, role: event.target.value as Role, departments: [] })
              }
            >
              {ROLES.map((role) => (
                <option key={role} value={role}>
                  {ROLE_LABELS[role]}
                </option>
              ))}
            </Select>
          </div>

          {/* A department admin is scoped by this list. A super admin isn't --
              they already approve everything -- but may still carry one purely
              as a label of what they primarily handle. */}
          {(form.role === "admin" || form.role === "super_admin") && (
            <div className="sm:col-span-2">
              <Label>Departments they approve for</Label>
              <p className="mt-0.5 text-sm text-ink-soft">
                {form.role === "admin"
                  ? "They see and approve requests for these only. Leave it empty and they approve nothing."
                  : "Optional label only -- a super admin already approves every department's requests."}
              </p>
              <DepartmentPicker
                departments={departments}
                selected={form.departments}
                onChange={(next) => setForm((current) => ({ ...current, departments: next }))}
              />
            </div>
          )}
        </div>
        <Button
          onClick={() => create.mutate()}
          disabled={
            create.isPending ||
            !form.email ||
            form.password.length < 8 ||
            !form.full_name.trim()
          }
        >
          {create.isPending ? "Creating..." : "Create user"}
        </Button>
      </Card>

      {error && <Alert>{(error as Error).message}</Alert>}
      {isLoading && <Spinner label="Loading users" />}

      {/* Access requests first, and only when there are any. Somebody signed in with
          their work account and is now blocked waiting on this screen -- burying that
          under the full user table is how a new starter spends a morning locked out. */}
      {pending.length > 0 && (
        <Card className="space-y-4 border-amber-300 bg-amber-50/40">
          <div>
            <h2 className="text-sm font-semibold uppercase tracking-wide text-ink-soft">
              Access requests ({pending.length})
            </h2>
            <p className="mt-1 text-sm text-ink-soft">
              These people signed in with their Microsoft work account. They have proved who
              they are — choose what they may do, then approve. They cannot sign in until you
              do.
            </p>
          </div>
          <ul className="space-y-3">
            {pending.map((user) => (
              <PendingRequest
                key={user.id}
                user={user}
                departments={departments}
                busy={update.isPending}
                onApprove={(changes) =>
                  update.mutate({ id: user.id, changes: { ...changes, access_status: "approved" } })
                }
                onDecline={() =>
                  update.mutate({ id: user.id, changes: { access_status: "rejected" } })
                }
              />
            ))}
          </ul>
        </Card>
      )}

      {data && (
        <div className="overflow-x-auto rounded-xl border border-line">
          <table className="w-full min-w-[36rem] text-left text-sm">
            <thead className="bg-lavender text-xs uppercase tracking-wide text-ink-soft">
              <tr>
                <th className="px-4 py-3 font-semibold">Name</th>
                <th className="px-4 py-3 font-semibold">Email</th>
                <th className="px-4 py-3 font-semibold">Role</th>
                <th className="px-4 py-3 font-semibold">Departments</th>
                <th className="px-4 py-3 font-semibold">State</th>
                <th className="px-4 py-3" />
              </tr>
            </thead>
            <tbody>
              {settled.map((user) => {
                const isMe = user.id === me?.id;
                return (
                  <tr key={user.id} className="border-t border-line align-top">
                    <td className="px-4 py-3 font-semibold text-ink">
                      {user.full_name}
                      {isMe && <span className="ml-2 text-xs text-ink-soft">(you)</span>}
                    </td>
                    <td className="px-4 py-3 text-ink-soft">{user.email}</td>
                    <td className="px-4 py-3">
                      <Select
                        className="h-9 min-w-[12.5rem] text-sm"
                        value={user.role}
                        disabled={isMe || update.isPending}
                        aria-label={`Role for ${user.full_name}`}
                        onChange={(event) =>
                          update.mutate({ id: user.id, changes: { role: event.target.value } })
                        }
                      >
                        {ROLES.map((role) => (
                          <option key={role} value={role}>
                            {ROLE_LABELS[role]}
                          </option>
                        ))}
                      </Select>
                    </td>
                    <td className="px-4 py-3">
                      {user.role === "admin" || user.role === "super_admin" ? (
                        <>
                          <DepartmentPicker
                            departments={departments}
                            selected={user.departments}
                            disabled={update.isPending}
                            onChange={(departments) =>
                              update.mutate({ id: user.id, changes: { departments } })
                            }
                          />
                          {/* null is the default: admins are listed, super admins
                              are not. Ticking is an explicit choice either way, and
                              hiding someone never stops them approving. */}
                          <label className="mt-2 flex items-center gap-2 text-sm">
                            <input
                              type="checkbox"
                              disabled={update.isPending}
                              checked={user.show_as_host ?? user.role === "admin"}
                              onChange={(event) =>
                                update.mutate({
                                  id: user.id,
                                  changes: { show_as_host: event.target.checked },
                                })
                              }
                            />
                            Show in host list
                          </label>
                          {user.role === "super_admin" &&
                            user.show_as_host &&
                            user.departments.length === 0 && (
                              <p className="mt-1 text-xs font-semibold text-amber-700">
                                Pick a department — hosts are listed under one
                              </p>
                            )}
                          {/* A super admin approves everything regardless of what's
                              ticked here, so the empty-queue warning is only true
                              for an admin. */}
                          {user.role === "admin" && user.departments.length === 0 && (
                            <p className="mt-1.5 text-xs font-semibold text-amber-700">
                              No department — approves nothing yet
                            </p>
                          )}
                        </>
                      ) : (
                        <span className="text-ink-soft">—</span>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      {/* Declined outranks disabled: both block sign-in, but "declined"
                          says an admin looked at a request and said no, which is the
                          answer somebody chasing their access is actually after. */}
                      <StatusBadge
                        status={
                          user.access_status === "rejected"
                            ? "rejected"
                            : user.is_active
                              ? "approved"
                              : "archived"
                        }
                      />
                    </td>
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
                          <MenuItem
                            disabled={isMe}
                            onClick={() => {
                              update.reset();
                              setEditingUser(user);
                            }}
                          >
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
                  </tr>
                );
              })}
            </tbody>
          </table>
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
            error={update.isError ? errorMessage(update.error) : null}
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

/** One person waiting on a decision, with the two things a decision needs: what role
 * they get, and — for a department admin — which departments.
 *
 * Holds its own role and department state rather than lifting it to the page: each
 * request is answered independently, and a single shared draft would let a super admin
 * approving three new starters in a row apply the second one's departments to the
 * third. Nothing is sent until Approve. */
function PendingRequest({
  user,
  departments,
  busy,
  onApprove,
  onDecline,
}: {
  user: User;
  departments: Department[] | undefined;
  busy: boolean;
  onApprove: (changes: { role: Role; departments: string[] }) => void;
  onDecline: () => void;
}) {
  const [role, setRole] = useState<Role>("receptionist");
  const [selected, setSelected] = useState<string[]>([]);

  return (
    <li className="rounded-lg border border-line bg-white p-4">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <p className="font-semibold text-ink">{user.full_name}</p>
        <p className="text-sm text-ink-soft">{user.email}</p>
      </div>

      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        <div>
          <Label htmlFor={`role-${user.id}`}>Role</Label>
          <Select
            id={`role-${user.id}`}
            className="mt-1.5 h-10 text-sm"
            value={role}
            disabled={busy}
            onChange={(event) => {
              setRole(event.target.value as Role);
              setSelected([]);
            }}
          >
            {ROLES.map((option) => (
              <option key={option} value={option}>
                {ROLE_LABELS[option]}
              </option>
            ))}
          </Select>
        </div>
        {(role === "admin" || role === "super_admin") && (
          <div>
            <Label>Departments they approve for</Label>
            <DepartmentPicker
              departments={departments}
              selected={selected}
              disabled={busy}
              onChange={setSelected}
            />
          </div>
        )}
      </div>

      <div className="mt-4 flex flex-wrap gap-2">
        <Button size="sm" disabled={busy} onClick={() => onApprove({ role, departments: selected })}>
          Approve as {ROLE_LABELS[role].toLowerCase()}
        </Button>
        <Button
          variant="ghost"
          size="sm"
          className="text-rose-700 hover:bg-rose-50 hover:text-rose-800"
          disabled={busy}
          onClick={() => {
            if (
              window.confirm(
                `Decline access for ${user.full_name} (${user.email})?\n\n` +
                  "They will be told they do not have access, and signing in again will " +
                  "not re-open the request. You can approve them later from the table below.",
              )
            )
              onDecline();
          }}
        >
          Decline
        </Button>
      </div>
    </li>
  );
}

/** A dropdown that adds one department at a time, plus a removable chip for each one
 * already assigned.
 *
 * Not `<select multiple>`: it needs ctrl-click to add a second value, silently drops
 * the rest if you plain-click one, and collapses to a scrolling stub on a phone. Not
 * a checkbox grid either — that grows a column of ticks per department and buries
 * the two that are actually set. Add-and-chip stays legible at twenty departments
 * and needs no keyboard trick to use. */
function DepartmentPicker({
  departments,
  selected,
  disabled,
  onChange,
}: {
  departments: Department[] | undefined;
  selected: string[];
  disabled?: boolean;
  onChange: (next: string[]) => void;
}) {
  const active = (departments ?? []).filter((department) => department.is_active);
  const available = active.filter((department) => !selected.includes(department.id));
  const nameOf = (id: string) =>
    departments?.find((department) => department.id === id)?.name ?? "Unknown department";

  if (active.length === 0) {
    return (
      <p className="mt-1.5 text-sm text-ink-soft">
        No active departments yet — create one first.
      </p>
    );
  }

  return (
    <div className="mt-1.5 space-y-2">
      {selected.length > 0 && (
        <ul className="flex flex-wrap gap-2">
          {selected.map((id) => (
            <li key={id}>
              <span className="inline-flex items-center gap-1.5 rounded-full bg-brand-50 py-1 pl-3 pr-1 text-sm font-semibold text-brand-700">
                {nameOf(id)}
                <button
                  type="button"
                  disabled={disabled}
                  aria-label={`Remove ${nameOf(id)}`}
                  onClick={() => onChange(selected.filter((item) => item !== id))}
                  className="flex h-5 w-5 items-center justify-center rounded-full hover:bg-brand-200 disabled:opacity-50"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </span>
            </li>
          ))}
        </ul>
      )}

      <Select
        // Always shows the prompt: this is an "add one" action, not a bound value.
        value=""
        className="h-10 w-full min-w-[11rem] text-sm"
        disabled={disabled || available.length === 0}
        aria-label="Add a department"
        onChange={(event) => event.target.value && onChange([...selected, event.target.value])}
      >
        <option value="">
          {available.length === 0 ? "All assigned" : selected.length === 0 ? "Choose…" : "Add…"}
        </option>
        {available.map((department) => (
          <option key={department.id} value={department.id}>
            {department.name}
          </option>
        ))}
      </Select>
    </div>
  );
}

/** Full name and an optional password reset. Role and departments stay on the table's
 * own inline controls -- this modal only covers what nothing else on the page already
 * edits. Local state, reset per user via the `key={editingUser.id}` the caller passes,
 * the same trick `RetentionCard` in settings/page.tsx uses to reset on a fresh value. */
function EditUserForm({
  user,
  busy,
  error,
  onSave,
}: {
  user: User;
  busy: boolean;
  error: string | null;
  onSave: (changes: { full_name: string; password?: string }) => void;
}) {
  const [fullName, setFullName] = useState(user.full_name);
  const [password, setPassword] = useState("");
  const passwordInvalid = password.length > 0 && password.length < 8;

  return (
    <div className="space-y-4">
      {error && <Alert>{error}</Alert>}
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
