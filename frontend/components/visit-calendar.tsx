"use client";

import Link from "next/link";

import type { CalendarEntry, VisitState } from "@/lib/types";
import { formatClock, parseUtc } from "@/lib/utils";

/** Read-only schedule of approved visits, laid out against a time axis.
 *
 * Built from CSS grid and two absolute offsets rather than a calendar library:
 * everything here is "put a box at this minute, this tall", which is arithmetic,
 * and a dependency would bring a month view, recurrence and drag-to-create that
 * nobody asked for.
 *
 * ponytail: the day window is fixed at 07:00-20:00. Visits outside it clamp to the
 * edge rather than scroll -- widen START/END if a site runs night shifts. */
const START_HOUR = 7;
const END_HOUR = 20;
const PX_PER_MIN = 1.1;
const DEFAULT_MINUTES = 60;

export const GRID_HEIGHT = (END_HOUR - START_HOUR) * 60 * PX_PER_MIN;

const STATE_STYLES: Record<VisitState, string> = {
  not_checked_in: "bg-brand-100 text-brand-700 border-l-4 border-brand-500",
  on_site: "bg-emerald-100 text-emerald-800 border-l-4 border-emerald-600",
  overdue: "bg-amber-100 text-amber-900 border-l-4 border-amber-500",
  checked_out: "bg-lavender text-ink-soft border-l-4 border-line",
  not_approved: "bg-lavender text-ink-soft border-l-4 border-line",
};

const STATE_LABELS: Record<VisitState, string> = {
  not_checked_in: "Expected",
  on_site: "On site",
  overdue: "Overstaying",
  checked_out: "Left",
  not_approved: "Not approved",
};

/** Vertical placement of one visit, in px from the top of the grid.
 *
 * Exported and pure so the arithmetic can be checked without a browser -- see the
 * self-check at the bottom of this file. */
export function blockStyle(
  scheduledAt: string,
  minutes: number | null,
): { top: number; height: number } {
  const at = parseUtc(scheduledAt);
  const minuteOfDay = at.getHours() * 60 + at.getMinutes();
  const offset = minuteOfDay - START_HOUR * 60;
  const span = minutes ?? DEFAULT_MINUTES;

  // Clamp into the window instead of letting a 06:00 visit render above the grid
  // where nobody can see it.
  const top = Math.max(0, Math.min(offset, (END_HOUR - START_HOUR) * 60 - 30)) * PX_PER_MIN;
  const height = Math.max(28, Math.min(span, (END_HOUR - START_HOUR) * 60) * PX_PER_MIN);
  return { top, height: Math.min(height, GRID_HEIGHT - top) };
}

/** Side-by-side columns for visits whose blocks would sit on top of each other.
 *
 * Returns, per entry, which column it takes and how many columns that day needs.
 * A greedy sweep in start order: reuse the first column whose last block has
 * already ended. Good enough for a reception desk; it is not a general interval
 * graph colouring and does not try to be. */
export function overlapColumns(
  entries: CalendarEntry[],
): Array<{ entry: CalendarEntry; column: number; columns: number }> {
  const placed = entries
    .map((entry) => ({ entry, ...blockStyle(entry.scheduled_at, entry.allowed_minutes) }))
    .sort((a, b) => a.top - b.top);

  const columnEnds: number[] = [];
  const assigned = placed.map((item) => {
    let column = columnEnds.findIndex((end) => end <= item.top);
    if (column === -1) {
      column = columnEnds.length;
    }
    columnEnds[column] = item.top + item.height;
    return { ...item, column };
  });

  const columns = Math.max(1, columnEnds.length);
  return assigned.map(({ entry, column }) => ({ entry, column, columns }));
}

export function VisitCalendar({
  days,
  entriesByDay,
}: {
  days: Date[];
  entriesByDay: Map<string, CalendarEntry[]>;
}) {
  const hours = Array.from({ length: END_HOUR - START_HOUR + 1 }, (_, i) => START_HOUR + i);
  const today = new Date().toDateString();

  return (
    <div className="overflow-x-auto rounded-xl border border-line">
      <div
        className="grid min-w-[44rem]"
        style={{ gridTemplateColumns: `4rem repeat(${days.length}, minmax(0, 1fr))` }}
      >
        {/* Day headers */}
        <div className="sticky left-0 z-10 border-b border-line bg-white" />
        {days.map((day) => (
          <div
            key={day.toISOString()}
            className={`border-b border-l border-line px-3 py-2.5 text-center ${
              day.toDateString() === today ? "bg-brand-50" : "bg-white"
            }`}
          >
            <p className="text-xs font-semibold uppercase tracking-wide text-ink-soft">
              {day.toLocaleDateString(undefined, { weekday: "short" })}
            </p>
            <p className="text-lg font-bold text-ink">{day.getDate()}</p>
          </div>
        ))}

        {/* Hour gutter. One row per hour, so the labels line up with the rules the
            columns draw at the same interval. */}
        <div className="sticky left-0 z-10 bg-white">
          {hours.map((hour) => (
            <div
              key={hour}
              style={{ height: 60 * PX_PER_MIN }}
              className="relative border-r border-line pr-2 text-right"
            >
              <span className="absolute -top-2 right-2 text-xs font-semibold text-ink-soft">
                {String(hour).padStart(2, "0")}:00
              </span>
            </div>
          ))}
        </div>

        {days.map((day) => {
          const entries = entriesByDay.get(day.toDateString()) ?? [];
          return (
            <div
              key={day.toISOString()}
              className="relative border-l border-line"
              style={{ height: GRID_HEIGHT }}
            >
              {hours.slice(1).map((hour) => (
                <div
                  key={hour}
                  className="absolute inset-x-0 border-t border-line/60"
                  style={{ top: (hour - START_HOUR) * 60 * PX_PER_MIN }}
                />
              ))}

              {overlapColumns(entries).map(({ entry, column, columns }) => {
                const { top, height } = blockStyle(entry.scheduled_at, entry.allowed_minutes);
                return (
                  <Link
                    key={entry.id}
                    href={`/submissions/${entry.id}`}
                    title={`${entry.visitor_name} · ${formatClock(entry.scheduled_at)} · ${
                      STATE_LABELS[entry.visit_state]
                    }`}
                    style={{
                      top,
                      height,
                      left: `calc(${(column / columns) * 100}% + 2px)`,
                      width: `calc(${100 / columns}% - 4px)`,
                    }}
                    className={`absolute overflow-hidden rounded-md px-2 py-1 text-xs leading-tight ${
                      STATE_STYLES[entry.visit_state]
                    }`}
                  >
                    <span className="block truncate font-bold">{entry.visitor_name}</span>
                    <span className="block truncate opacity-80">
                      {formatClock(entry.scheduled_at)}
                      {entry.department_name ? ` · ${entry.department_name}` : ""}
                    </span>
                    {height > 56 && (
                      <span className="block truncate opacity-80">
                        {entry.host ?? entry.requested_approver_name ?? ""}
                      </span>
                    )}
                  </Link>
                );
              })}
            </div>
          );
        })}
      </div>

      <div className="flex flex-wrap gap-4 border-t border-line px-4 py-3">
        {(Object.keys(STATE_LABELS) as VisitState[])
          .filter((state) => state !== "not_approved")
          .map((state) => (
            <span key={state} className="flex items-center gap-2 text-xs font-semibold text-ink-soft">
              <span className={`h-3 w-3 rounded-sm ${STATE_STYLES[state].split(" ")[0]}`} />
              {STATE_LABELS[state]}
            </span>
          ))}
      </div>
    </div>
  );
}

// One runnable check on the only real logic in this file: the two pure functions.
// Dev-only, so it costs nothing in a production bundle, and it fails loudly in the
// console the moment the arithmetic or the overlap sweep breaks.
if (process.env.NODE_ENV !== "production" && typeof window !== "undefined") {
  const at = (hhmm: string) => {
    const [h, m] = hhmm.split(":").map(Number);
    const d = new Date();
    d.setHours(h, m, 0, 0);
    return d.toISOString();
  };
  const check = (label: string, ok: boolean) => {
    if (!ok) console.error(`visit-calendar self-check failed: ${label}`);
  };

  check("07:00 sits at the top", blockStyle(at("07:00"), 60).top === 0);
  check("09:00 is two hours down", blockStyle(at("09:00"), 60).top === 120 * PX_PER_MIN);
  check("a 60min visit is 60min tall", blockStyle(at("09:00"), 60).height === 60 * PX_PER_MIN);
  check("a null duration falls back", blockStyle(at("09:00"), null).height === 60 * PX_PER_MIN);
  check("a 06:00 visit clamps into view", blockStyle(at("06:00"), 60).top === 0);
  check(
    "a block never runs past the grid",
    blockStyle(at("19:30"), 600).top + blockStyle(at("19:30"), 600).height <= GRID_HEIGHT,
  );

  const entry = (id: string, hhmm: string, minutes: number) =>
    ({ id, scheduled_at: at(hhmm), allowed_minutes: minutes }) as CalendarEntry;
  check(
    "back-to-back visits share one column",
    overlapColumns([entry("a", "09:00", 60), entry("b", "10:00", 60)]).every(
      (p) => p.columns === 1,
    ),
  );
  check(
    "overlapping visits split the width",
    overlapColumns([entry("a", "09:00", 60), entry("b", "09:30", 60)])[1]?.column === 1,
  );
}
