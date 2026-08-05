"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { useForm } from "react-hook-form";

import { DynamicForm } from "@/components/dynamic-form";
import { Alert, Card, Label, Select, Spinner } from "@/components/ui";
import { api, FieldErrors, publicApi } from "@/lib/api";
import { defaultsFor, ordered } from "@/lib/rhf-rules";
import type { Department, FormTemplate } from "@/lib/types";

export default function FillFormPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [formError, setFormError] = useState<string | null>(null);
  const [departmentId, setDepartmentId] = useState("");
  const [approverId, setApproverId] = useState("");

  const { data: template, isLoading, error } = useQuery<FormTemplate>({
    queryKey: ["form", id],
    queryFn: () => api.getForm(id),
  });

  // The public endpoints, used from a signed-in screen on purpose: reception needs
  // exactly what the visitor sees -- the departments that can actually approve, and
  // their approvers by name. No staff emails, nothing extra.
  const { data: departments } = useQuery<Department[]>({
    queryKey: ["public-departments"],
    queryFn: publicApi.departments,
  });
  const chosen = departments?.find((d) => d.id === departmentId);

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
      const created = await api.createSubmission({
        template_id: id,
        // Optional here, unlike the portal: a walk-in nobody has named yet still
        // needs to be recorded, and an unrouted request is the honest version of
        // "we do not know whose visitor this is".
        department_id: departmentId || null,
        requested_approver_id: approverId || null,
        data,
        files: [],
      });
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
          // Same placement as the visitor portal: routing sits mid-form, after the
          // visitor's own details, so the two ways of registering a visit read alike.
          midSection={
            <fieldset className="grid gap-4 rounded-xl border border-line bg-lavender/40 p-5 sm:grid-cols-2">
              <legend className="px-2 text-sm font-bold uppercase tracking-wider text-ink-soft">
                Who is expecting them
              </legend>
              <div>
                <Label htmlFor="department">Department approving this</Label>
                <Select
                  id="department"
                  className="mt-1.5"
                  value={departmentId}
                  onChange={(event) => {
                    setDepartmentId(event.target.value);
                    setApproverId(""); // an approver from the old department is not valid here
                  }}
                >
                  <option value="">Not routed yet</option>
                  {(departments ?? []).map((department) => (
                    <option key={department.id} value={department.id}>
                      {department.name}
                    </option>
                  ))}
                </Select>
              </div>
              <div>
                <Label htmlFor="approver">Person they are visiting</Label>
                <Select
                  id="approver"
                  className="mt-1.5"
                  value={approverId}
                  disabled={!chosen}
                  onChange={(event) => setApproverId(event.target.value)}
                >
                  <option value="">
                    {chosen ? "Anyone in the department" : "Pick a department"}
                  </option>
                  {(chosen?.approvers ?? []).map((approver) => (
                    <option key={approver.id} value={approver.id}>
                      {approver.full_name}
                    </option>
                  ))}
                </Select>
              </div>
            </fieldset>
          }
        />
      </Card>
    </div>
  );
}
