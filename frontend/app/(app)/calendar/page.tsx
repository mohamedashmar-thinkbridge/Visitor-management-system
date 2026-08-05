"use client";

import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { useMemo, useState } from "react";

import { VisitCalendar } from "@/components/visit-calendar";
import { Alert, Button, EmptyState, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import type { CalendarEntry } from "@/lib/types";
import { addDays, cn, isoDateOf, parseUtc, startOfWeek } from "@/lib/utils";
import { useSession } from "@/lib/use-session";

/** Who is coming, and when. Day or week.
 *
 * The API scopes this: a department admin sees their departments, reception sees
 * every door they staff, a super admin sees everything. Nothing here filters --
 * doing it client-side would be theatre. */
export default function CalendarPage() {
  const { user, canApprove } = useSession();
  const [view, setView] = useState<"day" | "week">("week");
  const [anchor, setAnchor] = useState(() => new Date());

  const days = useMemo(() => {
    if (view === "day") return [startOfDay(anchor)];
    const monday = startOfWeek(anchor);
    return Array.from({ length: 7 }, (_, i) => addDays(monday, i));
  }, [view, anchor]);

  const from = isoDateOf(days[0]);
  const to = isoDateOf(days[days.length - 1]);

  const { data, isLoading, error } = useQuery<CalendarEntry[]>({
    queryKey: ["calendar", from, to],
    queryFn: () => api.calendar(from, to),
  });

  // Bucket by local day once, so each column does a map lookup rather than a scan.
  const entriesByDay = useMemo(() => {
    const buckets = new Map<string, CalendarEntry[]>();
    for (const entry of data ?? []) {
      const key = parseUtc(entry.scheduled_at).toDateString();
      buckets.set(key, [...(buckets.get(key) ?? []), entry]);
    }
    return buckets;
  }, [data]);

  const step = view === "day" ? 1 : 7;
  const label =
    view === "day"
      ? days[0].toLocaleDateString(undefined, { dateStyle: "full" })
      : `${days[0].toLocaleDateString(undefined, { day: "numeric", month: "short" })} – ${days[6].toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}`;

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-bold">Calendar</h1>
        <p className="mt-1 text-ink-soft">
          {canApprove && user?.role === "admin"
            ? "Approved visits for your departments."
            : canApprove
              ? "Approved visits across every department."
              : "Approved visits expected at reception."}
        </p>
      </header>

      <div className="flex flex-wrap items-center gap-3">
        <div className="flex items-center gap-1">
          <Button
            variant="outline"
            size="sm"
            aria-label={`Previous ${view}`}
            onClick={() => setAnchor(addDays(anchor, -step))}
          >
            <ChevronLeft className="h-4 w-4" />
          </Button>
          <Button
            variant="outline"
            size="sm"
            aria-label={`Next ${view}`}
            onClick={() => setAnchor(addDays(anchor, step))}
          >
            <ChevronRight className="h-4 w-4" />
          </Button>
          <Button variant="ghost" size="sm" onClick={() => setAnchor(new Date())}>
            Today
          </Button>
        </div>

        <p className="font-semibold text-ink">{label}</p>

        <div
          role="group"
          aria-label="Calendar view"
          className="ml-auto flex rounded-lg border border-line p-0.5"
        >
          {(["day", "week"] as const).map((option) => (
            <button
              key={option}
              type="button"
              aria-pressed={view === option}
              onClick={() => setView(option)}
              className={cn(
                "rounded-md px-4 py-1.5 text-sm font-semibold capitalize",
                view === option ? "bg-brand-50 text-brand-700" : "text-ink-soft hover:bg-lavender",
              )}
            >
              {option}
            </button>
          ))}
        </div>
      </div>

      {error && <Alert>{(error as Error).message}</Alert>}
      {isLoading && <Spinner label="Loading the schedule" />}

      {data && (
        <>
          <VisitCalendar days={days} entriesByDay={entriesByDay} />
          {data.length === 0 && (
            <EmptyState
              title="No approved visits in this range"
              hint="Approve a pending request and it appears here at its booked time."
            />
          )}
        </>
      )}
    </div>
  );
}

function startOfDay(date: Date): Date {
  const d = new Date(date);
  d.setHours(0, 0, 0, 0);
  return d;
}
