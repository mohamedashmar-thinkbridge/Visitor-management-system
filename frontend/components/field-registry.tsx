"use client";

/* One renderer per field type. This map is the frontend twin of the FieldType
 * Literal in backend/app/models.py -- adding a type means adding an entry here
 * and there, and nothing else changes. */

import { useController, useFormContext } from "react-hook-form";

import { DateTimeField } from "@/components/date-time-field";
import { PhotoField } from "@/components/photo-field";
import { FieldError, Input, Label, Select, Textarea } from "@/components/ui";
import { rulesFor } from "@/lib/rhf-rules";
import type { FieldDef, FieldType } from "@/lib/types";
import { cn } from "@/lib/utils";

export type ControlProps = {
  field: FieldDef;
  /** Full RHF path: "email" at the top level, "electronic_items.0.brand" in a group. */
  name: string;
};

function useFieldState(name: string) {
  const {
    formState: { errors },
  } = useFormContext();
  // Walk the dotted path -- RHF nests errors the same way it nests values.
  const error = name
    .split(".")
    .reduce<unknown>((node, key) => (node as Record<string, unknown>)?.[key], errors);
  return { message: (error as { message?: string })?.message };
}

function TextControl({ field, name, type = "text" }: ControlProps & { type?: string }) {
  const { register } = useFormContext();
  const { message } = useFieldState(name);

  // RHF's RegisterOptions is a union that forbids `pattern` next to
  // `valueAsNumber`. rulesFor() never sets a pattern on a number field, so the
  // combination is safe -- the union just cannot express that.
  const rules = rulesFor(field);
  const options =
    field.type === "number" ? ({ ...rules, valueAsNumber: true } as typeof rules) : rules;

  return (
    <>
      <Input
        id={name}
        type={type}
        step={field.type === "number" ? "any" : undefined}
        placeholder={field.placeholder ?? undefined}
        readOnly={field.read_only}
        invalid={!!message}
        {...register(name, options)}
      />
      <FieldError>{message}</FieldError>
    </>
  );
}

/** An Indian mobile number: a fixed, non-editable "+91" beside a box that only takes
 * digits, capped at 10. The field's own value -- what RHF holds and what gets
 * submitted -- is always the full "+91XXXXXXXXXX" string, matching PHONE_RE in
 * backend/app/validation.py and what the badge/emails/submissions list show as the
 * contact. The box itself only ever displays the digits after +91. */
function PhoneControl({ field, name }: ControlProps) {
  const { control } = useFormContext();
  const { message } = useFieldState(name);
  const {
    field: { value, onChange, onBlur, ref },
  } = useController({ name, control, rules: rulesFor(field) });

  const digits = typeof value === "string" ? value.slice(3) : "";

  return (
    <>
      <div className="flex">
        <span
          className={cn(
            "flex items-center rounded-l-lg border border-r-0 bg-lavender px-3 font-semibold text-ink-soft",
            message ? "border-rose-400" : "border-line",
          )}
        >
          +91
        </span>
        <Input
          id={name}
          type="tel"
          inputMode="numeric"
          autoComplete="tel-national"
          className="rounded-l-none"
          placeholder={field.placeholder ?? undefined}
          readOnly={field.read_only}
          invalid={!!message}
          value={digits}
          onChange={(event) => {
            const next = event.target.value.replace(/\D/g, "").slice(0, 10);
            onChange(next ? `+91${next}` : "");
          }}
          onBlur={onBlur}
          ref={ref}
        />
      </div>
      <FieldError>{message}</FieldError>
    </>
  );
}

function TextareaControl({ field, name }: ControlProps) {
  const { register } = useFormContext();
  const { message } = useFieldState(name);
  return (
    <>
      <Textarea
        id={name}
        placeholder={field.placeholder ?? undefined}
        readOnly={field.read_only}
        invalid={!!message}
        {...register(name, rulesFor(field))}
      />
      <FieldError>{message}</FieldError>
    </>
  );
}

function DropdownControl({ field, name }: ControlProps) {
  const { register } = useFormContext();
  const { message } = useFieldState(name);
  return (
    <>
      <Select id={name} invalid={!!message} disabled={field.read_only} {...register(name, rulesFor(field))}>
        <option value="">{field.placeholder ?? "Select..."}</option>
        {(field.options ?? []).map((option) => (
          <option key={option} value={option}>
            {option}
          </option>
        ))}
      </Select>
      <FieldError>{message}</FieldError>
    </>
  );
}

/** Yes / no, as two real radios in a segmented control.
 *
 * Not a checkbox: a checkbox cannot express "not answered yet", so a required
 * yes/no built on one is either pre-answered "no" or impossible to validate. Two
 * radios keep the third state, which is what makes `required` mean something. */
function BooleanControl({ field, name }: ControlProps) {
  const { control } = useFormContext();
  const {
    field: { value, onChange, onBlur },
    fieldState: { error },
  } = useController({
    name,
    control,
    rules: field.required ? { validate: (v) => v === true || v === false || `${field.label} is required` } : undefined,
  });

  const CHOICES: Array<{ label: string; value: boolean }> = [
    { label: "Yes", value: true },
    { label: "No", value: false },
  ];

  return (
    <>
      <div role="radiogroup" aria-label={field.label} className="flex gap-2">
        {CHOICES.map((choice) => {
          const selected = value === choice.value;
          return (
            <label
              key={choice.label}
              className={cn(
                "flex h-11 min-w-[5.5rem] cursor-pointer items-center justify-center gap-2 rounded-lg border px-5 font-semibold transition-colors",
                selected
                  ? "border-brand-600 bg-brand-50 text-brand-700"
                  : "border-line text-ink-soft hover:bg-lavender",
                field.read_only && "pointer-events-none opacity-60",
              )}
            >
              <input
                type="radio"
                className="sr-only"
                name={name}
                checked={selected}
                disabled={field.read_only}
                onBlur={onBlur}
                onChange={() => onChange(choice.value)}
              />
              {choice.label}
            </label>
          );
        })}
      </div>
      <FieldError>{error?.message}</FieldError>
    </>
  );
}

/** type -> control. `group` is handled by DynamicForm itself, since it renders
 * rows of other fields rather than a single input. */
export const CONTROLS: Record<
  Exclude<FieldType, "group">,
  (props: ControlProps) => React.ReactNode
> = {
  text: (props) => <TextControl {...props} />,
  email: (props) => <TextControl {...props} type="email" />,
  phone: (props) => <PhoneControl {...props} />,
  number: (props) => <TextControl {...props} type="number" />,
  date: (props) => <DateTimeField {...props} />,
  time: (props) => <DateTimeField {...props} />,
  textarea: (props) => <TextareaControl {...props} />,
  dropdown: (props) => <DropdownControl {...props} />,
  boolean: (props) => <BooleanControl {...props} />,
  image: (props) => <PhotoField {...props} />,
};

export function FieldShell({
  field,
  name,
  children,
}: ControlProps & { children: React.ReactNode }) {
  return (
    <div>
      <Label htmlFor={name} title={field.tooltip ?? undefined}>
        {field.label}
        {field.required && (
          <span className="ml-1 text-rose-600" aria-hidden>
            *
          </span>
        )}
      </Label>
      {field.description && <p className="mt-0.5 text-sm text-ink-soft">{field.description}</p>}
      <div className="mt-1.5">{children}</div>
    </div>
  );
}
