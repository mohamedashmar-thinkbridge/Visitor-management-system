"use client";

import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect } from "react";

import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import { useSession } from "@/lib/use-session";
import { Button, Spinner } from "@/components/ui";

const NAV = [
  { href: "/forms", label: "New visit", adminOnly: false },
  { href: "/submissions", label: "Submissions", adminOnly: false },
  { href: "/admin/forms", label: "Form builder", adminOnly: true },
  { href: "/admin/users", label: "Users", adminOnly: true },
];

export default function AppLayout({ children }: { children: React.ReactNode }) {
  const { user, isLoading, isAdmin } = useSession();
  const router = useRouter();
  const pathname = usePathname();
  const queryClient = useQueryClient();

  // Client-side guard. The API enforces access on every request regardless --
  // this only saves the user from staring at an empty page.
  useEffect(() => {
    if (!isLoading && !user) router.replace("/login");
  }, [isLoading, user, router]);

  async function signOut() {
    await api.logout().catch(() => {});
    queryClient.clear();
    router.replace("/login");
  }

  if (isLoading || !user) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <Spinner label="Checking your session" />
      </div>
    );
  }

  const links = NAV.filter((item) => isAdmin || !item.adminOnly);

  return (
    <div className="min-h-screen">
      <header className="border-b border-line bg-white">
        <div className="mx-auto flex max-w-5xl flex-wrap items-center gap-x-8 gap-y-3 px-6 py-4">
          <Link href="/forms" className="text-lg font-bold text-brand-700">
            Visitor Desk
          </Link>

          <nav className="flex flex-1 flex-wrap gap-1">
            {links.map((item) => {
              const active = pathname === item.href || pathname.startsWith(`${item.href}/`);
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  aria-current={active ? "page" : undefined}
                  className={cn(
                    "rounded-lg px-3 py-2 text-sm font-semibold transition-colors",
                    active ? "bg-brand-50 text-brand-700" : "text-ink-soft hover:bg-lavender",
                  )}
                >
                  {item.label}
                </Link>
              );
            })}
          </nav>

          <div className="flex items-center gap-3">
            <span className="hidden text-sm text-ink-soft sm:inline">
              {user.full_name} · <span className="capitalize">{user.role}</span>
            </span>
            <Button variant="ghost" size="sm" onClick={signOut}>
              Sign out
            </Button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-5xl px-6 py-10">{children}</main>
    </div>
  );
}
