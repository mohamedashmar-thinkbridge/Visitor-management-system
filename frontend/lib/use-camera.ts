"use client";

import { useEffect, useRef, useState } from "react";

/** HTMLMediaElement.HAVE_CURRENT_DATA -- at least one frame is decoded. */
const HAVE_CURRENT_DATA = 2;
const FRAME_TIMEOUT_MS = 8000;

/** Attaches a live camera stream to a <video>, and stops it again.
 *
 * Shared by the photo field and the badge scanner -- both need exactly this and
 * nothing more. The teardown is the part that matters: a MediaStream left running
 * keeps the camera indicator lit long after the component is gone.
 */
export function useCameraStream(active: boolean, facing: "environment" | "user" = "environment") {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    if (!active) return;
    let stream: MediaStream | null = null;
    let cancelled = false;

    void (async () => {
      // Undefined on plain http from anything but localhost. Reception tablets
      // hit the dev server by LAN IP, so say so rather than "camera failed".
      if (!navigator.mediaDevices?.getUserMedia) {
        setError("The camera needs a secure connection (https, or localhost).");
        return;
      }
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          video: { facingMode: facing, width: { ideal: 1280 }, height: { ideal: 960 } },
          audio: false,
        });
        if (cancelled || !videoRef.current) {
          stream.getTracks().forEach((track) => track.stop());
          return;
        }
        const video = videoRef.current;
        video.srcObject = stream;
        await video.play();

        // play() resolves before the first frame lands, and a video with no
        // dimensions yet captures as a blank 0x0 canvas. Wait for real data --
        // this is the difference between a Capture button that works and one
        // that silently does nothing.
        if (video.readyState < HAVE_CURRENT_DATA) {
          const arrived = await new Promise<boolean>((resolve) => {
            const done = () => resolve(true);
            video.addEventListener("loadeddata", done, { once: true });
            setTimeout(() => {
              video.removeEventListener("loadeddata", done);
              resolve(false);
            }, FRAME_TIMEOUT_MS);
          });
          if (cancelled) return;
          if (!arrived) {
            setError("The camera opened but is not sending any video. Check that no other app is using it.");
            return;
          }
        }
        if (cancelled) return;
        // Clear any error left over from the previous facingMode attempt.
        setError(null);
        setReady(true);
      } catch (failure) {
        setError(describe(failure));
      }
    })();

    return () => {
      cancelled = true;
      setReady(false);
      stream?.getTracks().forEach((track) => track.stop());
    };
  }, [active, facing]);

  return { videoRef, error, ready };
}

function describe(failure: unknown): string {
  const name = (failure as { name?: string })?.name;
  if (name === "NotAllowedError" || name === "SecurityError")
    return "Camera permission was denied. Allow it in your browser settings and try again.";
  if (name === "NotFoundError" || name === "OverconstrainedError")
    return "No camera was found on this device.";
  if (name === "NotReadableError") return "The camera is already in use by another app.";
  return failure instanceof Error ? failure.message : "The camera could not be started.";
}

/** Grab the current video frame as a JPEG file. */
export function grabFrame(video: HTMLVideoElement, filename: string): Promise<File> {
  if (!video.videoWidth || !video.videoHeight)
    return Promise.reject(new Error("No video frame to capture yet — give the camera a moment."));
  const canvas = document.createElement("canvas");
  canvas.width = video.videoWidth;
  canvas.height = video.videoHeight;
  canvas.getContext("2d")?.drawImage(video, 0, 0);
  return new Promise((resolve, reject) => {
    canvas.toBlob(
      (blob) =>
        blob
          ? resolve(new File([blob], filename, { type: "image/jpeg" }))
          : reject(new Error("Could not capture the frame")),
      "image/jpeg",
      0.9,
    );
  });
}
