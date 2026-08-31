"use client";

import Link from "next/link";
import { useEffect } from "react";

import { Alert, Button, Card } from "@/components/ui";

/** A page inside the signed-in shell threw.
 *
 * Separate from app/error.tsx, and worth the second file: this one renders inside
 * (app)/layout.tsx's <main>, so the sidebar, the mobile bar and the session stay put and
 * whoever hit it can click somewhere else. The root boundary would replace all of that
 * with a centred card, which is the right answer for a stranger on the portal and the
 * wrong one for a receptionist who was mid-task.
 *
 * `retry`, not `reset` -- see app/error.tsx. The commonest cause here is the API being
 * unreachable, which retry actually fixes once it is back.
 */
export default function AppError({
  error,
  retry,
}: {
  error: Error & { digest?: string };
  retry: () => void;
}) {
  useEffect(() => {
    console.error(error);
  }, [error]);

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-bold">This screen could not load</h1>
        <p className="mt-1 max-w-3xl text-ink-soft">
          Nothing has been lost — visits, requests and photographs are all still on file.
        </p>
      </header>

      <Card className="space-y-5">
        <Alert>
          The app could not finish loading this page. If the rest of the app is also failing,
          the API is most likely unreachable from here.
        </Alert>

        {error.digest && (
          <p className="font-mono text-xs text-ink-soft">Reference: {error.digest}</p>
        )}

        <div className="flex flex-wrap items-center gap-3 border-t border-line pt-5">
          <Button type="button" onClick={() => retry()}>
            Try again
          </Button>
          <Link
            href="/calendar"
            className="text-sm font-semibold text-brand-600 hover:underline"
          >
            Go to today&apos;s visits
          </Link>
        </div>
      </Card>
    </div>
  );
}
