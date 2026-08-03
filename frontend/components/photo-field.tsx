"use client";

import { useState } from "react";
import { useController, useFormContext } from "react-hook-form";

import type { ControlProps } from "@/components/field-registry";
import { Button, FieldError } from "@/components/ui";
import { absoluteUrl, api } from "@/lib/api";

/** Photo / image capture.
 *
 * `capture="environment"` makes phones and tablets open the camera directly, so
 * there is no getUserMedia stream, no canvas and no permissions dance to
 * maintain. Desktops fall back to a normal file picker.
 * ponytail: swap in a MediaDevices component only if a desktop webcam becomes a
 * hard requirement. */
export function PhotoField({ field, name }: ControlProps) {
  const { control } = useFormContext();
  const {
    field: { value, onChange },
    fieldState: { error },
  } = useController({
    name,
    control,
    rules: field.required ? { required: `${field.label} is required` } : undefined,
  });

  const [preview, setPreview] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  async function handleFile(file: File | undefined) {
    if (!file) return;
    setFailure(null);
    setBusy(true);
    // Show the local file immediately; the stored copy is private and needs a
    // signed URL to read back.
    const localPreview = URL.createObjectURL(file);
    try {
      const uploaded = await api.upload(file, "photos");
      onChange(uploaded.blob_path);
      setPreview(localPreview);
    } catch (uploadError) {
      URL.revokeObjectURL(localPreview);
      setFailure(uploadError instanceof Error ? uploadError.message : "Upload failed");
    } finally {
      setBusy(false);
    }
  }

  function clear() {
    if (preview) URL.revokeObjectURL(preview);
    setPreview(null);
    onChange("");
  }

  return (
    <div className="space-y-3">
      {preview ? (
        <div className="flex items-start gap-4">
          {/* Blob preview of a just-picked file -- next/image cannot optimise it. */}
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            src={absoluteUrl(preview)}
            alt="Captured photo preview"
            className="h-32 w-24 rounded-lg border border-line object-cover"
          />
          <Button type="button" variant="outline" size="sm" onClick={clear}>
            Replace
          </Button>
        </div>
      ) : (
        <label
          className="flex cursor-pointer flex-col items-center justify-center gap-1 rounded-lg border border-dashed border-brand-200 bg-lavender px-4 py-8 text-center text-sm text-ink-soft hover:bg-brand-50"
          htmlFor={name}
        >
          <span className="font-semibold text-brand-700">
            {busy ? "Uploading..." : "Take or choose a photo"}
          </span>
          <span>JPEG, PNG or WEBP, up to 10MB</span>
          <input
            id={name}
            type="file"
            accept="image/*"
            capture="environment"
            className="sr-only"
            disabled={busy}
            onChange={(event) => handleFile(event.target.files?.[0])}
          />
        </label>
      )}

      {value ? <p className="text-xs text-ink-soft">Stored as {String(value)}</p> : null}
      <FieldError>{failure ?? error?.message}</FieldError>
    </div>
  );
}
