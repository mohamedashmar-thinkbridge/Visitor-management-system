"use client";

import { useEffect, useState } from "react";

import { ErrorShell } from "@/components/error-shell";
import { publicApi } from "@/lib/api";

/** How often to check whether a console is open. A second is fast enough that a visitor
 * does not get to read anything, and slow enough that the probe below costs nothing. */
const PROBE_INTERVAL_MS = 1000;

/** How long a `debugger` statement has to take before it counts as "something paused
 * on it". With no devtools attached the statement is a no-op and the two clock reads
 * land in the same millisecond, so the gap between signal and noise is enormous; the
 * threshold only has to sit above a scheduler hiccup on a slow reception tablet. */
const PAUSE_THRESHOLD_MS = 120;

/** A function whose body is a single `debugger` statement, or null if the page may not
 * build one.
 *
 * Compiled from a string on purpose, and this is the part that is easy to "tidy" back
 * into a bug: the production minifier deletes a literal `debugger` statement outright.
 * Verified against this app's own build -- with the statement written inline, `next
 * build` emitted zero occurrences of it into .next/static/chunks, so the guard shipped
 * dead in exactly the deployment it exists for while working perfectly in `next dev`. A
 * string is opaque to the compressor and survives.
 *
 * Returns null under a Content-Security-Policy without 'unsafe-eval'. Nothing detects an
 * open console at that point, so the guard simply stays off rather than pretending: an
 * unarmed guard is better than one that locks the page for a reason it cannot verify.
 */
function breakpoint(): (() => void) | null {
  try {
    return new Function("debugger") as () => void;
  } catch {
    return null;
  }
}

/** Blanks the page when someone opens browser devtools, unless their address is on
 * DEVTOOLS_ALLOW_IPS.
 *
 * What this is: a deterrent aimed at a curious visitor poking at the lobby tablet. What
 * it is not, and cannot be made into: a security control. The page was rendered on their
 * machine, so disabling JavaScript, blocking the request below, or setting a breakpoint
 * before this mounts all defeat it, and no code shipped to a browser can prevent that.
 * Nothing here should ever be the reason something is safe -- the session cookie, the
 * rate limits and the narrow public response shapes are still doing that work.
 *
 * Detection is the timing of a `debugger` statement. Every other trick is worse: the
 * `outerWidth - innerWidth` heuristic misses an undocked window entirely and fires on
 * browser sidebars and zoom, and the console-getter trick stopped working years ago.
 * The known ceiling of this one is Chrome's "Deactivate breakpoints" toggle, which makes
 * `debugger` a no-op and takes the check with it -- and which is also a thing no visitor
 * on a lobby tablet knows about. There is no better client-side signal to upgrade to;
 * the real upgrade is deciding this does not need to exist.
 *
 * Failing closed is deliberate: if the allow-list lookup does not answer, the guard
 * arms. Otherwise blocking one request in the Network tab would be enough to switch it
 * off, which would make the whole thing theatre.
 */
export function DevtoolsGuard({ children }: { children: React.ReactNode }) {
  const [locked, setLocked] = useState(false);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setInterval> | undefined;

    publicApi
      .devtoolsAccess()
      .then((access) => access.allowed)
      .catch(() => false)
      .then((allowed) => {
        if (cancelled || allowed) return;

        const pause = breakpoint();
        if (!pause) return;

        const probe = () => {
          const start = performance.now();
          pause();
          if (performance.now() - start > PAUSE_THRESHOLD_MS) {
            clearInterval(timer);
            // Unmounting the children is the point, not just a message laid on top of
            // them: whatever node was selected in the Elements panel goes stale and
            // there is no element tree left to walk. Measured on the built app -- the
            // portal drops to twelve rendered elements, the lock card and nothing else.
            //
            // What it does not do, and cannot: Next's streamed RSC payload sits in
            // inline <script> tags, so the page's text is still recoverable from the
            // source after the lock. One more reason the docstring above calls this a
            // deterrent. It does not claw back what was already read either.
            setLocked(true);
          }
        };

        probe(); // Catch a console that was already open when the page loaded.
        timer = setInterval(probe, PROBE_INTERVAL_MS);
      });

    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, []);

  if (!locked) return <>{children}</>;

  return (
    <ErrorShell
      title="This page is closed"
      actions={
        <button
          type="button"
          onClick={() => window.location.reload()}
          className="rounded-lg bg-brand-600 px-4 py-2 text-sm font-semibold text-white transition-colors hover:bg-brand-700"
        >
          Reload the page
        </button>
      }
    >
      <p>
        Developer tools are open, and this device is not set up for them. Close them and
        reload to carry on — if you need this, ask IT to add your network.
      </p>
    </ErrorShell>
  );
}
