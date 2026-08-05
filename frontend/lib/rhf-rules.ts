import type { RegisterOptions } from "react-hook-form";

import type { FieldDef } from "./types";

/** FieldDef -> react-hook-form validation rules.
 *
 * RHF already validates required / minLength / maxLength / min / max / pattern,
 * so there is no dynamic schema to build. This is for instant feedback only --
 * backend/app/validation.py is authoritative and its per-field errors are mapped
 * back onto these same inputs after a failed submit. Keep the messages aligned. */
export function rulesFor(field: FieldDef): RegisterOptions {
  const rules: RegisterOptions = {};
  const label = field.label;

  if (field.required) rules.required = `${label} is required`;

  switch (field.type) {
    case "email":
      rules.pattern = {
        value: /^[^@\s]+@[^@\s.]+\.[^@\s]+$/,
        message: `${label} must be a valid email address`,
      };
      break;
    case "phone":
      rules.pattern = {
        value: /^\+?[\d\s\-()]{7,20}$/,
        message: `${label} must be a valid phone number`,
      };
      break;
    case "number":
      if (field.min_value != null)
        rules.min = { value: field.min_value, message: `${label} must be at least ${field.min_value}` };
      if (field.max_value != null)
        rules.max = { value: field.max_value, message: `${label} must be at most ${field.max_value}` };
      break;
    default:
      if (field.regex) {
        try {
          rules.pattern = {
            value: new RegExp(field.regex),
            message: `${label} is not in the expected format`,
          };
        } catch {
          // A malformed pattern saved by an admin must not block the form.
        }
      }
  }

  if (field.min_length != null)
    rules.minLength = {
      value: field.min_length,
      message: `${label} must be at least ${field.min_length} characters`,
    };
  if (field.max_length != null)
    rules.maxLength = {
      value: field.max_length,
      message: `${label} must be at most ${field.max_length} characters`,
    };

  return rules;
}

/** Coerce a yes/no answer, matching `as_bool` in backend/app/validation.py.
 * Returns undefined when the answer is not recognisably either, which is what makes
 * "not answered yet" distinguishable from "no". */
export function asBool(raw: unknown): boolean | undefined {
  if (typeof raw === "boolean") return raw;
  if (typeof raw === "number") return raw !== 0;
  if (typeof raw === "string") {
    const text = raw.trim().toLowerCase();
    if (["true", "yes", "on", "1"].includes(text)) return true;
    if (["false", "no", "off", "0"].includes(text)) return false;
  }
  return undefined;
}

/** Is this field shown, given the current answers?
 *
 * The twin of `validation.visible()` on the backend, and it has to agree with it:
 * the server discards hidden answers and skips their `required`, so a form that
 * shows a field the server considers hidden would collect data it then throws away.
 * Used by the form while filling in, and by the detail view when reading back. */
export function isVisible(field: FieldDef, values: Record<string, unknown>): boolean {
  if (!field.show_if) return true;
  const actual = values[field.show_if.field];
  const expected = field.show_if.equals;
  if (typeof expected === "boolean") return asBool(actual) === expected;
  return String(actual) === String(expected);
}

/** Blank values so every control starts out controlled. */
export function defaultsFor(fields: FieldDef[]): Record<string, unknown> {
  return Object.fromEntries(
    fields.map((field) => [
      field.key,
      field.type === "group"
        ? []
        : field.type === "boolean"
          // A yes/no with no default starts unanswered, not "No" -- see BooleanControl.
          ? (asBool(field.default) ?? null)
          : ((field.default as string) ?? ""),
    ]),
  );
}

export function blankRow(field: FieldDef): Record<string, unknown> {
  return defaultsFor(field.fields ?? []);
}

/** Sort by the template's own order, so the builder controls layout. */
export function ordered(fields: FieldDef[]): FieldDef[] {
  return [...fields].sort((a, b) => (a.order ?? 0) - (b.order ?? 0));
}
