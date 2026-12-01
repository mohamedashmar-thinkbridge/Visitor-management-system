"use client";

import { useQuery } from "@tanstack/react-query";

import { absoluteUrl, api } from "@/lib/api";
import type { Visit, VisitState } from "@/lib/types";
import { cn, formatClock, formatMinutes } from "@/lib/utils";

const STATE_COPY: Record<VisitState, { label: string; tone: string; hint: string }> = {
  not_approved: {
    label: "Not approved",
    tone: "bg-rose-50 text-rose-700",
    hint: "Do not admit. This visit has not been approved by an administrator.",
  },
  not_checked_in: {
    // Short enough for the desk's compact rows, where a chip shares one line with a
    // name and two buttons. The card below it carries the longer explanation.
    label: "Not in yet",
    tone: "bg-emerald-50 text-emerald-700",
    hint: "Badge is genuine and approved. Check the photo against the visitor, then check them in.",
  },
  on_site: {
    label: "On site",
    tone: "bg-brand-50 text-brand-700",
    hint: "Already checked in.",
  },
  overdue: {
    label: "Overdue",
    tone: "bg-amber-50 text-amber-700",
    hint: "Past the allowed time. Confirm whether they have left, or extend the stay.",
  },
  checked_out: {
    label: "Checked out",
    tone: "bg-slate-100 text-slate-600",
    hint: "This visit is closed. A badge cannot be reused.",
  },
};

/** The state pill on its own, for the desk's compact Today rows. Exported from here
 * rather than re-declared there: three copies of the same five labels is how "On site"
 * ends up meaning different things on two screens. */
export function VisitStateChip({ state }: { state: VisitState }) {
  const copy = STATE_COPY[state];
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center rounded-full px-2.5 py-1 text-xs font-semibold",
        copy.tone,
      )}
    >
      {copy.label}
    </span>
  );
}

/** The card reception reads while the visitor is standing there: is this badge
 * real, is it this person, and what does the desk do next. */
export function VisitCard({ visit, compact }: { visit: Visit; compact?: boolean }) {
  const copy = STATE_COPY[visit.visit_state];

  return (
    <div className="flex flex-col gap-4 sm:flex-row">
      <VisitPhoto path={visit.photo_path} compact={compact} />

      <div className="min-w-0 flex-1 space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <h3
            className={cn("font-bold text-ink", compact ? "text-lg" : "text-xl sm:text-2xl")}
            title={visit.visitor_name}
          >
            {visit.visitor_name}
          </h3>
          <span
            className={cn(
              "inline-flex items-center rounded-full px-2.5 py-1 text-xs font-semibold",
              copy.tone,
            )}
          >
            {copy.label}
          </span>
        </div>

        <dl className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
          <Row label="Form" value={visit.template_name} />
          {visit.contact && <Row label="Contact" value={visit.contact} />}
          {visit.host && <Row label="Host" value={visit.host} />}
          {/* Who to ring when this visitor is overdue and the host is not at their
              desk. The single most useful thing on an overstay alert. */}
          {visit.department_name && <Row label="Department" value={visit.department_name} />}
          {visit.checked_in_at && (
            <Row label="Checked in" value={formatClock(visit.checked_in_at)} />
          )}
          {visit.checked_out_at && (
            <Row label="Checked out" value={formatClock(visit.checked_out_at)} />
          )}
          {visit.due_at && !visit.checked_out_at && (
            <Row
              label="Due out"
              value={
                <span
                  className={
                    visit.visit_state === "overdue" ? "font-semibold text-amber-700" : undefined
                  }
                >
                  {formatClock(visit.due_at)}
                  {visit.minutes_remaining != null && (
                    <>
                      {" · "}
                      {visit.minutes_remaining < 0
                        ? `${formatMinutes(visit.minutes_remaining)} over`
                        : `${formatMinutes(visit.minutes_remaining)} left`}
                    </>
                  )}
                </span>
              }
            />
          )}
          {!visit.checked_in_at && visit.allowed_minutes && (
            <Row label="Allowed" value={`${formatMinutes(visit.allowed_minutes)} on site`} />
          )}
        </dl>

        {!compact && <p className="text-sm text-ink-soft">{copy.hint}</p>}
      </div>
    </div>
  );
}

function Row({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="flex gap-2">
      <dt className="shrink-0 text-ink-soft">{label}</dt>
      <dd className="min-w-0 truncate text-ink">{value}</dd>
    </div>
  );
}

/** Stored photos are private; a short-lived signed URL is fetched to show one. */
function VisitPhoto({ path, compact }: { path: string | null; compact?: boolean }) {
  const size = compact ? "h-20 w-16" : "h-40 w-32 sm:h-48 sm:w-36";
  const { data } = useQuery({
    queryKey: ["file-url", path],
    queryFn: () => api.fileUrl(path!),
    enabled: !!path,
    staleTime: 4 * 60_000, // below the 5-minute signed-URL lifetime (SAS_TTL_MINUTES)
  });

  if (!path)
    return (
      <div
        className={cn(
          size,
          "flex shrink-0 items-center justify-center rounded-lg bg-lavender text-center text-xs text-ink-soft",
        )}
      >
        No photo
      </div>
    );
  if (!data) return <div className={cn(size, "shrink-0 animate-pulse rounded-lg bg-lavender-200")} />;
  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={absoluteUrl(data.url)}
      alt="Visitor photo on the badge"
      className={cn(size, "shrink-0 rounded-lg border border-line object-cover")}
    />
  );
}
