"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { useForm } from "react-hook-form";

import { DynamicForm } from "@/components/dynamic-form";
import { HostField } from "@/components/host-field";
import { Alert, Card, Spinner } from "@/components/ui";
import { api, FieldErrors, publicApi } from "@/lib/api";
import { defaultsFor, ordered } from "@/lib/rhf-rules";
import type { Department, FormTemplate, PortalOptions } from "@/lib/types";

export default function FillFormPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [formError, setFormError] = useState<string | null>(null);
  // Same shape as the visitor portal's Host field: "" (not routed yet), "other"
  // (unlisted, named by email) or "<departmentId>:<approverId>".
  const [host, setHost] = useState("");
  const [hostEmail, setHostEmail] = useState("");
  const [hostEmailError, setHostEmailError] = useState<string | null>(null);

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
  const { data: portalOptions } = useQuery<PortalOptions>({
    queryKey: ["public-portal-options"],
    queryFn: publicApi.portalOptions,
  });

  // Created once the template is known, so defaults match its fields.
  const methods = useForm<Record<string, unknown>>({
    defaultValues: template ? defaultsFor(ordered(template.fields)) : {},
    values: template ? defaultsFor(ordered(template.fields)) : undefined,
    resetOptions: { keepDirtyValues: true },
  });

  async function onSubmit(data: Record<string, unknown>) {
    setFormError(null);
    setHostEmailError(null);
    const isOther = host === "other";
    if (isOther && !hostEmail.trim()) {
      setHostEmailError("Enter their email address.");
      setFormError("Enter their email address.");
      return;
    }
    const [departmentId, approverId] = isOther ? [null, null] : host.split(":");
    try {
      // ponytail: `files` stays empty -- the blob paths live in `data`, which is
      // what the badge and detail view read. Populate it when filename/size get
      // displayed somewhere.
      const created = await api.createSubmission({
        template_id: id,
        // All three stay optional, unlike the portal: a walk-in nobody has named
        // yet still needs to be recorded, and an unrouted request is the honest
        // version of "we do not know whose visitor this is".
        department_id: departmentId || null,
        requested_approver_id: approverId || null,
        requested_host_email: isOther ? hostEmail.trim() || null : null,
        data,
        files: [],
      });
      router.push(`/submissions/${created.id}?created=1`);
    } catch (submitError) {
      if (submitError instanceof FieldErrors) {
        // Pin each server message to its own input, including group rows
        // ("electronic_items.0.quantity" is already a valid RHF path).
        for (const [key, message] of Object.entries(submitError.errors)) {
          if (key === "requested_host_email") {
            setHostEmailError(message);
          } else {
            methods.setError(key as never, { type: "server", message });
          }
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
            <HostField
              departments={departments}
              onlyDepartmentSlug={methods.watch("purpose") === "Interview" ? portalOptions?.interview_department_slug : undefined}
              unlistedHostEnabled={portalOptions?.unlisted_host_enabled}
              host={host}
              onHostChange={(value) => {
                setHost(value);
                setHostEmailError(null);
              }}
              hostEmail={hostEmail}
              onHostEmailChange={(value) => {
                setHostEmail(value);
                setHostEmailError(null);
              }}
              hostEmailError={hostEmailError}
              label="Who is expecting them"
              emptyOptionLabel="Not routed yet"
              hint="Anyone in the department can approve it. Leave it unrouted for a walk-in nobody has named yet."
            />
          }
        />
      </Card>
    </div>
  );
}
