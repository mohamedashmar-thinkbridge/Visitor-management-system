import type { RegisterOptions } from "react-hook-form";

import type { FieldDef, HostRule } from "./types";

/** The throwaway-inbox domains worth naming while the visitor is still typing.
 *
 * A deliberate short subset of backend/app/assets/disposable_domains.txt, which has ~200
 * entries and is the authority -- the server refuses the rest on submit and the 422 pins
 * its message to this same input. These are here only so the common cases are caught at
 * the field instead of after Send, which is a materially better experience for the one
 * visitor in a hundred who tries it.
 *
 * This list will drift from the server's, and that is fine: the pattern rule three lines
 * below already duplicates EMAIL_RE for the same reason. Do not grow it -- a long list in
 * the client bundle costs bytes on the portal's first paint and buys nothing the server
 * does not already do. Add new domains to the backend file, or to
 * BLOCKED_EMAIL_DOMAINS_EXTRA. */
const COMMON_DISPOSABLE_DOMAINS = [
  "10minutemail.com",
  "dropmail.me",
  "email-fake.com",
  "emailondeck.com",
  "fakeinbox.com",
  "getnada.com",
  "guerrillamail.com",
  "mail.tm",
  "maildrop.cc",
  "mailinator.com",
  "moakt.com",
  "mohmal.com",
  "sharklasers.com",
  "temp-mail.org",
  "tempmail.plus",
  "tempr.email",
  "throwawaymail.com",
  "trashmail.com",
  "yopmail.com",
];

/** Matches the subdomain walk in backend/app/services/reputation.is_disposable, so
 * ada@x.mailinator.com is caught here too rather than only on submit. */
function isCommonDisposable(value: string): boolean {
  const host = value.trim().toLowerCase().split("@").pop() ?? "";
  return COMMON_DISPOSABLE_DOMAINS.some(
    (domain) => host === domain || host.endsWith(`.${domain}`),
  );
}

/** The twin of NESTED_QUANTIFIER_RE in backend/app/validation.py -- a quantifier applied
 * to a group that already contains one, `(a+)+`, the signature of catastrophic
 * backtracking. Keep the two in step.
 *
 * The form builder already refuses these when a template is saved, so a pattern that
 * reaches here has normally been through that check. It is repeated because the two
 * blast radii are different and only one of them is covered there: on the server such a
 * pattern stalls the event loop, and `pattern_problem` is what stops it. In this file it
 * freezes the browser's main thread instead -- and that browser is a reception tablet
 * with a visitor standing at it. What still arrives over the API despite the save-time
 * check: a template stored before that guard existed, and whatever the heuristic misses,
 * which its own comment says is not nothing.
 *
 * Dropping the rule is the safe failure: validation.py re-checks every answer on submit
 * and maps its per-field errors back onto these same inputs, so the only thing lost is
 * the instant feedback this whole module exists to provide. */
const NESTED_QUANTIFIER = /\([^)]*[+*}][^)]*\)\s*[+*{]/;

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
      rules.validate = (value) =>
        typeof value !== "string" ||
        !isCommonDisposable(value) ||
        "Please use your work or personal email address — your visitor badge is emailed to you.";
      break;
    case "phone":
      rules.pattern = {
        value: /^\+91[6-9]\d{9}$/,
        message: `${label} must be a valid 10-digit mobile number`,
      };
      break;
    case "number":
      if (field.min_value != null)
        rules.min = { value: field.min_value, message: `${label} must be at least ${field.min_value}` };
      if (field.max_value != null)
        rules.max = { value: field.max_value, message: `${label} must be at most ${field.max_value}` };
      break;
    default:
      if (field.regex && !NESTED_QUANTIFIER.test(field.regex)) {
        try {
          rules.pattern = {
            // nosemgrep: javascript.lang.security.audit.detect-non-literal-regexp.detect-non-literal-regexp
            // The rule's concern is a pattern from an untrusted source reaching the
            // regex engine. This one is a field definition an authenticated admin saved
            // in the form builder, which refuses it at save time (pattern_problem in
            // backend/app/validation.py) unless it compiles and clears the same nested
            // quantifier check applied on the line above. There is no path from a form
            // *submitter* to this string.
            //
            // The residue -- a slow pattern both checks miss -- costs the visitor's own
            // tab, in their own organisation's form, and nothing else: the browser is
            // not the validation boundary. validation.py re-checks every answer on the
            // server, which is where a hot regex would actually matter and where the
            // save-time guard is enforced.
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

/** The departments the Host picker may offer for these answers, or null for all.
 *
 * The twin of `routing.allowed_department_ids` on the backend: first rule whose field
 * holds its value wins. This only filters the picker; the server is what refuses. */
export function allowedDepartmentIds(
  rules: HostRule[] | undefined,
  values: Record<string, unknown>,
): string[] | null {
  const rule = (rules ?? []).find((r) => values[r.field] === r.equals);
  return rule ? rule.department_ids : null;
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
