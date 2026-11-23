"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Trash2 } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";

import { FieldPropertiesPanel } from "@/components/field-properties";
import { HostRulesEditor } from "@/components/host-rules-editor";
import { DynamicForm } from "@/components/dynamic-form";
import {
  Alert,
  Button,
  Card,
  Input,
  Label,
  Select,
  Spinner,
  StatusBadge,
  Textarea,
} from "@/components/ui";
import { api } from "@/lib/api";
import {
  FIELD_TYPES,
  FIELD_TYPE_LABELS as TYPE_LABELS,
  type FieldDef,
  type Department,
  type FieldType,
  type FormTemplate,
} from "@/lib/types";
import { cn } from "@/lib/utils";

export default function FormBuilderPage() {
  const { id } = useParams<{ id: string }>();
  const queryClient = useQueryClient();

  const { data: template, isLoading, error } = useQuery<FormTemplate>({
    queryKey: ["form", id],
    queryFn: () => api.getForm(id),
  });

  const [draft, setDraft] = useState<FormTemplate | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [showPreview, setShowPreview] = useState(false);

  useEffect(() => {
    if (template) setDraft(template);
  }, [template]);

  const { data: departments } = useQuery<Department[]>({
    queryKey: ["departments"],
    queryFn: api.listDepartments,
  });

  const save = useMutation({
    mutationFn: (payload: FormTemplate) =>
      api.updateForm(id, {
        name: payload.name,
        description: payload.description,
        // Persist list position as `order` so every consumer sees the same layout.
        fields: payload.fields.map((field, index) => ({ ...field, order: index + 1 })),
        host_rules: payload.host_rules,
      }),
    onSuccess: (updated) => {
      queryClient.setQueryData(["form", id], updated);
      queryClient.invalidateQueries({ queryKey: ["forms"] });
      setDraft(updated);
      setFailure(null);
      setSaved(true);
    },
    onError: (saveError) =>
      setFailure(saveError instanceof Error ? saveError.message : "Could not save"),
  });

  const changeStatus = useMutation({
    mutationFn: (action: "publish" | "archive") =>
      action === "publish" ? api.publishForm(id) : api.archiveForm(id),
    onSuccess: (updated) => {
      queryClient.setQueryData(["form", id], updated);
      queryClient.invalidateQueries({ queryKey: ["forms"] });
      setDraft(updated);
      setFailure(null);
    },
    onError: (statusError) =>
      setFailure(statusError instanceof Error ? statusError.message : "Could not change status"),
  });

  if (isLoading) return <Spinner label="Loading form" />;
  if (error) return <Alert>{(error as Error).message}</Alert>;
  if (!draft) return null;

  const readOnly = draft.status === "archived";

  function update(changes: Partial<FormTemplate>) {
    setDraft((current) => (current ? { ...current, ...changes } : current));
    setSaved(false);
  }

  function updateField(index: number, changes: Partial<FieldDef>) {
    update({
      fields: draft!.fields.map((field, i) => (i === index ? { ...field, ...changes } : field)),
    });
  }

  function addField(type: FieldType) {
    const field: FieldDef = {
      key: uniqueKey(draft!.fields, type),
      type,
      label: TYPE_LABELS[type],
      required: false,
      order: draft!.fields.length + 1,
      options: type === "dropdown" ? ["Option 1"] : [],
      fields:
        type === "group"
          ? [{ key: "item_name", type: "text", label: "Item", required: true, order: 1 }]
          : [],
    };
    update({ fields: [...draft!.fields, field] });
    setSelected(draft!.fields.length);
  }

  function move(index: number, delta: number) {
    const next = [...draft!.fields];
    const target = index + delta;
    if (target < 0 || target >= next.length) return;
    [next[index], next[target]] = [next[target], next[index]];
    update({ fields: next });
    setSelected(target);
  }

  function removeField(index: number) {
    update({ fields: draft!.fields.filter((_, i) => i !== index) });
    setSelected(null);
  }

  return (
    <div className="space-y-6">
      <div>
        <Link href="/admin/forms" className="text-sm font-semibold text-brand-600 hover:underline">
          ← All forms
        </Link>
        <div className="mt-2 flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <h1 className="text-2xl font-bold">{draft.name}</h1>
            <StatusBadge status={draft.status} />
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" size="sm" onClick={() => setShowPreview((v) => !v)}>
              {showPreview ? "Hide preview" : "Preview"}
            </Button>
            {!readOnly && (
              <Button size="sm" onClick={() => save.mutate(draft)} disabled={save.isPending}>
                {save.isPending ? "Saving..." : saved ? "Saved" : "Save changes"}
              </Button>
            )}
            {draft.status === "draft" && (
              <Button
                variant="secondary"
                size="sm"
                onClick={() => changeStatus.mutate("publish")}
                disabled={changeStatus.isPending || draft.fields.length === 0}
              >
                Publish
              </Button>
            )}
            {draft.status === "published" && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => changeStatus.mutate("archive")}
                disabled={changeStatus.isPending}
              >
                Archive
              </Button>
            )}
          </div>
        </div>
      </div>

      {failure && <Alert>{failure}</Alert>}
      {draft.status === "published" && (
        <Alert tone="info">
          This form is live. Editing it is safe — existing submissions keep their own copy of the
          fields they were captured with.
        </Alert>
      )}
      {readOnly && <Alert tone="info">Archived forms are read-only.</Alert>}

      {showPreview ? (
        <Card>
          <p className="mb-5 text-sm font-semibold uppercase tracking-wide text-ink-soft">
            Preview — the same renderer reception uses
          </p>
          {draft.fields.length === 0 ? (
            <p className="text-ink-soft">Add a field to see the preview.</p>
          ) : (
            <DynamicForm
              key={JSON.stringify(draft.fields)}
              fields={draft.fields}
              onSubmit={() => {}}
              submitLabel="Submit (disabled in preview)"
              disabled
            />
          )}
        </Card>
      ) : (
        <>
          <Card className="grid gap-4 sm:grid-cols-2">
            <div>
              <Label htmlFor="form-name">Form name</Label>
              <Input
                id="form-name"
                className="mt-1.5"
                value={draft.name}
                disabled={readOnly}
                onChange={(event) => update({ name: event.target.value })}
              />
            </div>
            <div>
              <Label htmlFor="form-desc">Description</Label>
              <Textarea
                id="form-desc"
                rows={2}
                className="mt-1.5"
                value={draft.description ?? ""}
                disabled={readOnly}
                onChange={(event) => update({ description: event.target.value })}
              />
            </div>
          </Card>

          <HostRulesEditor
            fields={draft.fields}
            rules={draft.host_rules ?? []}
            departments={departments}
            disabled={readOnly}
            onChange={(host_rules) => update({ host_rules })}
          />

          <div className="grid gap-6 lg:grid-cols-[20rem_1fr]">
            <Card className="space-y-3 self-start">
              <h2 className="text-sm font-semibold uppercase tracking-wide text-ink-soft">
                Fields ({draft.fields.length})
              </h2>

              <ul className="space-y-2">
                {draft.fields.map((field, index) => (
                  <li key={`${field.key}-${index}`}>
                    <div
                      className={cn(
                        "flex items-center gap-1 rounded-lg border px-2 py-2",
                        selected === index
                          ? "border-brand-200 bg-brand-50"
                          : "border-line bg-white",
                      )}
                    >
                      <button
                        type="button"
                        onClick={() => setSelected(index)}
                        className="min-w-0 flex-1 text-left text-sm"
                      >
                        <span className="block truncate font-semibold text-ink">
                          {field.label}
                        </span>
                        <span className="block text-xs text-ink-soft">
                          {TYPE_LABELS[field.type]}
                          {field.required ? " · required" : ""}
                        </span>
                      </button>
                      {!readOnly && (
                        <>
                          {/* ponytail: buttons, not drag-and-drop. Keyboard- and
                              screen-reader-accessible for free, and no dnd library. */}
                          <Button
                            variant="ghost"
                            size="icon"
                            onClick={() => move(index, -1)}
                            disabled={index === 0}
                            aria-label={`Move ${field.label} up`}
                          >
                            <ArrowUp className="h-4 w-4" />
                          </Button>
                          <Button
                            variant="ghost"
                            size="icon"
                            onClick={() => move(index, 1)}
                            disabled={index === draft.fields.length - 1}
                            aria-label={`Move ${field.label} down`}
                          >
                            <ArrowDown className="h-4 w-4" />
                          </Button>
                          <Button
                            variant="ghost"
                            size="icon"
                            onClick={() => removeField(index)}
                            aria-label={`Delete ${field.label}`}
                          >
                            <Trash2 className="h-4 w-4" />
                          </Button>
                        </>
                      )}
                    </div>
                  </li>
                ))}
              </ul>

              {draft.fields.length === 0 && (
                <p className="text-sm text-ink-soft">No fields yet. Add one below.</p>
              )}

              {!readOnly && (
                <div className="border-t border-line pt-3">
                  <Label htmlFor="add-field">Add a field</Label>
                  <Select
                    id="add-field"
                    className="mt-1.5"
                    value=""
                    onChange={(event) => {
                      if (event.target.value) addField(event.target.value as FieldType);
                    }}
                  >
                    <option value="">Choose a type...</option>
                    {FIELD_TYPES.map((type) => (
                      <option key={type} value={type}>
                        {TYPE_LABELS[type]}
                      </option>
                    ))}
                  </Select>
                </div>
              )}
            </Card>

            {selected != null && draft.fields[selected] ? (
              <FieldPropertiesPanel
                field={draft.fields[selected]}
                siblings={draft.fields}
                readOnly={readOnly}
                onChange={(changes) => updateField(selected, changes)}
              />
            ) : (
              <Card>
                <p className="text-ink-soft">Select a field to edit its properties.</p>
              </Card>
            )}
          </div>
        </>
      )}
    </div>
  );
}

function uniqueKey(fields: FieldDef[], type: string): string {
  const taken = new Set(fields.map((field) => field.key));
  let index = 1;
  let key = `${type}_field`;
  while (taken.has(key)) key = `${type}_field_${++index}`;
  return key;
}
