/** Shrink a photo in the browser, before it goes anywhere near the network.
 *
 * Two reasons this is worth doing on the client rather than only on the server, which
 * also re-encodes (see backend/app/services/photos.py):
 *
 *   1. A phone camera produces 4-8MB files. The server's limit is under a megabyte, so
 *      without this the visitor uploads eight megabytes over lobby wifi and *then* gets
 *      told it was too big. Compressing first turns a failure into a success.
 *   2. The upload is the slowest step in the form. A 400KB post finishes while a 6MB one
 *      is still going, on the connection a visitor actually has.
 *
 * The server still enforces everything. This is a courtesy to the person holding the
 * phone, never a security control -- anything here can be bypassed by not using the page.
 */

/** What the server will store. Anything else is refused here with a readable message
 * rather than sent up to earn a 415. */
const ACCEPTED = ["image/jpeg", "image/png"];

/** Longest edge kept, matching MAX_EDGE_PX on the server. Larger buys nothing: the
 * image ends up on a badge and in a 128px table thumbnail. */
const MAX_EDGE = 1600;

/** Floor for the downscale-and-retry, matching MIN_EDGE_PX on the server. */
const MIN_EDGE = 320;

const QUALITY_STEPS = [0.85, 0.75, 0.65, 0.6];

/** Aim under the server's cap rather than at it. The server re-encodes what it
 * receives, and landing a byte under the limit here only to be rejected there would be
 * the most confusing possible outcome. */
const HEADROOM = 0.9;

export class UnsupportedImage extends Error {}

/**
 * @param file    what the visitor picked, or the camera produced
 * @param maxKb   the server's current limit, from GET /public/photo-limit
 * @returns a File at or under `maxKb`, ready to upload
 */
export async function compressImage(file: File, maxKb: number): Promise<File> {
  // file.type is the browser's guess from the extension and is trivially wrong. It is
  // still worth checking, because it catches the honest mistake (a visitor picking a
  // HEIC straight off an iPhone) with a better message than a decode failure gives.
  if (file.type && !ACCEPTED.includes(file.type)) {
    throw new UnsupportedImage("Please choose a JPEG or PNG image.");
  }

  const budget = Math.floor(maxKb * 1024 * HEADROOM);

  // Already small enough, and the server will normalise it anyway. Re-encoding a 40KB
  // PNG screenshot as JPEG would only make it blurrier.
  if (file.size <= budget) return file;

  const bitmap = await decode(file);
  try {
    let edge = Math.min(MAX_EDGE, Math.max(bitmap.width, bitmap.height));
    // Quality first, then dimensions -- the same order as the server, so the two agree
    // about what a photo looks like by the time it is stored.
    for (;;) {
      const canvas = draw(bitmap, edge);
      for (const quality of QUALITY_STEPS) {
        const blob = await encode(canvas, quality);
        if (blob.size <= budget) return named(blob, file.name);
      }
      if (edge <= MIN_EDGE) {
        // Every step exhausted. Hand back the smallest attempt and let the server have
        // the final say: it may still accept it, and its rejection message names the
        // limit and who can change it.
        return named(await encode(draw(bitmap, MIN_EDGE), 0.6), file.name);
      }
      edge = Math.max(MIN_EDGE, Math.round(edge * 0.75));
    }
  } finally {
    bitmap.close();
  }
}

/** imageOrientation matters: a phone stores the sensor's pixels plus an EXIF tag saying
 * which way up they are. Drawing to a canvas drops the tag, so without this a portrait
 * photo arrives sideways and stays sideways on the printed badge. */
async function decode(file: File): Promise<ImageBitmap> {
  try {
    return await createImageBitmap(file, { imageOrientation: "from-image" });
  } catch {
    throw new UnsupportedImage("That image could not be read. Try taking the photo again.");
  }
}

function draw(bitmap: ImageBitmap, edge: number): HTMLCanvasElement {
  const scale = Math.min(1, edge / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(bitmap.width * scale));
  canvas.height = Math.max(1, Math.round(bitmap.height * scale));
  const context = canvas.getContext("2d");
  if (!context) throw new UnsupportedImage("This browser cannot process the image.");
  // A transparent PNG drawn straight onto a canvas and encoded as JPEG comes out with
  // black where it was transparent. White, because a badge is printed on white paper.
  context.fillStyle = "#ffffff";
  context.fillRect(0, 0, canvas.width, canvas.height);
  context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  return canvas;
}

function encode(canvas: HTMLCanvasElement, quality: number): Promise<Blob> {
  return new Promise((resolve, reject) =>
    canvas.toBlob(
      (blob) => (blob ? resolve(blob) : reject(new UnsupportedImage("The image could not be compressed."))),
      "image/jpeg",
      quality,
    ),
  );
}

/** Always .jpg: the output of the quality loop is a JPEG whatever went in, and a PNG
 * extension on JPEG bytes is the kind of mismatch that makes a bug hard to find later.
 * The server names the stored file itself regardless. */
function named(blob: Blob, original: string): File {
  const stem = original.replace(/\.[^./\\]+$/, "") || "photo";
  return new File([blob], `${stem}.jpg`, { type: "image/jpeg" });
}
