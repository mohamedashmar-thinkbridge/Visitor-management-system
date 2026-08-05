import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/** How often the desk re-checks who has run over their allowed time. */
export const OVERDUE_POLL_MS = 60_000;

/** BSON has no timezone, so the API can hand back a UTC timestamp with no `Z`.
 * `new Date()` would read that as local time -- hours out for anyone off UTC.
 * Assume UTC whenever no offset is present. */
export function parseUtc(iso: string): Date {
  return new Date(/(?:Z|[+-]\d{2}:?\d{2})$/.test(iso) ? iso : `${iso}Z`);
}

export function formatDateTime(iso: string): string {
  // Stored UTC, shown in the viewer's zone. Fine for one site; revisit when a
  // second location exists (see the timezone note in the plan).
  return parseUtc(iso).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

export function formatClock(iso: string): string {
  return parseUtc(iso).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

/** "1h 20m", "25m". Sign is the caller's business -- pass the absolute value. */
export function formatMinutes(minutes: number): string {
  const total = Math.abs(Math.round(minutes));
  const hours = Math.floor(total / 60);
  const rest = total % 60;
  if (hours && rest) return `${hours}h ${rest}m`;
  if (hours) return `${hours}h`;
  return `${rest}m`;
}

/** A date-input value (YYYY-MM-DD) read back as a human date, without the
 * timezone shift that parsing it as an instant would cause. */
export function formatDateValue(value: string): string {
  const [year, month, day] = value.split("-").map(Number);
  if (!year || !month || !day) return value;
  return new Date(year, month - 1, day).toLocaleDateString(undefined, {
    weekday: "short",
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

/** A time-input value (HH:MM) as the viewer's locale would write it. */
export function formatTimeValue(value: string): string {
  const [hour, minute] = value.split(":").map(Number);
  if (Number.isNaN(hour) || Number.isNaN(minute)) return value;
  const probe = new Date();
  probe.setHours(hour, minute, 0, 0);
  return probe.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
}

/** Local YYYY-MM-DD for a Date. `toISOString()` cannot be used -- it converts to
 * UTC first and lands on yesterday for anyone west of it. */
export function isoDateOf(date: Date): string {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(
    date.getDate(),
  ).padStart(2, "0")}`;
}

/** Local YYYY-MM-DD, `offsetDays` from today. */
export function isoDate(offsetDays = 0): string {
  const d = new Date();
  d.setDate(d.getDate() + offsetDays);
  return isoDateOf(d);
}

/** The Monday of the week containing `date`, at midnight local. */
export function startOfWeek(date: Date): Date {
  const d = new Date(date);
  d.setHours(0, 0, 0, 0);
  // getDay() is 0 for Sunday, so shift it to the end where a work week expects it.
  d.setDate(d.getDate() - ((d.getDay() + 6) % 7));
  return d;
}

export function addDays(date: Date, days: number): Date {
  const d = new Date(date);
  d.setDate(d.getDate() + days);
  return d;
}

export function isoTime(): string {
  const d = new Date();
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

// --- audit date windows ---

/** YYYY-MM, the value an `<input type="month">` speaks. */
export function isoMonth(date: Date): string {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}`;
}

export type DateRange = { date_from: string; date_to: string };

/** First to last day of a YYYY-MM month. Day 0 of the next month is the last day of
 * this one, which is the only way to get 28/29/30/31 right without a table. */
export function monthRange(month: string): DateRange {
  const [year, index] = month.split("-").map(Number);
  return {
    date_from: isoDateOf(new Date(year, index - 1, 1)),
    date_to: isoDateOf(new Date(year, index, 0)),
  };
}

/** The audit dashboard's window presets. `month` and `custom` carry their own inputs,
 * so they resolve to the current window rather than to a fixed one. */
export const RANGE_PRESETS = {
  this_month: "This month",
  last_month: "Last month",
  last_3_months: "Last 3 months",
  this_year: "This year",
  month: "Pick a month",
  custom: "Custom range",
} as const;

export type RangePreset = keyof typeof RANGE_PRESETS;

/** The window a preset means today. Local dates throughout -- the API compares them
 * against the site's own calendar, not against UTC. */
export function presetRange(preset: RangePreset, month: string, custom: DateRange): DateRange {
  const now = new Date();
  switch (preset) {
    case "this_month":
      return monthRange(isoMonth(now));
    case "last_month":
      return monthRange(isoMonth(new Date(now.getFullYear(), now.getMonth() - 1, 1)));
    case "last_3_months":
      return {
        date_from: isoDateOf(new Date(now.getFullYear(), now.getMonth() - 2, 1)),
        date_to: isoDateOf(now),
      };
    case "this_year":
      return { date_from: isoDateOf(new Date(now.getFullYear(), 0, 1)), date_to: isoDateOf(now) };
    case "month":
      return monthRange(month);
    default:
      return custom;
  }
}

/** A bucket key from the report (`2026-08-04` or `2026-08`) as the window it stands
 * for, so clicking a bar in the trend drills into it. */
export function bucketRange(key: string): DateRange {
  return key.length === 7 ? monthRange(key) : { date_from: key, date_to: key };
}
