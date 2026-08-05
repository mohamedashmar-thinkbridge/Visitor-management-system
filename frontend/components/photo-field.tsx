"use client";

import { useQuery } from "@tanstack/react-query";
import { Camera, ImageUp } from "lucide-react";
import { createContext, useContext, useEffect, useRef, useState } from "react";
import { useController, useFormContext } from "react-hook-form";

import { CameraCapture } from "@/components/camera-capture";
import type { ControlProps } from "@/components/field-registry";
import { Button, FieldError } from "@/components/ui";
import { api, publicApi } from "@/lib/api";
import { compressImage, UnsupportedImage } from "@/lib/compress-image";

/** What the browser will offer in the file picker, and the only two types the server
 * stores. Not a security control -- `accept` is a hint a determined user can ignore, and
 * the server sniffs the bytes regardless -- but it stops the honest mistake at the
 * picker, which is where it is cheapest to stop. */
const ACCEPT = "image/jpeg,image/png";

/** Fallback cap if the limit lookup fails. Matches the server's own default, so a photo
 * compressed against it will be accepted. */
const FALLBACK_MAX_KB = 1024;

/** Where a photo goes. Defaults to the authenticated upload; the visitor portal
 * overrides it with the unauthenticated one.
 *
 * A context rather than a prop because the alternative is threading an `uploader`
 * through DynamicForm and the field registry to reach one leaf that needs it. */
export const UploaderContext = createContext<(file: File) => Promise<{ blob_path: string }>>(
  (file) => api.upload(file, "photos"),
);

/** Photo / image capture.
 *
 * Two ways in, because one is never enough on a mixed floor of desktops, tablets
 * and phones: an in-app camera (getUserMedia, so the visitor's photo is taken
 * without leaving the form) and a plain file picker for an existing image, a
 * desktop with no webcam, or a denied permission. */
export function PhotoField({ field, name }: ControlProps) {
  const uploadFile = useContext(UploaderContext);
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
  const [stage, setStage] = useState<"compressing" | "uploading">("uploading");
  const [failure, setFailure] = useState<string | null>(null);
  const [cameraOpen, setCameraOpen] = useState(false);
  const previewRef = useRef<string | null>(null);

  // The server's current cap, so the compressor aims at the right number. Cached for the
  // session: it is one integer that changes when an administrator changes it, and
  // refetching it per photo would be a request per keystroke of a busy reception desk.
  const { data: limit } = useQuery({
    queryKey: ["photo-limit"],
    queryFn: publicApi.photoLimit,
    staleTime: Infinity,
  });
  const maxKb = limit?.max_photo_kb ?? FALLBACK_MAX_KB;

  // A blob URL outlives the component unless it is released by hand.
  useEffect(() => () => {
    if (previewRef.current) URL.revokeObjectURL(previewRef.current);
  }, []);

  async function upload(file: File | undefined) {
    if (!file) return;
    setFailure(null);
    setBusy(true);
    try {
      // Compress before uploading, not after: a phone camera hands over 4-8MB and the
      // server's ceiling is under one. Without this the visitor waits out the whole
      // upload to be told it was too large.
      setStage("compressing");
      const compressed = await compressImage(file, maxKb);
      setStage("uploading");
      const uploaded = await uploadFile(compressed);
      onChange(uploaded.blob_path);
      // Show the local copy: the stored one is private and needs a signed URL. The
      // compressed one, so the preview is what reception will actually see.
      if (previewRef.current) URL.revokeObjectURL(previewRef.current);
      previewRef.current = URL.createObjectURL(compressed);
      setPreview(previewRef.current);
    } catch (uploadError) {
      setFailure(
        uploadError instanceof UnsupportedImage || uploadError instanceof Error
          ? uploadError.message
          : "Upload failed",
      );
      throw uploadError; // keeps the camera open on the shot that failed
    } finally {
      setBusy(false);
    }
  }

  function clear() {
    if (previewRef.current) URL.revokeObjectURL(previewRef.current);
    previewRef.current = null;
    setPreview(null);
    onChange("");
  }

  if (cameraOpen) {
    return (
      <div className="space-y-2">
        <CameraCapture
          label={field.label}
          onClose={() => setCameraOpen(false)}
          onCapture={upload}
        />
        <FieldError>{failure ?? error?.message}</FieldError>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {value ? (
        <div className="flex flex-wrap items-start gap-4">
          {preview ? (
            /* Blob preview of a just-taken photo -- next/image cannot optimise it. */
            /* eslint-disable-next-line @next/next/no-img-element */
            <img
              src={preview}
              alt="Captured photo preview"
              className="h-40 w-32 rounded-lg border border-line object-cover"
            />
          ) : (
            <p className="flex h-40 w-32 items-center justify-center rounded-lg bg-lavender text-center text-xs text-ink-soft">
              Photo attached
            </p>
          )}
          <div className="flex gap-2">
            <Button type="button" variant="outline" size="sm" onClick={() => setCameraOpen(true)}>
              <Camera className="h-4 w-4" />
              Retake
            </Button>
            <Button type="button" variant="ghost" size="sm" onClick={clear}>
              Remove
            </Button>
          </div>
        </div>
      ) : (
        <div className="rounded-lg border border-dashed border-brand-200 bg-lavender p-4 text-center">
          {/* States the real limit, and that large photos are handled rather than
              refused -- a visitor who reads "up to 1MB" and stops to find photo editing
              software has been failed by the copy, not by the limit. */}
          <p className="text-sm text-ink-soft">
            JPEG or PNG. Larger photos are resized automatically to stay under {maxKb}KB.
          </p>
          <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:justify-center">
            <Button type="button" onClick={() => setCameraOpen(true)} disabled={busy}>
              <Camera className="h-4 w-4" />
              Take photo
            </Button>
            {/* A styled label, not a Button wrapping one: a <button> around a
                <label> is invalid and does not reliably open the picker. */}
            <label
              htmlFor={name}
              className="inline-flex h-11 cursor-pointer items-center justify-center gap-2 rounded-lg border border-line px-5 font-semibold text-ink hover:bg-lavender"
            >
              <ImageUp className="h-4 w-4" />
              {busy ? (stage === "compressing" ? "Resizing..." : "Uploading...") : "Choose a file"}
              <input
                id={name}
                type="file"
                accept={ACCEPT}
                className="sr-only"
                disabled={busy}
                onChange={(event) => void upload(event.target.files?.[0]).catch(() => {})}
              />
            </label>
          </div>
        </div>
      )}

      <FieldError>{failure ?? error?.message}</FieldError>
    </div>
  );
}
