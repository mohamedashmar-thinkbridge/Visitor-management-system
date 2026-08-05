"use client";

import { Plus, Trash2 } from "lucide-react";

import { Button, Card, FieldError, Input, Label, Select, Textarea } from "@/components/ui";
import type { FieldDef, FieldType } from "@/lib/types";

/** Property editor for one field. Which inputs appear depends on the type --
 * a dropdown needs options, a number needs a range, a group needs children. */
export function FieldPropertiesPanel({
  field,
  siblings = [],
  readOnly,
  onChange,
}: {
  field: FieldDef;
  /** The other top-level fields on this form, for the "only show when" picker. */
  siblings?: FieldDef[];
  readOnly?: boolean;
  onChange: (changes: Partial<FieldDef>) => void;
}) {
  const isText = ["text", "email", "phone", "textarea"].includes(field.type);
  const keyIsValid = /^[a-z][a-z0-9_]*$/.test(field.key);

  return (
    <Card className="space-y-6">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-ink-soft">
        Field properties
      </h2>

      <div className="grid gap-4 sm:grid-cols-2">
        <div>
          <Label htmlFor="f-label">Label</Label>
          <Input
            id="f-label"
            className="mt-1.5"
            value={field.label}
            disabled={readOnly}
            onChange={(event) => onChange({ label: event.target.value })}
          />
        </div>

        <div>
          <Label htmlFor="f-key">Field key</Label>
          <Input
            id="f-key"
            className="mt-1.5 font-mono text-sm"
            value={field.key}
            disabled={readOnly}
            invalid={!keyIsValid}
            onChange={(event) => onChange({ key: event.target.value })}
          />
          <FieldError>
            {keyIsValid ? null : "Lowercase letters, numbers and underscores; must start with a letter"}
          </FieldError>
          <p className="mt-1 text-xs text-ink-soft">
            Stored on every submission. Renaming it after go-live orphans past answers.
          </p>
        </div>

        <div>
          <Label htmlFor="f-placeholder">Placeholder</Label>
          <Input
            id="f-placeholder"
            className="mt-1.5"
            value={field.placeholder ?? ""}
            disabled={readOnly}
            onChange={(event) => onChange({ placeholder: event.target.value })}
          />
        </div>

        <div>
          <Label htmlFor="f-tooltip">Tooltip</Label>
          <Input
            id="f-tooltip"
            className="mt-1.5"
            value={field.tooltip ?? ""}
            disabled={readOnly}
            onChange={(event) => onChange({ tooltip: event.target.value })}
          />
        </div>
      </div>

      <div>
        <Label htmlFor="f-description">Help text</Label>
        <Textarea
          id="f-description"
          rows={2}
          className="mt-1.5"
          value={field.description ?? ""}
          disabled={readOnly}
          onChange={(event) => onChange({ description: event.target.value })}
        />
      </div>

      <div className="flex flex-wrap gap-6">
        <Toggle
          label="Required"
          checked={!!field.required}
          disabled={readOnly}
          onChange={(required) => onChange({ required })}
        />
        {field.type !== "group" && field.type !== "image" && (
          <Toggle
            label="Read only"
            checked={!!field.read_only}
            disabled={readOnly}
            onChange={(read_only) => onChange({ read_only })}
          />
        )}
      </div>

      {isText && (
        <div className="grid gap-4 sm:grid-cols-3">
          <NumberInput
            label="Min length"
            value={field.min_length}
            disabled={readOnly}
            onChange={(min_length) => onChange({ min_length })}
          />
          <NumberInput
            label="Max length"
            value={field.max_length}
            disabled={readOnly}
            onChange={(max_length) => onChange({ max_length })}
          />
          <div>
            <Label htmlFor="f-regex">Validation pattern</Label>
            <Input
              id="f-regex"
              className="mt-1.5 font-mono text-sm"
              placeholder="^[A-Z]{3}-\d+$"
              value={field.regex ?? ""}
              disabled={readOnly}
              onChange={(event) => onChange({ regex: event.target.value || null })}
            />
          </div>
        </div>
      )}

      {field.type === "number" && (
        <div className="grid gap-4 sm:grid-cols-2">
          <NumberInput
            label="Minimum value"
            value={field.min_value}
            disabled={readOnly}
            onChange={(min_value) => onChange({ min_value })}
          />
          <NumberInput
            label="Maximum value"
            value={field.max_value}
            disabled={readOnly}
            onChange={(max_value) => onChange({ max_value })}
          />
        </div>
      )}

      {field.type === "dropdown" && (
        <OptionsEditor
          options={field.options ?? []}
          readOnly={readOnly}
          onChange={(options) => onChange({ options })}
        />
      )}

      {field.type === "group" && (
        <GroupChildrenEditor
          field={field}
          readOnly={readOnly}
          onChange={onChange}
        />
      )}

      <ShowIfEditor
        field={field}
        siblings={siblings}
        readOnly={readOnly}
        onChange={onChange}
      />
    </Card>
  );
}

/** "Only show this field when <other field> is <value>."
 *
 * Gating on a Yes/No or a Dropdown only. Those are the two types with a closed set
 * of answers, so the value can be picked from a list rather than typed — and a
 * condition matching a free-text field against a string somebody typed from memory
 * is a support ticket waiting to happen. */
function ShowIfEditor({
  field,
  siblings,
  readOnly,
  onChange,
}: {
  field: FieldDef;
  siblings: FieldDef[];
  readOnly?: boolean;
  onChange: (changes: Partial<FieldDef>) => void;
}) {
  const candidates = siblings.filter(
    (candidate) =>
      candidate.key !== field.key && (candidate.type === "boolean" || candidate.type === "dropdown"),
  );
  const controller = candidates.find((candidate) => candidate.key === field.show_if?.field);

  return (
    <div className="border-t border-line pt-5">
      <Label htmlFor="f-showif">Only show this field when</Label>
      <p className="mt-0.5 text-sm text-ink-soft">
        Leave as <em>Always show</em> for a normal field. A hidden field is never required and its
        answer is discarded.
      </p>

      {candidates.length === 0 ? (
        <p className="mt-2 text-sm text-ink-soft">
          Add a <strong>Yes / no</strong> or <strong>Dropdown</strong> field first — a condition
          needs something with a fixed set of answers to depend on.
        </p>
      ) : (
        <div className="mt-2 grid gap-3 sm:grid-cols-2">
          <Select
            id="f-showif"
            value={field.show_if?.field ?? ""}
            disabled={readOnly}
            onChange={(event) => {
              const key = event.target.value;
              if (!key) return onChange({ show_if: null });
              const next = candidates.find((candidate) => candidate.key === key);
              // Seed a valid value straight away, so the condition is never saved
              // half-finished: true for a Yes/No, the first option for a dropdown.
              onChange({
                show_if: {
                  field: key,
                  equals: next?.type === "boolean" ? true : (next?.options?.[0] ?? ""),
                },
              });
            }}
          >
            <option value="">Always show</option>
            {candidates.map((candidate) => (
              <option key={candidate.key} value={candidate.key}>
                {candidate.label}
              </option>
            ))}
          </Select>

          {controller && (
            <Select
              aria-label="Condition value"
              value={String(field.show_if?.equals ?? "")}
              disabled={readOnly}
              onChange={(event) =>
                onChange({
                  show_if: {
                    field: controller.key,
                    equals:
                      controller.type === "boolean"
                        ? event.target.value === "true"
                        : event.target.value,
                  },
                })
              }
            >
              {controller.type === "boolean" ? (
                <>
                  <option value="true">is Yes</option>
                  <option value="false">is No</option>
                </>
              ) : (
                (controller.options ?? []).map((option) => (
                  <option key={option} value={option}>
                    is {option}
                  </option>
                ))
              )}
            </Select>
          )}
        </div>
      )}
    </div>
  );
}

function Toggle({
  label,
  checked,
  disabled,
  onChange,
}: {
  label: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (value: boolean) => void;
}) {
  return (
    <label className="flex items-center gap-2 text-sm font-semibold text-ink">
      <input
        type="checkbox"
        className="h-4 w-4 rounded border-line accent-brand-600"
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
      />
      {label}
    </label>
  );
}

function NumberInput({
  label,
  value,
  disabled,
  onChange,
}: {
  label: string;
  value: number | null | undefined;
  disabled?: boolean;
  onChange: (value: number | null) => void;
}) {
  const id = `f-${label.replace(/\s+/g, "-").toLowerCase()}`;
  return (
    <div>
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        type="number"
        className="mt-1.5"
        value={value ?? ""}
        disabled={disabled}
        onChange={(event) =>
          onChange(event.target.value === "" ? null : Number(event.target.value))
        }
      />
    </div>
  );
}

function OptionsEditor({
  options,
  readOnly,
  onChange,
}: {
  options: string[];
  readOnly?: boolean;
  onChange: (options: string[]) => void;
}) {
  return (
    <div>
      <Label>Options</Label>
      {options.length === 0 && (
        <FieldError>A dropdown needs at least one option before it can be published</FieldError>
      )}
      <ul className="mt-1.5 space-y-2">
        {options.map((option, index) => (
          <li key={index} className="flex gap-2">
            <Input
              value={option}
              disabled={readOnly}
              aria-label={`Option ${index + 1}`}
              onChange={(event) =>
                onChange(options.map((o, i) => (i === index ? event.target.value : o)))
              }
            />
            {!readOnly && (
              <Button
                variant="ghost"
                size="icon"
                onClick={() => onChange(options.filter((_, i) => i !== index))}
                aria-label={`Remove option ${index + 1}`}
              >
                <Trash2 className="h-4 w-4" />
              </Button>
            )}
          </li>
        ))}
      </ul>
      {!readOnly && (
        <Button
          variant="secondary"
          size="sm"
          className="mt-3"
          onClick={() => onChange([...options, `Option ${options.length + 1}`])}
        >
          <Plus className="h-4 w-4" />
          Add option
        </Button>
      )}
    </div>
  );
}

/** Children of a repeating group. Scalars only -- the API rejects nested groups. */
const CHILD_TYPES: Exclude<FieldType, "group">[] = [
  "text",
  "email",
  "phone",
  "number",
  "date",
  "time",
  "textarea",
  "dropdown",
  "image",
];

function GroupChildrenEditor({
  field,
  readOnly,
  onChange,
}: {
  field: FieldDef;
  readOnly?: boolean;
  onChange: (changes: Partial<FieldDef>) => void;
}) {
  const children = field.fields ?? [];

  function updateChild(index: number, changes: Partial<FieldDef>) {
    onChange({
      fields: children.map((child, i) => (i === index ? { ...child, ...changes } : child)),
    });
  }

  return (
    <div className="space-y-4 border-t border-line pt-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <h3 className="text-sm font-semibold uppercase tracking-wide text-ink-soft">
          Fields in each entry
        </h3>
        <NumberInput
          label="Max entries"
          value={field.max_items}
          disabled={readOnly}
          onChange={(max_items) => onChange({ max_items })}
        />
      </div>

      {children.length === 0 && (
        <FieldError>A group needs at least one field before it can be saved</FieldError>
      )}

      <ul className="space-y-3">
        {children.map((child, index) => (
          <li key={index} className="rounded-lg bg-lavender p-4">
            <div className="grid gap-3 sm:grid-cols-[1fr_10rem_auto]">
              <div>
                <Label htmlFor={`c-label-${index}`}>Label</Label>
                <Input
                  id={`c-label-${index}`}
                  className="mt-1.5"
                  value={child.label}
                  disabled={readOnly}
                  onChange={(event) => updateChild(index, { label: event.target.value })}
                />
              </div>
              <div>
                <Label htmlFor={`c-type-${index}`}>Type</Label>
                <Select
                  id={`c-type-${index}`}
                  className="mt-1.5"
                  value={child.type}
                  disabled={readOnly}
                  onChange={(event) =>
                    updateChild(index, {
                      type: event.target.value as FieldType,
                      options: event.target.value === "dropdown" ? (child.options ?? ["Option 1"]) : [],
                    })
                  }
                >
                  {CHILD_TYPES.map((type) => (
                    <option key={type} value={type}>
                      {type}
                    </option>
                  ))}
                </Select>
              </div>
              <div className="flex items-end gap-2">
                <Toggle
                  label="Required"
                  checked={!!child.required}
                  disabled={readOnly}
                  onChange={(required) => updateChild(index, { required })}
                />
                {!readOnly && (
                  <Button
                    variant="ghost"
                    size="icon"
                    onClick={() => onChange({ fields: children.filter((_, i) => i !== index) })}
                    aria-label={`Remove ${child.label}`}
                  >
                    <Trash2 className="h-4 w-4" />
                  </Button>
                )}
              </div>
            </div>

            <div className="mt-3">
              <Label htmlFor={`c-key-${index}`}>Key</Label>
              <Input
                id={`c-key-${index}`}
                className="mt-1.5 max-w-xs font-mono text-sm"
                value={child.key}
                disabled={readOnly}
                invalid={!/^[a-z][a-z0-9_]*$/.test(child.key)}
                onChange={(event) => updateChild(index, { key: event.target.value })}
              />
            </div>

            {child.type === "dropdown" && (
              <div className="mt-3">
                <OptionsEditor
                  options={child.options ?? []}
                  readOnly={readOnly}
                  onChange={(options) => updateChild(index, { options })}
                />
              </div>
            )}
          </li>
        ))}
      </ul>

      {!readOnly && (
        <Button
          variant="secondary"
          size="sm"
          onClick={() =>
            onChange({
              fields: [
                ...children,
                {
                  key: `field_${children.length + 1}`,
                  type: "text",
                  label: `Field ${children.length + 1}`,
                  required: false,
                  order: children.length + 1,
                  options: [],
                  fields: [],
                },
              ],
            })
          }
        >
          <Plus className="h-4 w-4" />
          Add field to entry
        </Button>
      )}
    </div>
  );
}
