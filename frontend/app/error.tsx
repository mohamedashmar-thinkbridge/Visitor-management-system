"use client";

import { useEffect } from "react";

import { ErrorShell, HomeLink, StaffLink } from "@/components/error-shell";

/** Anything that throws while rendering, outside the signed-in shell.
 *
 * The prop is `retry`, not `reset`: Next stabilised the rename in 16.3.0 and this app is
 * on 16.3.1. `reset` still exists and only re-renders the children -- `retry` re-runs the
 * data fetching too, which is what somebody pressing a button labelled "Try again" means.
 *
 * `error.message` is deliberately not shown. In a production build it is a serialised
 * string that may carry internals, and there is nothing in it a visitor could act on. The
 * `digest` is shown instead: it is the handle that matches this screen to a line in the
 * server log, which is the useful thing to be able to quote.
 */
export default function ErrorPage({
  error,
  retry,
}: {
  error: Error & { digest?: string };
  retry: () => void;
}) {
  useEffect(() => {
    // The browser console is the only sink this app has. Kept because "it just showed an
    // error page" with nothing recorded anywhere is the report that cannot be actioned.
    console.error(error);
  }, [error]);

  return (
    <ErrorShell
      title="Something went wrong at our end"
      actions={
        <>
          <button
            type="button"
            onClick={() => retry()}
            className="rounded-lg bg-brand-600 px-4 py-2 text-sm font-semibold text-white transition-colors hover:bg-brand-700"
          >
            Try again
          </button>
          <HomeLink />
          <StaffLink />
        </>
      }
    >
      <p>
        This is not something you did. Try again in a moment — if it keeps happening, tell
        reception and quote the reference below.
      </p>
      {error.digest && (
        <p className="mt-3 font-mono text-xs text-ink-soft">Reference: {error.digest}</p>
      )}
    </ErrorShell>
  );
}
