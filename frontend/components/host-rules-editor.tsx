"use client";

import { Plus, Trash2 } from "lucide-react";

import { Button, Card, Label, Select } from "@/components/ui";
import type { Department, FieldDef, HostRule } from "@/lib/types";

/** Form builder section: "when <dropdown> is <answer>, the Host picker offers only
 * these departments". One row per rule; the first matching rule wins, and an answer
 * with no rule is unrestricted. Rules are saved with the form and enforced by the
 * server (routing.enforce_host_rules) -- this only edits them. */
export function HostRulesEditor({
  fields,
  rules,
  departments,
  disabled,
  onChange,
}: {
  fields: FieldDef[];
  rules: HostRule[];
  departments: Department[] | undefined;
  disabled?: boolean;
  onChange: (next: HostRule[]) => void;
}) {
  const dropdowns = fields
    .map((f) => ({ key: f.key, label: f.label, type: f.type, options: f.options ?? [] }))
    .filter((f) => f.type === "dropdown" && f.options.length > 0);
  const active = (departments ?? []).filter((d) => d.is_active);

  function patch(index: number, changes: Partial<HostRule>) {
    onChange(rules.map((rule, i) => (i === index ? { ...rule, ...changes } : rule)));
  }

  function add() {
    const field = dropdowns[0];
    if (!field) return;
    const taken = rules.filter((r) => r.field === field.key).map((r) => r.equals);
    const equals = field.options.find((o) => !taken.includes(o)) ?? field.options[0];
    onChange([...rules, { field: field.key, equals, department_ids: [] }]);
  }

  return (
    <Card className="space-y-4">
      <div>
        <h2 className="text-sm font-semibold uppercase tracking-wide text-ink-soft">
          Host rules
        </h2>
        <p className="mt-1 text-sm text-ink-soft">
          Limit who a visitor can pick as their host, based on an answer on this form. An
          answer with no rule shows every department. &ldquo;Someone else&rdquo; is hidden
          while a rule applies.
        </p>
      </div>

      {rules.length === 0 && <p className="text-sm text-ink-soft">No rules yet.</p>}

      {rules.map((rule, index) => {
        const field = dropdowns.find((f) => f.key === rule.field);
        return (
          <fieldset key={index} className="space-y-3 rounded-xl border border-line p-4">
            <div className="flex flex-wrap items-end gap-3">
              <div>
                <Label htmlFor={`rule-${index}-field`}>When</Label>
                <Select
                  id={`rule-${index}-field`}
                  className="mt-1.5 h-10 text-sm"
                  disabled={disabled}
                  value={rule.field}
                  onChange={(event) => {
                    const next = dropdowns.find((f) => f.key === event.target.value);
                    patch(index, { field: event.target.value, equals: next?.options[0] ?? "" });
                  }}
                >
                  {!field && <option value={rule.field}>{rule.field} (missing)</option>}
                  {dropdowns.map((f) => (
                    <option key={f.key} value={f.key}>
                      {f.label}
                    </option>
                  ))}
                </Select>
              </div>
              <div>
                <Label htmlFor={`rule-${index}-equals`}>is</Label>
                <Select
                  id={`rule-${index}-equals`}
                  className="mt-1.5 h-10 text-sm"
                  disabled={disabled}
                  value={rule.equals}
                  onChange={(event) => patch(index, { equals: event.target.value })}
                >
                  {!field?.options.includes(rule.equals) && (
                    <option value={rule.equals}>{rule.equals} (missing)</option>
                  )}
                  {field?.options.map((option) => (
                    <option key={option} value={option}>
                      {option}
                    </option>
                  ))}
                </Select>
              </div>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                disabled={disabled}
                aria-label="Remove rule"
                onClick={() => onChange(rules.filter((_, i) => i !== index))}
              >
                <Trash2 className="h-4 w-4" />
              </Button>
            </div>

            <div>
              <p className="text-sm font-semibold">Hosts come only from</p>
              <div className="mt-2 flex flex-wrap gap-x-5 gap-y-2">
                {active.map((department) => (
                  <label key={department.id} className="flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      disabled={disabled}
                      checked={rule.department_ids.includes(department.id)}
                      onChange={(event) =>
                        patch(index, {
                          department_ids: event.target.checked
                            ? [...rule.department_ids, department.id]
                            : rule.department_ids.filter((id) => id !== department.id),
                        })
                      }
                    />
                    {department.name}
                  </label>
                ))}
              </div>
              {rule.department_ids.length === 0 && (
                <p className="mt-2 text-sm text-rose-600">
                  No department ticked: nobody could be picked for this answer.
                </p>
              )}
            </div>
          </fieldset>
        );
      })}

      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={disabled || dropdowns.length === 0}
        onClick={add}
      >
        <Plus className="h-4 w-4" /> Add rule
      </Button>
      {dropdowns.length === 0 && (
        <p className="text-sm text-ink-soft">Add a dropdown field to this form to make rules.</p>
      )}
    </Card>
  );
}
