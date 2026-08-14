"use client";

import { Plus, Trash2 } from "lucide-react";
import { useEffect, useLayoutEffect, useRef } from "react";
import {
  FormProvider,
  useFieldArray,
  useForm,
  useWatch,
  type UseFormReturn,
} from "react-hook-form";

import { CONTROLS, FieldShell } from "@/components/field-registry";
import { Alert, Button } from "@/components/ui";
import { WhenField } from "@/components/when-field";
import { blankRow, defaultsFor, isVisible, ordered } from "@/lib/rhf-rules";
import type { FieldDef } from "@/lib/types";

/** Renders any template. Reused verbatim by the builder's live preview. */
export function DynamicForm({
  fields,
  onSubmit,
  submitLabel = "Submit",
  formError,
  disabled,
  form,
  midSection,
}: {
  fields: FieldDef[];
  onSubmit: (data: Record<string, unknown>) => void | Promise<void>;
  submitLabel?: string;
  formError?: string | null;
  disabled?: boolean;
  /** Pass an existing form instance to map server errors back onto these inputs. */
  form?: UseFormReturn<Record<string, unknown>>;
  /** Caller-owned block dropped into the middle of the template's own fields -- the
   * Host picker on the visitor portal. Not a template field, because its options are
   * live people rather than a fixed list; not at the top either, because the first
   * thing a visitor should be asked is who *they* are. */
  midSection?: React.ReactNode;
}) {
  const sorted = ordered(fields);
  const own = useForm<Record<string, unknown>>({ defaultValues: defaultsFor(sorted) });
  const methods = form ?? own;
  const {
    control,
    handleSubmit,
    formState: { isSubmitting },
  } = methods;

  // Live values, so a conditional field appears the moment its gate is answered.
  // Watching the whole form rather than the specific keys: the set of controlling
  // fields is template data, and a hook cannot be called conditionally per field.
  const values = (useWatch({ control }) ?? {}) as Record<string, unknown>;
  const visible = sorted.filter((field) => isVisible(field, values));
  const hidden = sorted.filter((field) => !isVisible(field, values)).map((field) => field.key);

  // Split on the *full* field list, not the visible one: measuring the halfway point
  // against fields that appear and disappear would make the block jump up the page
  // when a visitor answers a yes/no.
  const midPoint = midSection ? Math.ceil(sorted.length / 2) : -1;
  const fieldsBeforeMid = new Set(sorted.slice(0, midPoint).map((field) => field.key));

  // Unmounting an input does not retire its validation rules -- react-hook-form
  // keeps them, so a hidden required field would fail the submit with an error
  // message attached to a control nobody can see. Unregister instead, which drops
  // both the rule and the stale answer. Joined into a string so the effect depends
  // on the *contents* of the list, not on a new array identity every render.
  const hiddenKeys = hidden.join(",");
  useEffect(() => {
    if (hiddenKeys) methods.unregister(hiddenKeys.split(",") as never);
  }, [hiddenKeys, methods]);

  const renderField = (field: FieldDef) =>
    field.type === "group" ? (
      <GroupField key={field.key} field={field} />
    ) : (
      <FieldShell key={field.key} field={field} name={field.key}>
        {CONTROLS[field.type]({ field, name: field.key })}
      </FieldShell>
    );

  // A date immediately followed by a time is one question -- "when are you visiting?"
  // -- and is rendered as one control. Still two template fields and two stored
  // answers; only the asking is merged. Paired here rather than in the registry
  // because a control only ever sees its own field, and this needs to see the next one.
  const blocks: Array<{ key: string; node: React.ReactNode }> = [];
  for (let index = 0; index < visible.length; index += 1) {
    const field = visible[index];
    const next = visible[index + 1];
    if (field.type === "date" && next?.type === "time") {
      blocks.push({
        key: field.key,
        node: <WhenField key={field.key} dateField={field} timeField={next} />,
      });
      index += 1; // the time field is consumed by the pair
      continue;
    }
    // Name and email are the two halves of "who is this" -- one row, not two,
    // for the same reason date+time above is one question rather than two.
    //
    // Only email carries a description ("The badge is sent here"). Rendered inline,
    // that line pushes email's input down a row height further than name's, so the
    // two boxes no longer line up -- moved below the pair instead, where it applies
    // to both without breaking the grid.
    if (field.key === "visitor_name" && next?.key === "email") {
      blocks.push({
        key: field.key,
        node: (
          <div key={field.key}>
            <div className="grid gap-4 sm:grid-cols-2">
              {renderField({ ...field, description: undefined })}
              {renderField({ ...next, description: undefined })}
            </div>
            {next.description && (
              <p className="mt-1.5 text-sm text-ink-soft">{next.description}</p>
            )}
          </div>
        ),
      });
      index += 1;
      continue;
    }
    // Phone and Company, same reason: two short answers that each leave half a row
    // empty on their own.
    if (field.key === "phone" && next?.key === "company") {
      blocks.push({
        key: field.key,
        node: (
          <div key={field.key} className="grid gap-4 sm:grid-cols-2">
            {renderField(field)}
            {renderField(next)}
          </div>
        ),
      });
      index += 1;
      continue;
    }
    blocks.push({ key: field.key, node: renderField(field) });
  }

  return (
    <FormProvider {...methods}>
      <form onSubmit={handleSubmit(onSubmit)} className="space-y-6" noValidate>
        {formError && <Alert>{formError}</Alert>}

        {blocks.filter((block) => fieldsBeforeMid.has(block.key)).map((block) => block.node)}

        {midSection}

        {blocks.filter((block) => !fieldsBeforeMid.has(block.key)).map((block) => block.node)}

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

  // A gated group is absent from the tree entirely while its show_if is unmet --
  // DynamicForm filters it out of `visible` -- so it mounts fresh at the instant the
  // gate turns true. "Just mounted, no rows yet" is therefore exactly "the visitor
  // just answered Yes", and asking them to also tap Add for the very first row is a
  // second step nobody needs. The ref guards React's dev-mode double-invoke of mount
  // effects from appending two rows instead of one; useLayoutEffect so the row is
  // there before the first paint, not flashed in a frame late.
  const seeded = useRef(false);
  useLayoutEffect(() => {
    if (field.show_if && rows.length === 0 && !seeded.current) {
      seeded.current = true;
      append(blankRow(field));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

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
