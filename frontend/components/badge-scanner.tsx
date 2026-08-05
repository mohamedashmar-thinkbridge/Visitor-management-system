"use client";

import { ScanLine, X } from "lucide-react";
import { useEffect, useRef } from "react";

import { Alert, Button } from "@/components/ui";
import { useCameraStream } from "@/lib/use-camera";

/** QR scanner built on the browser's own barcode decoder.
 *
 * ponytail: no jsQR / ZXing bundle. `BarcodeDetector` is native in Chrome, Edge
 * and Android WebView -- which is what a reception tablet runs -- and where it is
 * missing (Safari, Firefox) the visitor's own phone camera app decodes the badge
 * and opens /checkin?code=... directly, because the QR encodes a URL. The manual
 * code box is the third path. Add a decoder library only if in-browser scanning
 * on Safari becomes a hard requirement.
 */
declare global {
  interface Window {
    BarcodeDetector?: new (options?: { formats?: string[] }) => {
      detect(source: CanvasImageSource): Promise<{ rawValue: string }[]>;
    };
  }
}

const POLL_MS = 400;

/** Call from an event handler, never during render -- `window` does not exist on
 * the server and a render-time answer would differ between the two. */
export function canScanInBrowser(): boolean {
  return typeof window !== "undefined" && "BarcodeDetector" in window;
}

export function BadgeScanner({
  onScan,
  onClose,
}: {
  onScan: (code: string) => void;
  onClose: () => void;
}) {
  const { videoRef, error, ready } = useCameraStream(true, "environment");
  // Held in a ref so the polling effect is not torn down and rebuilt every time
  // the parent re-renders with a fresh inline handler.
  const handler = useRef(onScan);
  useEffect(() => {
    handler.current = onScan;
  }, [onScan]);

  useEffect(() => {
    if (!ready) return;
    const detector = new window.BarcodeDetector!({ formats: ["qr_code"] });
    let stopped = false;

    const timer = setInterval(async () => {
      const video = videoRef.current;
      if (stopped || !video || video.readyState < 2) return;
      try {
        const [first] = await detector.detect(video);
        if (first?.rawValue && !stopped) {
          stopped = true;
          handler.current(first.rawValue);
        }
      } catch {
        // A single failed frame is normal -- motion blur, bad light. Keep polling.
      }
    }, POLL_MS);

    return () => {
      stopped = true;
      clearInterval(timer);
    };
  }, [ready, videoRef]);

  return (
    <div className="space-y-3 rounded-xl border border-brand-200 bg-lavender p-3 sm:p-4">
      <div className="flex items-center justify-between gap-2">
        <span className="flex items-center gap-2 text-sm font-semibold text-brand-700">
          <ScanLine className="h-4 w-4" />
          Point the camera at the badge QR
        </span>
        <Button type="button" variant="ghost" size="icon" onClick={onClose} aria-label="Close scanner">
          <X className="h-4 w-4" />
        </Button>
      </div>

      {error ? (
        <Alert>{error}</Alert>
      ) : (
        <div className="relative overflow-hidden rounded-lg bg-ink">
          <video ref={videoRef} playsInline muted className="aspect-4/3 w-full object-cover" />
          {/* Aiming frame. Decoration only -- the detector reads the whole frame. */}
          <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
            <div className="h-40 w-40 rounded-xl border-2 border-white/80" />
          </div>
          {!ready && (
            <p className="absolute inset-x-0 bottom-3 text-center text-sm text-white/80">
              Starting camera...
            </p>
          )}
        </div>
      )}
    </div>
  );
}
