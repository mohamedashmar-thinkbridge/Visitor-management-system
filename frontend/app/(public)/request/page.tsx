"use client";

import { useQuery } from "@tanstack/react-query";
import { Check } from "lucide-react";
import Link from "next/link";
import { useRef, useState } from "react";
import { useForm } from "react-hook-form";

import { DynamicForm } from "@/components/dynamic-form";
import { UploaderContext } from "@/components/photo-field";
import { Alert, FieldError, Input, Label, Select, Spinner } from "@/components/ui";
import { FieldErrors, publicApi } from "@/lib/api";
import { defaultsFor, ordered } from "@/lib/rhf-rules";
import type { Department, FormTemplate, PortalOptions } from "@/lib/types";

/** The visitor's request: who they are, who they are here to see, and the form.
 *
 * One page rather than a wizard. A visitor fills this in once and never comes back,
 * so hiding two thirds of it behind Next buttons costs them clicks and buys nothing. */
export default function RequestVisitPage() {
  // One answer, two ids. The Host dropdown carries "<departmentId>:<approverId>",
  // because picking a person is also picking the queue their request lands in --
  // asking the visitor to choose a department first was the same decision twice.
  const [host, setHost] = useState("");
  const [departmentId, approverId] = host.split(":");
  const [hostError, setHostError] = useState<string | null>(null);
  const hostSelect = useRef<HTMLSelectElement>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [done, setDone] = useState<{ reference: string; message: string } | null>(null);

  const { data: template, isLoading, error } = useQuery<FormTemplate>({
    queryKey: ["public-form"],
    queryFn: publicApi.form,
  });

  const { data: departments } = useQuery<Department[]>({
    queryKey: ["public-departments"],
    queryFn: publicApi.departments,
  });

  const { data: portalOptions } = useQuery<PortalOptions>({
    queryKey: ["public-portal-options"],
    queryFn: publicApi.portalOptions,
  });

  // "other" is a sentinel the real ids can never collide with: department/approver
  // ids are Mongo ObjectId strings, and "other" is not hex.
  const [hostEmail, setHostEmail] = useState("");
  const [hostEmailError, setHostEmailError] = useState<string | null>(null);

  const methods = useForm<Record<string, unknown>>({
    defaultValues: template ? defaultsFor(ordered(template.fields)) : {},
    values: template ? defaultsFor(ordered(template.fields)) : undefined,
    resetOptions: { keepDirtyValues: true },
  });

  async function onSubmit(data: Record<string, unknown>) {
    setFormError(null);
    setHostError(null);
    setHostEmailError(null);
    if (!template) return;
    const isOther = host === "other";
    if (!isOther && (!departmentId || !approverId)) {
      // Both places, deliberately. The form is long enough that an alert at the top
      // is off-screen when the Host select is the thing that failed -- which reads as
      // the Send button doing nothing at all.
      setHostError("Choose your host.");
      setFormError("Choose your host first.");
      hostSelect.current?.focus();
      hostSelect.current?.scrollIntoView({ block: "center", behavior: "smooth" });
      return;
    }
    if (isOther && !hostEmail.trim()) {
      setHostEmailError("Enter their email address.");
      setFormError("Enter their email address.");
      return;
    }
    try {
      const created = await publicApi.submit(
        isOther
          ? { template_id: template.id, requested_host_email: hostEmail.trim(), data, files: [] }
          : {
              template_id: template.id,
              department_id: departmentId,
              requested_approver_id: approverId,
              data,
              files: [],
            },
      );
      setDone(created);
    } catch (submitError) {
      if (submitError instanceof FieldErrors) {
        for (const [key, message] of Object.entries(submitError.errors)) {
          if (key === "requested_host_email") {
            setHostEmailError(message);
          } else {
            methods.setError(key as never, { type: "server", message });
          }
        }
        setFormError("Please correct the highlighted fields.");
      } else {
        setFormError(
          submitError instanceof Error ? submitError.message : "We could not send your request",
        );
      }
    }
  }

  if (done) {
    return (
      <div className="mx-auto max-w-2xl px-5 py-16 sm:px-8">
        <span className="flex h-14 w-14 items-center justify-center rounded-full bg-accent-soft text-accent">
          <Check className="h-7 w-7" />
        </span>
        <h1 className="mt-6 text-3xl font-bold">Request sent</h1>
        <p className="mt-4 text-lg text-ink-soft">{done.message}</p>
        <dl className="mt-8 rounded-xl border border-line p-6">
          <dt className="text-xs font-bold uppercase tracking-wider text-ink-soft">
            Your reference
          </dt>
          <dd className="mt-1 font-mono text-2xl font-bold text-purple">{done.reference}</dd>
          <dd className="mt-3 text-sm text-ink-soft">
            Keep it. On the day you can check yourself in with it from the visitor page, and
            quote it at reception if you arrive before the badge email does.
          </dd>
        </dl>
        <Link
          href="/"
          className="mt-8 inline-flex text-sm font-semibold text-accent hover:underline"
        >
          ← Back to the visitor page
        </Link>
      </div>
    );
  }

  /* Host sits in the middle of the form, not above it. A visitor can answer "who am
     I" straight away; "who exactly am I here to see" is the question they are least
     sure of, and leading with it stalls them on the first field.

     Not a template field, because the options are live people -- a template can only
     carry a fixed list of strings, and a Host dropdown that goes stale the moment
     somebody joins or leaves is worse than free text. */
  const hostSection = (
    <fieldset className="rounded-xl border border-line bg-lavender/40 p-6">
      <Label htmlFor="host">
        Host<span className="ml-1 text-rose-600">*</span>
      </Label>
      <Select
        id="host"
        ref={hostSelect}
        className="mt-1.5"
        invalid={!!hostError}
        value={host}
        onChange={(event) => {
          setHost(event.target.value);
          setHostError(null);
          setHostEmailError(null);
        }}
      >
        <option value="">Select the person you are visiting</option>
        {(departments ?? []).flatMap((department) =>
          department.approvers.map((approver) => (
            <option key={approver.id} value={`${department.id}:${approver.id}`}>
              {department.name} — {approver.full_name}
            </option>
          )),
        )}
        {portalOptions?.unlisted_host_enabled && (
          <option value="other">Someone else — not listed</option>
        )}
      </Select>
      <FieldError>{hostError}</FieldError>

      {host === "other" ? (
        <div className="mt-3">
          <Label htmlFor="host-email">Their work email</Label>
          <Input
            id="host-email"
            type="email"
            className="mt-1.5"
            placeholder="name@thinkbridge.in"
            invalid={!!hostEmailError}
            value={hostEmail}
            onChange={(event) => {
              setHostEmail(event.target.value);
              setHostEmailError(null);
            }}
          />
          <FieldError>{hostEmailError}</FieldError>
          <p className="mt-1.5 text-sm text-ink-soft">
            We&apos;ll email them directly, with a copy to the office admin, to get your
            visit approved. Use their thinkbridge.in or thinkbridge.com address.
          </p>
        </div>
      ) : (
        <p className="mt-1.5 text-sm text-ink-soft">
          {departments?.length === 0
            ? "Nobody is accepting requests online right now. Please call reception."
            : "Your request goes to their department. Anyone there can approve it, so your visit is not held up if your host is away."}
        </p>
      )}
    </fieldset>
  );

  return (
    <div className="mx-auto max-w-2xl px-5 py-12 sm:px-8 sm:py-16">
      <Link href="/" className="text-sm font-semibold text-accent hover:underline">
        ← Back
      </Link>
      <h1 className="mt-3 text-3xl font-bold">Request a visit</h1>
      <p className="mt-3 text-ink-soft">
        {template?.description ??
          "Your request goes to the department you choose. They approve it and email your badge."}
      </p>

      {isLoading && <Spinner label="Loading the request form" />}
      {error && (
        <div className="mt-8">
          <Alert>{(error as Error).message}</Alert>
        </div>
      )}

      {template && (
        <div className="mt-10">
          {/* The photo field posts to the public upload route, not the staff one. */}
          <UploaderContext.Provider value={publicApi.upload}>
            <DynamicForm
              fields={template.fields}
              form={methods}
              onSubmit={onSubmit}
              formError={formError}
              submitLabel="Send my request"
              midSection={hostSection}
            />
          </UploaderContext.Provider>
        </div>
      )}
    </div>
  );
}

