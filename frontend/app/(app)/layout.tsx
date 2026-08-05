"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Building2,
  CalendarDays,
  ChartColumn,
  ClipboardList,
  Globe,
  LayoutList,
  LogOut,
  ScanLine,
  Settings,
  SquarePlus,
  Users,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useId, useRef } from "react";

import { api } from "@/lib/api";
import { ROLE_LABELS, type Role, type User, type Visit } from "@/lib/types";
import { OVERDUE_POLL_MS, cn } from "@/lib/utils";
import { useSession } from "@/lib/use-session";
import { Brand } from "@/components/brand";
import { Spinner } from "@/components/ui";

const ALL_ROLES: Role[] = ["receptionist", "admin", "super_admin"];

/** `roles` rather than a boolean flag: with three roles, "adminOnly" stopped being
 * able to express "the desk and the department admins, but not the platform owner
 * only". The API enforces the same thing on every request -- this list only decides
 * what is worth showing. */
type NavItem = {
  href: string;
  label: string;
  short: string;
  icon: typeof SquarePlus;
  roles: Role[];
  /** Earns a slot in the phone's bottom bar. Four fit; the rest live in the
   * account menu, because seven 50px targets in a row is a mis-tap generator. */
  primary?: boolean;
};

const NAV: NavItem[] = [
  { href: "/calendar", label: "Calendar", short: "Calendar", icon: CalendarDays, roles: ALL_ROLES, primary: true },
  { href: "/submissions", label: "Requests", short: "Requests", icon: LayoutList, roles: ALL_ROLES, primary: true },
  { href: "/checkin", label: "Reception desk", short: "Desk", icon: ScanLine, roles: ALL_ROLES, primary: true },
  { href: "/forms", label: "New visit", short: "New", icon: SquarePlus, roles: ALL_ROLES, primary: true },
  // Approvers only, matching /reports/visitors. A receptionist's scope is their own
  // submissions, so the dashboard would count those under a "visitors" heading.
  { href: "/audit", label: "Visitor audit", short: "Audit", icon: ChartColumn, roles: ["admin", "super_admin"] },
  { href: "/admin/departments", label: "Departments", short: "Depts", icon: Building2, roles: ["super_admin"] },
  { href: "/admin/forms", label: "Form builder", short: "Forms", icon: ClipboardList, roles: ["super_admin"] },
  { href: "/admin/users", label: "Users", short: "Users", icon: Users, roles: ["super_admin"] },
  // Notifications and photo retention, which used to be a nav item each. Open to
  // department admins too: they cannot change either policy, but they are the ones
  // who ask why an alert never arrived or where a visitor's photograph went, and
  // the API has always let them read both.
  {
    href: "/settings",
    label: "Settings",
    short: "Settings",
    icon: Settings,
    roles: ["admin", "super_admin"],
  },
];

/** Where the admin-only items start, so the sidebar can rule a line above them. */
const ADMIN_HREF_PREFIX = "/admin";

export default function AppLayout({ children }: { children: React.ReactNode }) {
  const { user, isLoading } = useSession();
  const router = useRouter();
  const pathname = usePathname();
  const queryClient = useQueryClient();

  // Client-side guard. The API enforces access on every request regardless --
  // this only saves the user from staring at an empty page.
  useEffect(() => {
    if (!isLoading && !user) router.replace("/login");
  }, [isLoading, user, router]);

  // The overstay alert follows whoever is signed in around the app, so reception
  // does not have to be sitting on the desk screen to notice.
  const { data: overdue } = useQuery<Visit[]>({
    queryKey: ["overdue"],
    queryFn: api.overdueVisits,
    refetchInterval: OVERDUE_POLL_MS,
    enabled: !!user,
  });
  const overdueCount = overdue?.length ?? 0;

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

  const links = NAV.filter((item) => item.roles.includes(user.role));
  const isActive = (href: string) => pathname === href || pathname.startsWith(`${href}/`);

  const bottomBar = links.filter((item) => item.primary);
  const overflow = links.filter((item) => !item.primary);

  return (
    <div className="min-h-screen md:pl-60">
      {/* Desktop: a fixed sidebar. The inline top nav it replaces wrapped onto two
          rows once a super admin's seven items were in it, which moved the page
          content down and looked broken. A vertical list has room to grow. */}
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-60 flex-col border-r border-line bg-lavender md:flex">
        {/* Stacked, not inline: the wordmark is 148px wide and a 240px sidebar has
            200px of usable width, so logo + divider + "Visitor Desk" on one line
            overflowed past the sidebar's own edge. */}
        <Link href="/calendar" className="block border-b border-line px-5 py-5">
          <Brand subtitle={null} />
          <span className="mt-2 block text-sm font-semibold text-ink">Visitor Desk</span>
        </Link>

        <nav className="flex-1 space-y-1 overflow-y-auto p-3">
          {links.map((item, index) => {
            const Icon = item.icon;
            const startsAdminGroup =
              item.href.startsWith(ADMIN_HREF_PREFIX) &&
              !links[index - 1]?.href.startsWith(ADMIN_HREF_PREFIX);
            return (
              <div key={item.href}>
                {startsAdminGroup && (
                  <p className="px-3 pb-1.5 pt-4 text-xs font-bold uppercase tracking-wider text-ink-soft">
                    Administration
                  </p>
                )}
                <Link
                  href={item.href}
                  aria-current={isActive(item.href) ? "page" : undefined}
                  className={cn(
                    "relative flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-semibold transition-colors",
                    isActive(item.href)
                      ? "bg-white text-brand-700 shadow-sm"
                      : "text-ink-soft hover:bg-white/70 hover:text-ink",
                  )}
                >
                  <Icon className="h-4.5 w-4.5 shrink-0" />
                  <span className="truncate">{item.label}</span>
                  {item.href === "/checkin" && overdueCount > 0 && (
                    <span className="ml-auto inline-flex h-5 min-w-5 items-center justify-center rounded-full bg-amber-500 px-1 text-[11px] font-bold text-white">
                      {overdueCount > 9 ? "9+" : overdueCount}
                    </span>
                  )}
                </Link>
              </div>
            );
          })}
        </nav>

        <div className="border-t border-line p-3">
          <ProfileMenu user={user} overflow={[]} onSignOut={signOut} />
        </div>
      </aside>

      {/* Phones: a slim top bar for identity, the bottom bar for navigation. */}
      <header className="sticky top-0 z-20 border-b border-line bg-white/95 backdrop-blur md:hidden">
        <div className="flex items-center gap-3 px-4 py-3">
          <Link href="/calendar" className="shrink-0">
            <Brand subtitle="Visitor Desk" />
          </Link>
          <div className="ml-auto">
            <ProfileMenu user={user} overflow={overflow} onSignOut={signOut} />
          </div>
        </div>
      </header>

      {overdueCount > 0 && !isActive("/checkin") && (
        <Link
          href="/checkin"
          className="block bg-amber-100 px-4 py-2.5 text-center text-sm font-semibold text-amber-900 hover:bg-amber-200 sm:px-6"
        >
          {overdueCount} visitor{overdueCount > 1 ? "s are" : " is"} past their allowed time — check
          whether they have left
        </Link>
      )}

      {/* max-w-6xl rather than 5xl: the sidebar took 240px off the left, and at 5xl
          the Users table's last column fell into a horizontal scroll while 176px sat
          empty on the right. Page headers cap their own prose at max-w-3xl so the
          extra width goes to tables, not to line length.
          pb-24 on phones so the fixed bottom bar never covers the last control. */}
      <main className="mx-auto w-full max-w-6xl px-4 py-6 pb-24 sm:px-6 sm:py-10 md:pb-10">
        {children}
      </main>

      <nav className="fixed inset-x-0 bottom-0 z-20 border-t border-line bg-white pb-[env(safe-area-inset-bottom)] md:hidden">
        <ul className="flex">
          {bottomBar.map((item) => {
            const Icon = item.icon;
            return (
              <li key={item.href} className="flex-1">
                <Link
                  href={item.href}
                  aria-current={isActive(item.href) ? "page" : undefined}
                  className={cn(
                    "relative flex h-16 flex-col items-center justify-center gap-1 text-[11px] font-semibold",
                    isActive(item.href) ? "text-brand-700" : "text-ink-soft",
                  )}
                >
                  <Icon className="h-5 w-5" />
                  {item.short}
                  {item.href === "/checkin" && overdueCount > 0 && <Pill count={overdueCount} />}
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
    </div>
  );
}

/** Menu width, applied as an inline style rather than a `w-*` class. The open
 * handler needs a width before the popover is displayed, when offsetWidth is still
 * 0, and a rem-based class would not agree with a px constant anyway -- the app
 * runs at a 15px root font size. One number, no drift. */
const MENU_WIDTH = 224;

/** Round avatar in the corner, opening name / role / sign out.
 *
 * Built on the native `popover` attribute rather than a menu component: click
 * outside to dismiss, Esc to close and top-layer stacking all come for free, so
 * there is no open state, no outside-click listener and no z-index argument to
 * lose. Only the position needs code -- a top-layer element ignores its
 * ancestors, and CSS anchor positioning is still Chrome-only. */
function ProfileMenu({
  user,
  overflow,
  onSignOut,
}: {
  user: User;
  /** Nav items with no room in the phone's bottom bar. Empty in the sidebar, where
   * every item is already visible. */
  overflow: NavItem[];
  onSignOut: () => void;
}) {
  const buttonRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  // This component renders twice -- once in the sidebar, once in the phone header --
  // and `popoverTarget` resolves by id. A hardcoded id would make both triggers open
  // whichever popover the browser found first.
  const menuId = useId();

  const initials = user.full_name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase())
    .join("");

  /** Align to the avatar, clamped so the menu never leaves the viewport.
   *
   * A top-layer element ignores its ancestors, so this is by hand. It flips above
   * the avatar when there is no room below — which is always the case for the
   * sidebar's footer, where the trigger sits at the bottom of the screen. */
  function place() {
    const anchor = buttonRef.current?.getBoundingClientRect();
    const menu = menuRef.current;
    if (!anchor || !menu) return;
    const height = menu.offsetHeight || 240;
    const below = anchor.bottom + 8;
    menu.style.top =
      below + height <= window.innerHeight - 8
        ? `${below}px`
        : `${Math.max(8, anchor.top - height - 8)}px`;
    menu.style.left = `${Math.max(
      8,
      Math.min(anchor.right - MENU_WIDTH, window.innerWidth - MENU_WIDTH - 8),
    )}px`;
  }

  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        popoverTarget={menuId}
        aria-label={`${user.full_name}, ${ROLE_LABELS[user.role]} — account menu`}
        className="flex w-full items-center gap-3 rounded-lg p-1.5 text-left transition-colors hover:bg-white/70 md:p-2"
      >
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-brand-100 text-sm font-bold text-brand-700">
          {initials || "?"}
        </span>
        {/* Name and role only where there is room for them: the sidebar. */}
        <span className="hidden min-w-0 flex-1 md:block">
          <span className="block truncate text-sm font-semibold text-ink">{user.full_name}</span>
          <span className="block truncate text-xs text-ink-soft">{ROLE_LABELS[user.role]}</span>
        </span>
      </button>

      <div
        ref={menuRef}
        id={menuId}
        popover="auto"
        onBeforeToggle={(event) => event.newState === "open" && place()}
        style={{ width: MENU_WIDTH }}
        className="fixed inset-auto m-0 rounded-xl border border-line bg-white p-2 text-left shadow-lg"
      >
        <div className="border-b border-line px-3 pb-3 pt-2">
          <p className="truncate font-semibold text-ink" title={user.full_name}>
            {user.full_name}
          </p>
          <p className="truncate text-sm text-ink-soft" title={user.email}>
            {user.email}
          </p>
          <span className="mt-2 inline-flex items-center rounded-full bg-brand-50 px-2.5 py-1 text-xs font-semibold text-brand-700">
            {ROLE_LABELS[user.role]}
          </span>
        </div>

        {overflow.length > 0 && (
          <div className="border-b border-line py-1">
            {overflow.map((item) => {
              const Icon = item.icon;
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className="flex w-full items-center gap-2 rounded-lg px-3 py-2.5 text-sm font-semibold text-ink-soft hover:bg-lavender hover:text-ink"
                >
                  <Icon className="h-4 w-4" />
                  {item.label}
                </Link>
              );
            })}
          </div>
        )}

        {/* Globe, not Building2 -- that one already means "Departments" two rows up. */}
        <Link
          href="/"
          className="mt-1 flex w-full items-center gap-2 rounded-lg px-3 py-2.5 text-left text-sm font-semibold text-ink-soft hover:bg-lavender hover:text-ink"
        >
          <Globe className="h-4 w-4" />
          Visitor portal
        </Link>

        <button
          type="button"
          onClick={onSignOut}
          className="mt-1 flex w-full items-center gap-2 rounded-lg px-3 py-2.5 text-left text-sm font-semibold text-ink-soft hover:bg-lavender hover:text-ink"
        >
          <LogOut className="h-4 w-4" />
          Sign out
        </button>
      </div>
    </>
  );
}

function Pill({ count }: { count: number }) {
  return (
    <span
      className="absolute -top-1 right-0 inline-flex h-5 min-w-5 items-center justify-center rounded-full bg-amber-500 px-1 text-[11px] font-bold text-white md:-right-1"
      aria-label={`${count} overdue`}
    >
      {count > 9 ? "9+" : count}
    </span>
  );
}
