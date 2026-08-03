"use client";

import { Plus, Trash2 } from "lucide-react";
import { FormProvider, useFieldArray, useForm, type UseFormReturn } from "react-hook-form";

import { CONTROLS, FieldShell } from "@/components/field-registry";
import { Alert, Button } from "@/components/ui";
import { blankRow, defaultsFor, ordered } from "@/lib/rhf-rules";
import type { FieldDef } from "@/lib/types";

/** Renders any template. Reused verbatim by the builder's live preview. */
export function DynamicForm({
  fields,
  onSubmit,
  submitLabel = "Submit",
  formError,
  disabled,
  form,
}: {
  fields: FieldDef[];
  onSubmit: (data: Record<string, unknown>) => void | Promise<void>;
  submitLabel?: string;
  formError?: string | null;
  disabled?: boolean;
  /** Pass an existing form instance to map server errors back onto these inputs. */
  form?: UseFormReturn<Record<string, unknown>>;
}) {
  const sorted = ordered(fields);
  const own = useForm<Record<string, unknown>>({ defaultValues: defaultsFor(sorted) });
  const methods = form ?? own;
  const {
    handleSubmit,
    formState: { isSubmitting },
  } = methods;

  return (
    <FormProvider {...methods}>
      <form onSubmit={handleSubmit(onSubmit)} className="space-y-6" noValidate>
        {formError && <Alert>{formError}</Alert>}

        {sorted.map((field) =>
          field.type === "group" ? (
            <GroupField key={field.key} field={field} />
          ) : (
            <FieldShell key={field.key} field={field} name={field.key}>
              {CONTROLS[field.type]({ field, name: field.key })}
            </FieldShell>
          ),
        )}

        <div className="flex justify-end border-t border-line pt-6">
          <Button type="submit" disabled={isSubmitting || disabled}>
            {isSubmitting ? "Submitting..." : submitLabel}
          </Button>
        </div>
      </form>
    </FormProvider>
  );
}

/** A repeating group: rows of scalar fields, one level deep. */
function GroupField({ field }: { field: FieldDef }) {
  const { fields: rows, append, remove } = useFieldArray({ name: field.key });
  const children = ordered(field.fields ?? []);
  const atLimit = field.max_items != null && rows.length >= field.max_items;

  return (
    <fieldset className="rounded-xl bg-lavender p-5">
      <legend className="px-1 text-sm font-semibold text-ink">
        {field.label}
        {field.required && (
          <span className="ml-1 text-rose-600" aria-hidden>
            *
          </span>
        )}
      </legend>
      {field.description && <p className="mb-4 text-sm text-ink-soft">{field.description}</p>}

      <div className="space-y-4">
        {rows.length === 0 && (
          <p className="text-sm text-ink-soft">No entries yet.</p>
        )}

        {rows.map((row, index) => (
          <div key={row.id} className="rounded-lg bg-white p-4">
            <div className="mb-3 flex items-center justify-between">
              <span className="text-xs font-semibold uppercase tracking-wide text-ink-soft">
                {field.label} {index + 1}
              </span>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => remove(index)}
                aria-label={`Remove ${field.label} ${index + 1}`}
              >
                <Trash2 className="h-4 w-4" />
              </Button>
            </div>

            <div className="grid gap-4 sm:grid-cols-2">
              {children.map((child) => {
                const name = `${field.key}.${index}.${child.key}`;
                if (child.type === "group") return null; // guarded server-side too
                return (
                  <FieldShell key={child.key} field={child} name={name}>
                    {CONTROLS[child.type]({ field: child, name })}
                  </FieldShell>
                );
              })}
            </div>
          </div>
        ))}
      </div>

      <Button
        type="button"
        variant="secondary"
        size="sm"
        className="mt-4"
        disabled={atLimit}
        onClick={() => append(blankRow(field))}
      >
        <Plus className="h-4 w-4" />
        Add {field.label.replace(/s$/, "").toLowerCase()}
      </Button>
      {atLimit && (
        <p className="mt-2 text-xs text-ink-soft">Maximum of {field.max_items} entries reached.</p>
      )}
    </fieldset>
  );
}
