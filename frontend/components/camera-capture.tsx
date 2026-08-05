"use client";

import { Camera, RefreshCw, SwitchCamera, X } from "lucide-react";
import { useRef, useState } from "react";

import { Alert, Button } from "@/components/ui";
import { grabFrame, useCameraStream } from "@/lib/use-camera";

/** In-app camera. Live preview, shoot, review, retake -- no leaving the form.
 *
 * The file picker stays as the fallback path in PhotoField: a desktop with no
 * webcam, a denied permission and an http origin all end up there. */
export function CameraCapture({
  onCapture,
  onClose,
  label = "Take photo",
}: {
  onCapture: (file: File) => void | Promise<void>;
  onClose: () => void;
  label?: string;
}) {
  const [facing, setFacing] = useState<"environment" | "user">("environment");
  const { videoRef, error, ready } = useCameraStream(true, facing);
  const [shot, setShot] = useState<{ file: File; url: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const shotRef = useRef<string | null>(null);

  async function shoot() {
    if (!videoRef.current) return;
    try {
      const file = await grabFrame(videoRef.current, `photo-${Date.now()}.jpg`);
      if (shotRef.current) URL.revokeObjectURL(shotRef.current);
      shotRef.current = URL.createObjectURL(file);
      setShot({ file, url: shotRef.current });
      setProblem(null);
    } catch (failure) {
      // A capture that cannot happen must say so; a dead button reads as a bug.
      setProblem(failure instanceof Error ? failure.message : "The photo could not be captured.");
    }
  }

  function retake() {
    if (shotRef.current) URL.revokeObjectURL(shotRef.current);
    shotRef.current = null;
    setShot(null);
  }

  async function accept() {
    if (!shot) return;
    setBusy(true);
    try {
      await onCapture(shot.file);
      retake();
      onClose();
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-3 rounded-xl border border-brand-200 bg-lavender p-3 sm:p-4">
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm font-semibold text-brand-700">{label}</span>
        <Button type="button" variant="ghost" size="icon" onClick={onClose} aria-label="Close camera">
          <X className="h-4 w-4" />
        </Button>
      </div>

      {problem && <Alert>{problem}</Alert>}

      {error ? (
        <Alert>{error}</Alert>
      ) : (
        <div className="relative overflow-hidden rounded-lg bg-ink">
          {/* Fixed 3:4 so the frame does not jump when the stream resolves, and
              mirrored on the selfie camera because an un-mirrored one is
              disorienting to aim. */}
          <video
            ref={videoRef}
            playsInline
            muted
            className={`aspect-3/4 w-full object-cover sm:aspect-4/3 ${
              facing === "user" ? "scale-x-[-1]" : ""
            } ${shot ? "invisible" : ""}`}
          />
          {shot && (
            /* eslint-disable-next-line @next/next/no-img-element */
            <img
              src={shot.url}
              alt="Captured photo"
              className="absolute inset-0 h-full w-full object-cover"
            />
          )}
          {!ready && !shot && (
            <p className="absolute inset-0 flex items-center justify-center text-sm text-white/80">
              Starting camera...
            </p>
          )}
        </div>
      )}

      {!error && (
        <div className="flex flex-wrap gap-2">
          {shot ? (
            <>
              <Button type="button" onClick={accept} disabled={busy} className="flex-1">
                {busy ? "Uploading..." : "Use this photo"}
              </Button>
              <Button type="button" variant="outline" onClick={retake} disabled={busy}>
                <RefreshCw className="h-4 w-4" />
                Retake
              </Button>
            </>
          ) : (
            <>
              <Button type="button" onClick={shoot} disabled={!ready} className="flex-1">
                <Camera className="h-4 w-4" />
                Capture
              </Button>
              <Button
                type="button"
                variant="outline"
                onClick={() => setFacing((f) => (f === "environment" ? "user" : "environment"))}
                aria-label="Switch camera"
              >
                <SwitchCamera className="h-4 w-4" />
              </Button>
            </>
          )}
        </div>
      )}
    </div>
  );
}
