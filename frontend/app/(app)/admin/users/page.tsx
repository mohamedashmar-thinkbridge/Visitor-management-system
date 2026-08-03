"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Alert, Button, Card, Input, Label, Select, Spinner, StatusBadge } from "@/components/ui";
import { api } from "@/lib/api";
import type { User } from "@/lib/types";
import { useSession } from "@/lib/use-session";

export default function UsersPage() {
  const queryClient = useQueryClient();
  const { user: me } = useSession();
  const [failure, setFailure] = useState<string | null>(null);
  const [form, setForm] = useState({
    email: "",
    password: "",
    full_name: "",
    role: "receptionist",
  });

  const { data, isLoading, error } = useQuery<User[]>({
    queryKey: ["users"],
    queryFn: api.listUsers,
  });

  const invalidate = () => queryClient.invalidateQueries({ queryKey: ["users"] });
  const onError = (mutationError: unknown) =>
    setFailure(mutationError instanceof Error ? mutationError.message : "Action failed");

  const create = useMutation({
    mutationFn: () => api.createUser(form),
    onSuccess: () => {
      setForm({ email: "", password: "", full_name: "", role: "receptionist" });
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

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-bold">Users</h1>
        <p className="mt-1 text-ink-soft">
          Receptionists register visits; administrators approve them and build forms.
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
              onChange={(event) => setForm({ ...form, role: event.target.value })}
            >
              <option value="receptionist">Receptionist</option>
              <option value="admin">Administrator</option>
            </Select>
          </div>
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

      {data && (
        <div className="overflow-x-auto rounded-xl border border-line">
          <table className="w-full min-w-[36rem] text-left text-sm">
            <thead className="bg-lavender text-xs uppercase tracking-wide text-ink-soft">
              <tr>
                <th className="px-4 py-3 font-semibold">Name</th>
                <th className="px-4 py-3 font-semibold">Email</th>
                <th className="px-4 py-3 font-semibold">Role</th>
                <th className="px-4 py-3 font-semibold">State</th>
                <th className="px-4 py-3" />
              </tr>
            </thead>
            <tbody>
              {data.map((user) => {
                const isMe = user.id === me?.id;
                return (
                  <tr key={user.id} className="border-t border-line">
                    <td className="px-4 py-3 font-semibold text-ink">
                      {user.full_name}
                      {isMe && <span className="ml-2 text-xs text-ink-soft">(you)</span>}
                    </td>
                    <td className="px-4 py-3 text-ink-soft">{user.email}</td>
                    <td className="px-4 py-3">
                      <Select
                        className="h-9 max-w-[10rem] text-sm"
                        value={user.role}
                        disabled={isMe || update.isPending}
                        aria-label={`Role for ${user.full_name}`}
                        onChange={(event) =>
                          update.mutate({ id: user.id, changes: { role: event.target.value } })
                        }
                      >
                        <option value="receptionist">Receptionist</option>
                        <option value="admin">Administrator</option>
                      </Select>
                    </td>
                    <td className="px-4 py-3">
                      <StatusBadge status={user.is_active ? "approved" : "archived"} />
                    </td>
                    <td className="px-4 py-3 text-right">
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={isMe || update.isPending}
                        onClick={() =>
                          update.mutate({
                            id: user.id,
                            changes: { is_active: !user.is_active },
                          })
                        }
                      >
                        {user.is_active ? "Disable" : "Enable"}
                      </Button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
