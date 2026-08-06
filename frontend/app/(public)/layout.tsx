import Link from "next/link";

import { Brand } from "@/components/brand";

/** Shell for everything a visitor sees. Its own route group because it must NOT
 * inherit the authenticated layout -- no session check, no nav, no overstay
 * banner. Navy and orange rather than the app's purple: this surface belongs to
 * the company, the one behind the login belongs to the platform. */
export default function PublicLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex min-h-screen flex-col bg-white">
      <header className="bg-navy">
        {/* The lockup plus "Staff login" overran a 360px phone by about nine pixels,
            which wrapped the link onto two lines and dropped "login" through the
            wordmark. Tightening the gap and the link's own padding below sm buys back
            more than that; nowrap makes sure the link is never the thing that gives. */}
        <div className="mx-auto flex max-w-5xl items-center gap-2 px-5 py-4 sm:gap-4 sm:px-8">
          <Link href="/" className="rounded-sm">
            <Brand subtitle="Visitors" tone="dark" />
          </Link>
          <Link
            href="/login"
            className="ml-auto shrink-0 whitespace-nowrap rounded-lg px-2 py-2 text-sm font-semibold text-white/80 transition-colors hover:bg-white/10 hover:text-white sm:px-3"
          >
            Staff login
          </Link>
        </div>
      </header>

      <main className="flex-1">{children}</main>

      <footer className="border-t border-line bg-lavender">
        <div className="mx-auto max-w-5xl px-5 py-8 text-sm text-ink-soft sm:px-8">
          <p className="font-semibold text-ink">thinkbridge visitor desk</p>
          <p className="mt-1 max-w-xl">
            Requests are reviewed by your host&apos;s department. Your details are held only for
            the visit and the security record that goes with it.
          </p>
        </div>
      </footer>
    </div>
  );
}
