import Link from "next/link";

import { Brand } from "@/components/brand";

/** The frame every error page shares: centred card, company lockup, one clear sentence,
 * and a way back.
 *
 * Its own component rather than four copies, because there are four of these files by
 * Next's own conventions (not-found, error, global-error, and the one inside the app
 * shell) and they differ only in what they say. What it deliberately does not do is take
 * a `tone`: a stranger who typed a URL that does not exist and a visitor whose page
 * crashed both get the public surface, because neither is known to be signed in.
 *
 * No "use client" -- nothing here has state, so it composes into a server component
 * (not-found.tsx) and a client one (error.tsx) alike.
 */
export function ErrorShell({
  code,
  title,
  children,
  actions,
}: {
  /** The big number. Omitted where there is no meaningful status to show. */
  code?: string;
  title: string;
  children: React.ReactNode;
  actions?: React.ReactNode;
}) {
  return (
    <main className="flex min-h-screen flex-col items-center justify-center bg-lavender px-5 py-16">
      <div className="w-full max-w-lg rounded-xl border border-line bg-white p-8 text-center sm:p-10">
        <Link href="/" className="inline-block rounded-sm">
          <Brand subtitle={null} />
        </Link>

        {code && (
          <p className="mt-8 text-5xl font-bold tracking-tight text-brand-600">{code}</p>
        )}

        <h1 className="mt-3 text-xl font-bold text-ink">{title}</h1>
        <div className="mt-2 text-sm text-ink-soft">{children}</div>

        <div className="mt-8 flex flex-wrap items-center justify-center gap-3">
          {actions ?? <HomeLink />}
        </div>
      </div>
    </main>
  );
}

/** The default way out. A visitor wants the portal and staff want the desk; both live
 * behind "/", which redirects a signed-in session onward. */
export function HomeLink() {
  return (
    <Link
      href="/"
      className="rounded-lg bg-brand-600 px-4 py-2 text-sm font-semibold text-white transition-colors hover:bg-brand-700"
    >
      Back to the visitor portal
    </Link>
  );
}

export function StaffLink() {
  return (
    <Link
      href="/login"
      className="rounded-lg border border-line px-4 py-2 text-sm font-semibold text-ink transition-colors hover:bg-lavender"
    >
      Staff login
    </Link>
  );
}
