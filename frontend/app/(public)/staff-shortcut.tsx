"use client";

import Link from "next/link";

import { useSession } from "@/lib/use-session";

/** Shown only if a staff session already exists.
 *
 * Deliberately a hint, not a redirect: a signed-in receptionist may be showing the
 * portal to somebody at the desk, and bouncing them into the app would make the
 * kiosk unusable. The landing page is for visitors first. */
export function StaffShortcut() {
  const { user, canApprove } = useSession();
  if (!user) return null;
  return (
    <Link
      href={canApprove ? "/submissions" : "/checkin"}
      className="inline-flex items-center gap-2 rounded-lg border border-line px-4 py-2.5 text-sm font-semibold text-ink hover:bg-lavender"
    >
      Signed in as {user.full_name} — open the staff app
    </Link>
  );
}
