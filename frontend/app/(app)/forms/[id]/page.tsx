"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { useForm } from "react-hook-form";

import { DynamicForm } from "@/components/dynamic-form";
import { Alert, Card, Spinner } from "@/components/ui";
import { api, FieldErrors } from "@/lib/api";
import { defaultsFor, ordered } from "@/lib/rhf-rules";
import type { FormTemplate } from "@/lib/types";

export default function FillFormPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [formError, setFormError] = useState<string | null>(null);

  const { data: template, isLoading, error } = useQuery<FormTemplate>({
    queryKey: ["form", id],
    queryFn: () => api.getForm(id),
  });

  // Created once the template is known, so defaults match its fields.
  const methods = useForm<Record<string, unknown>>({
    defaultValues: template ? defaultsFor(ordered(template.fields)) : {},
    values: template ? defaultsFor(ordered(template.fields)) : undefined,
    resetOptions: { keepDirtyValues: true },
  });

  async function onSubmit(data: Record<string, unknown>) {
    setFormError(null);
    try {
      // ponytail: `files` stays empty -- the blob paths live in `data`, which is
      // what the badge and detail view read. Populate it when filename/size get
      // displayed somewhere.
      const created = await api.createSubmission({ template_id: id, data, files: [] });
      router.push(`/submissions/${created.id}?created=1`);
    } catch (submitError) {
      if (submitError instanceof FieldErrors) {
        // Pin each server message to its own input, including group rows
        // ("electronic_items.0.quantity" is already a valid RHF path).
        for (const [key, message] of Object.entries(submitError.errors)) {
          methods.setError(key as never, { type: "server", message });
        }
        setFormError("Please correct the highlighted fields.");
      } else {
        setFormError(submitError instanceof Error ? submitError.message : "Submission failed");
      }
    }
  }

  if (isLoading) return <Spinner label="Loading form" />;
  if (error) return <Alert>{(error as Error).message}</Alert>;
  if (!template) return null;

  return (
    <div className="space-y-6">
      <div>
        <Link href="/forms" className="text-sm font-semibold text-brand-600 hover:underline">
          ← All forms
        </Link>
        <h1 className="mt-2 text-2xl font-bold">{template.name}</h1>
        {template.description && <p className="mt-1 text-ink-soft">{template.description}</p>}
      </div>

      <Card>
        <DynamicForm
          fields={template.fields}
          form={methods}
          onSubmit={onSubmit}
          formError={formError}
          submitLabel="Submit for approval"
        />
      </Card>
    </div>
  );
}
