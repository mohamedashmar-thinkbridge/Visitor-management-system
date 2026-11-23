"use client";

import { forwardRef, useEffect, type ReactNode } from "react";

import { FieldError, Input, Label, Select } from "@/components/ui";
import type { Department } from "@/lib/types";

/** Department + host picker, shared by the public request form and the reception
 * walk-in form -- both need the same "pick a listed person, or name someone not
 * on the list by email" choice, and the rule for when the email fallback is even
 * offered lives in one place: `unlistedHostEnabled`.
 *
 * "other" is a sentinel the real ids can never collide with: department/approver
 * ids are Mongo ObjectId strings, and "other" is not hex.
 *
 * Controlled, not self-contained: the two callers differ on whether a host is
 * required at all (a visitor must name one, a receptionist may leave a walk-in
 * unrouted), and that check stays with the caller's own submit handler. */
export const HostField = forwardRef<
  HTMLSelectElement,
  {
    departments: Department[] | undefined;
    unlistedHostEnabled: boolean | undefined;
    host: string;
    onHostChange: (value: string) => void;
    hostError?: string | null;
    hostEmail: string;
    onHostEmailChange: (value: string) => void;
    hostEmailError?: string | null;
    label: string;
    emptyOptionLabel: string;
    required?: boolean;
    /** Shown in place of the email fallback, when a listed host is picked (or
     * none yet) instead of "someone else". Each caller's wording differs enough
     * (a visitor's request vs. a receptionist's walk-in) that it isn't baked in. */
    hint?: ReactNode;
    /** Limit the list to these departments (ids) and drop "someone else", which
     * would sidestep the limit. From the form's host rules -- see
     * `allowedDepartmentIds`. The server enforces the same rule; this only keeps
     * the picker honest. null/undefined = no limit. */
    allowedDepartmentIds?: string[] | null;
  }
>(function HostField(
  {
    departments: allDepartments,
    allowedDepartmentIds,
    unlistedHostEnabled,
    host,
    onHostChange,
    hostError,
    hostEmail,
    onHostEmailChange,
    hostEmailError,
    label,
    emptyOptionLabel,
    required,
    hint,
  },
  ref,
) {
  const departments = allowedDepartmentIds
    ? allDepartments?.filter((d) => allowedDepartmentIds.includes(d.id))
    : allDepartments;
  unlistedHostEnabled = unlistedHostEnabled && !allowedDepartmentIds;

  // A host picked before the filter applied (or "other") is no longer on offer: clear it.
  const stale =
    !!allowedDepartmentIds &&
    !!host &&
    !departments?.some((d) => d.approvers.some((a) => `${d.id}:${a.id}` === host));
  useEffect(() => {
    if (stale) onHostChange("");
  }, [stale, onHostChange]);

  return (
    <fieldset className="rounded-xl border border-line bg-lavender/40 p-6">
      <Label htmlFor="host">
        {label}
        {required && <span className="ml-1 text-rose-600">*</span>}
      </Label>
      <Select
        id="host"
        ref={ref}
        className="mt-1.5"
        invalid={!!hostError}
        value={host}
        onChange={(event) => onHostChange(event.target.value)}
      >
        <option value="">{emptyOptionLabel}</option>
        {(departments ?? []).flatMap((department) =>
          department.approvers.map((approver) => (
            <option key={approver.id} value={`${department.id}:${approver.id}`}>
              {department.name} — {approver.full_name}
            </option>
          )),
        )}
        {unlistedHostEnabled && <option value="other">Someone else — not listed</option>}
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
            onChange={(event) => onHostEmailChange(event.target.value)}
          />
          <FieldError>{hostEmailError}</FieldError>
          <p className="mt-1.5 text-sm text-ink-soft">
            We&apos;ll email them directly, with a copy to the office admin, to get your
            visit approved. Use their thinkbridge.in or thinkbridge.com address.
          </p>
        </div>
      ) : (
        hint && <p className="mt-1.5 text-sm text-ink-soft">{hint}</p>
      )}
    </fieldset>
  );
});
