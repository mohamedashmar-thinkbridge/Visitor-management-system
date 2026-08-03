"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import {
  Alert,
  Button,
  Card,
  EmptyState,
  FieldError,
  Input,
  Label,
  Spinner,
  StatusBadge,
} from "@/components/ui";
import { api } from "@/lib/api";
import type { FormTemplate } from "@/lib/types";
import { formatDateTime } from "@/lib/utils";

export default function AdminFormsPage() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [creating, setCreating] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  const { data, isLoading, error } = useQuery<FormTemplate[]>({
    queryKey: ["forms", "all"],
    queryFn: () => api.listForms(),
  });

  const create = useMutation({
    mutationFn: () =>
      api.createForm({
        name: name.trim(),
        slug: slugify(name),
        description: null,
        fields: [],
      }),
    onSuccess: (created) => {
      queryClient.invalidateQueries({ queryKey: ["forms"] });
      router.push(`/admin/forms/${created.id}`);
    },
    onError: (createError) =>
      setFailure(createError instanceof Error ? createError.message : "Could not create form"),
  });

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold">Form builder</h1>
          <p className="mt-1 text-ink-soft">
            Define the fields a form collects. Published forms become available at reception.
          </p>
        </div>
        <Button onClick={() => setCreating((open) => !open)} variant={creating ? "outline" : "primary"}>
          {creating ? "Cancel" : "New form"}
        </Button>
      </header>

      {creating && (
        <Card className="space-y-4">
          {failure && <Alert>{failure}</Alert>}
          <div>
            <Label htmlFor="new-name">Form name</Label>
            <Input
              id="new-name"
              autoFocus
              className="mt-1.5 max-w-md"
              placeholder="e.g. Contractor Check-in"
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
            {name.trim() && (
              <p className="mt-1 text-xs text-ink-soft">URL slug: {slugify(name)}</p>
            )}
            <FieldError>
              {name.trim() && !slugify(name) ? "Name must contain letters or numbers" : null}
            </FieldError>
          </div>
          <Button
            onClick={() => create.mutate()}
            disabled={!slugify(name) || create.isPending}
          >
            {create.isPending ? "Creating..." : "Create draft"}
          </Button>
        </Card>
      )}

      {error && <Alert>{(error as Error).message}</Alert>}
      {isLoading && <Spinner label="Loading forms" />}
      {data && data.length === 0 && (
        <EmptyState title="No forms yet" hint="Create one to get started." />
      )}

      <div className="space-y-3">
        {data?.map((form) => (
          <Card key={form.id} className="flex flex-wrap items-center justify-between gap-4 py-4">
            <div>
              <div className="flex items-center gap-3">
                <h2 className="font-semibold text-ink">{form.name}</h2>
                <StatusBadge status={form.status} />
              </div>
              <p className="mt-1 text-sm text-ink-soft">
                {form.fields.length} field{form.fields.length === 1 ? "" : "s"} · updated{" "}
                {formatDateTime(form.updated_at)}
              </p>
            </div>
            <Link href={`/admin/forms/${form.id}`}>
              <Button variant="outline" size="sm">
                {form.status === "archived" ? "View" : "Edit fields"}
              </Button>
            </Link>
          </Card>
        ))}
      </div>
    </div>
  );
}

function slugify(value: string): string {
  return value
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}
