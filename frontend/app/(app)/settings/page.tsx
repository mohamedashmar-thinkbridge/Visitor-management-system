"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Alert, Button, Card, Input, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import type { NotificationSettings, PhotoPolicy, SiteSettings } from "@/lib/types";
import { useSession } from "@/lib/use-session";
import { formatDateTime } from "@/lib/utils";

/** Everything a super admin owns that is not a person, a department or a form.
 *
 * Three sections, in the order somebody thinks about them: how the site runs, who gets
 * told, and how long photographs are kept. They used to be two sections of dense prose
 * with no way to change the site's clock at all -- that lived in the deployment's
 * environment variables, which made "we close at six now" a redeploy.
 *
 * Both roles read; only a super admin writes, which is what the API has always
 * enforced. Rather than hide the controls from a department admin, they are shown
 * disabled: "you cannot change this" is more use than an empty page, and the answer
 * they came for is the current value.
 *
 * ponytail: one route, three sections, no tabs. A tab bar is state to hold and a URL to
 * keep in sync, and it hides two thirds of the answer from someone who came to compare. */
export default function SettingsPage() {
  const { user } = useSession();
  const canEdit = user?.role === "super_admin";

  return (
    <div className="space-y-10">
      <header>
        <h1 className="text-2xl font-bold">Settings</h1>
        <p className="mt-1 max-w-3xl text-ink-soft">
          Platform-wide policy. Changes take effect immediately — nothing here needs a
          redeploy, and every change is recorded with who made it.
        </p>
      </header>

      {!canEdit && (
        <Alert tone="info">
          Read-only for you. Only a super admin can change platform policy — ask yours if
          something below is wrong.
        </Alert>
      )}

      <SiteSection canEdit={canEdit} />
      <EmailSection canEdit={canEdit} />
      <PhotoSection canEdit={canEdit} />
    </div>
  );
}

/** One heading, one sentence, then the controls. The same shape three times so the page
 * reads as one screen rather than three screens stacked. */
function Section({
  title,
  blurb,
  children,
}: {
  title: string;
  blurb: string;
  children: React.ReactNode;
}) {
  return (
    <section className="space-y-4">
      <div>
        <h2 className="text-lg font-bold">{title}</h2>
        <p className="mt-1 max-w-3xl text-sm text-ink-soft">{blurb}</p>
      </div>
      {children}
    </section>
  );
}

/** Who last touched a policy row. Absent until somebody saves for the first time, when
 * the values are still the ones the deployment started with. */
function LastChanged({ by, at }: { by: string | null; at: string }) {
  if (!by) return null;
  return (
    <p className="text-sm text-ink-soft">
      Last changed by {by} on {formatDateTime(at)}.
    </p>
  );
}

// --- 1. Site -----------------------------------------------------------------------

/** A few zones offered as a combobox, rather than the 400-odd the IANA database has.
 * `list` on a plain input keeps typing a zone that is not here perfectly possible --
 * the server accepts any name it can resolve and rejects the rest with a message. */
const COMMON_ZONES = [
  "Asia/Kolkata",
  "Asia/Dubai",
  "Asia/Singapore",
  "Europe/London",
  "Europe/Berlin",
  "America/New_York",
  "America/Chicago",
  "America/Los_Angeles",
  "Australia/Sydney",
  "UTC",
];

/** The clock in a zone, right now, or null if the browser cannot resolve the name.
 *
 * This is the whole reason the field is not just a text box: "Asia/Kolkata" means
 * nothing to most people, and "it is 14:32 there" means everything. It also catches a
 * typo before the save does. */
function clockIn(zone: string): string | null {
  try {
    return new Date().toLocaleTimeString([], {
      timeZone: zone.trim(),
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return null;
  }
}

/** Minutes, said the way a person would say them. 90 -> "1h 30m". */
function humanMinutes(minutes: number): string {
  if (!Number.isFinite(minutes) || minutes <= 0) return "";
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  if (!hours) return `${rest} minutes`;
  return rest ? `${hours}h ${rest}m` : `${hours} hour${hours === 1 ? "" : "s"}`;
}

function SiteSection({ canEdit }: { canEdit: boolean }) {
  const { data, isLoading, error } = useQuery<SiteSettings>({
    queryKey: ["site-settings"],
    queryFn: api.siteSettings,
  });

  return (
    <Section
      title="Site"
      blurb="What this building is called, what clock it runs on, and how long a visit or a
        staff session lasts."
    >
      {error && <Alert>{(error as Error).message}</Alert>}
      {isLoading && <Spinner label="Loading site settings" />}
      {/* Keyed on the save timestamp so the form remounts on a confirmed change, which
          resets every input from the server's copy. The alternative is an effect that
          setStates on each response, and that cascades a render per keystroke round-trip. */}
      {data && <SiteForm key={data.updated_at} data={data} canEdit={canEdit} />}
    </Section>
  );
}

/** One form, one Save.
 *
 * Deliberately not a save button per field. These seven values are read together --
 * closing time only makes sense next to the timezone it is on, and the default visit
 * length only next to the maximum -- and seven separate saves is seven chances to leave
 * the set half-changed. */
function SiteForm({ data, canEdit }: { data: SiteSettings; canEdit: boolean }) {
  const queryClient = useQueryClient();
  const [failure, setFailure] = useState<string | null>(null);
  const [form, setForm] = useState({
    org_name: data.org_name,
    site_timezone: data.site_timezone,
    site_close_time: data.site_close_time,
    default_visit_minutes: String(data.default_visit_minutes),
    max_visit_minutes: String(data.max_visit_minutes),
    max_upload_mb: String(data.max_upload_mb),
    session_hours: String(data.session_hours),
  });

  const save = useMutation({
    mutationFn: (changes: Partial<SiteSettings>) => api.updateSiteSettings(changes),
    onSuccess: (fresh) => {
      setFailure(null);
      queryClient.setQueryData(["site-settings"], fresh);
    },
    onError: (saveError) =>
      setFailure(saveError instanceof Error ? saveError.message : "Could not save"),
  });

  const numbers = {
    default_visit_minutes: Number(form.default_visit_minutes),
    max_visit_minutes: Number(form.max_visit_minutes),
    max_upload_mb: Number(form.max_upload_mb),
    session_hours: Number(form.session_hours),
  };
  const zoneClock = clockIn(form.site_timezone);

  /** The first thing wrong with the form, or null. One message at a time: a list of
   * seven validation errors is a wall, and only the first one is being fixed anyway.
   * The server checks all of this again — this is here to answer before the round trip. */
  const problem = ((): string | null => {
    if (!form.org_name.trim()) return "The organisation name cannot be empty.";
    if (!zoneClock) return `"${form.site_timezone}" is not a timezone this browser knows.`;
    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(form.site_close_time))
      return "Closing time must be a time of day, such as 19:00.";
    for (const [key, value, low, high] of [
      ["Default visit length", numbers.default_visit_minutes, data.min_visit_minutes, data.max_visit_minutes_ceiling],
      ["Maximum visit length", numbers.max_visit_minutes, data.min_visit_minutes, data.max_visit_minutes_ceiling],
      ["Attachment size limit", numbers.max_upload_mb, data.min_upload_mb, data.max_upload_mb_ceiling],
      ["Sign-in length", numbers.session_hours, data.min_session_hours, data.max_session_hours],
    ] as const) {
      if (!Number.isInteger(value) || value < low || value > high)
        return `${key} must be a whole number between ${low} and ${high}.`;
    }
    if (numbers.default_visit_minutes > numbers.max_visit_minutes)
      return "The default visit length cannot be longer than the maximum. Raise the maximum first.";
    return null;
  })();

  /** Only what actually moved, so the audit log records a change rather than a restatement
   * of every field on the screen. */
  const changes: Partial<SiteSettings> = {};
  if (form.org_name.trim() !== data.org_name) changes.org_name = form.org_name.trim();
  if (form.site_timezone.trim() !== data.site_timezone)
    changes.site_timezone = form.site_timezone.trim();
  if (form.site_close_time !== data.site_close_time)
    changes.site_close_time = form.site_close_time;
  for (const key of [
    "default_visit_minutes",
    "max_visit_minutes",
    "max_upload_mb",
    "session_hours",
  ] as const) {
    if (numbers[key] !== data[key]) changes[key] = numbers[key];
  }
  const dirty = Object.keys(changes).length > 0;

  const set = (key: keyof typeof form) => (value: string) =>
    setForm((current) => ({ ...current, [key]: value }));

  return (
    <Card className="space-y-6">
      <Field
        label="Organisation name"
        hint="Printed across the top of every visitor badge."
      >
        <Input
          className="sm:max-w-sm"
          value={form.org_name}
          maxLength={80}
          disabled={!canEdit || save.isPending}
          onChange={(event) => set("org_name")(event.target.value)}
        />
      </Field>

      <Field
        label="Timezone"
        hint={
          zoneClock
            ? `It is ${zoneClock} there now. Visitors type local times on the request form; this is what turns them into the instants the calendar sorts by.`
            : "An IANA name, such as Asia/Kolkata."
        }
      >
        <Input
          list="site-zones"
          className="sm:max-w-sm"
          value={form.site_timezone}
          disabled={!canEdit || save.isPending}
          onChange={(event) => set("site_timezone")(event.target.value)}
        />
        <datalist id="site-zones">
          {COMMON_ZONES.map((zone) => (
            <option key={zone} value={zone} />
          ))}
        </datalist>
      </Field>

      <Field
        label="Closing time"
        hint="Anyone still checked in past this is stamped out automatically, and a
          come-and-go badge is valid until it rather than for a set number of minutes."
      >
        {/* Native time input: it gives the 24-hour "HH:MM" the API wants, a picker on
            phones, and the user's own 12/24-hour preference for free. */}
        <input
          type="time"
          value={form.site_close_time}
          disabled={!canEdit || save.isPending}
          className="h-11 rounded-lg border border-line px-3 text-ink disabled:bg-lavender disabled:text-ink-soft"
          onChange={(event) => set("site_close_time")(event.target.value)}
        />
      </Field>

      <div className="grid gap-6 border-t border-line pt-6 sm:grid-cols-2">
        <Field
          label="Default visit length"
          hint={`Offered to an approver, who can change it. ${humanMinutes(numbers.default_visit_minutes)}`}
        >
          <NumberInput
            value={form.default_visit_minutes}
            unit="minutes"
            low={data.min_visit_minutes}
            high={data.max_visit_minutes_ceiling}
            disabled={!canEdit || save.isPending}
            onChange={set("default_visit_minutes")}
          />
        </Field>

        <Field
          label="Maximum visit length"
          hint={`No approval or extension may go past this. ${humanMinutes(numbers.max_visit_minutes)}`}
        >
          <NumberInput
            value={form.max_visit_minutes}
            unit="minutes"
            low={data.min_visit_minutes}
            high={data.max_visit_minutes_ceiling}
            disabled={!canEdit || save.isPending}
            onChange={set("max_visit_minutes")}
          />
        </Field>

        <Field
          label="Attachment size limit"
          hint="Documents a visitor attaches. Photographs have their own, smaller limit below."
        >
          <NumberInput
            value={form.max_upload_mb}
            unit="MB"
            low={data.min_upload_mb}
            high={data.max_upload_mb_ceiling}
            disabled={!canEdit || save.isPending}
            onChange={set("max_upload_mb")}
          />
        </Field>

        <Field
          label="Staff stay signed in for"
          hint={`Applies to the next sign-in, not to sessions already open. ${humanMinutes(numbers.session_hours * 60)}`}
        >
          <NumberInput
            value={form.session_hours}
            unit="hours"
            low={data.min_session_hours}
            high={data.max_session_hours}
            disabled={!canEdit || save.isPending}
            onChange={set("session_hours")}
          />
        </Field>
      </div>

      {failure && <Alert>{failure}</Alert>}
      {dirty && problem && <Alert>{problem}</Alert>}

      {canEdit && (
        <div className="flex flex-wrap items-center gap-3 border-t border-line pt-5">
          <Button
            type="button"
            disabled={!dirty || !!problem || save.isPending}
            onClick={() => save.mutate(changes)}
          >
            {save.isPending ? "Saving..." : "Save site settings"}
          </Button>
          {dirty && !problem && <p className="text-sm text-ink-soft">Unsaved changes.</p>}
          <LastChanged by={data.updated_by_email} at={data.updated_at} />
        </div>
      )}
      {!canEdit && <LastChanged by={data.updated_by_email} at={data.updated_at} />}
    </Card>
  );
}

/** Label above, control, one line of why it matters below. Every setting on this page
 * earns that sentence -- a number with no consequence written next to it is the reason
 * nobody touches a settings screen. */
function Field({
  label,
  hint,
  children,
}: {
  label: string;
  hint: string;
  children: React.ReactNode;
}) {
  return (
    <label className="block">
      <span className="mb-1.5 block text-sm font-semibold text-ink">{label}</span>
      {children}
      <span className="mt-1.5 block max-w-prose text-sm text-ink-soft">{hint}</span>
    </label>
  );
}

function NumberInput({
  value,
  unit,
  low,
  high,
  disabled,
  onChange,
}: {
  value: string;
  unit: string;
  low: number;
  high: number;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  return (
    <span className="flex items-center gap-2">
      <input
        type="number"
        inputMode="numeric"
        min={low}
        max={high}
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
        className="h-11 w-28 rounded-lg border border-line px-3 text-ink disabled:bg-lavender disabled:text-ink-soft"
      />
      <span className="text-sm text-ink-soft">{unit}</span>
    </span>
  );
}

// --- 2. Emails ---------------------------------------------------------------------

/** One row per email the platform can send, in the order a visit actually happens, and
 * grouped by who receives it. Written out rather than derived from the object's keys:
 * the order is the story, and the wording is what makes a toggle safe to flip. */
const TOGGLES: {
  key: keyof NotificationSettings;
  to: "visitor" | "staff";
  title: string;
  body: string;
}[] = [
  {
    key: "notify_visitor_on_request",
    to: "visitor",
    title: "We have your request",
    body: "Sent on submit, and carries the reference code. Without it they have nothing to check their status or check themselves in with.",
  },
  {
    key: "notify_visitor_on_decision",
    to: "visitor",
    title: "Approved, or declined",
    body: "On approval: the badge as a PDF, who approved it, any note they left. On rejection: the reason.",
  },
  {
    key: "notify_department_admins",
    to: "staff",
    title: "The department's approvers",
    body: "A nudge that a request is waiting for them. Anyone who can approve for that department gets it.",
  },
  {
    key: "notify_super_admins",
    to: "staff",
    title: "Super admins",
    body: "The same nudge, for every request in the building. Off by default — it is a lot of mail.",
  },
];

function EmailSection({ canEdit }: { canEdit: boolean }) {
  const queryClient = useQueryClient();
  const [failure, setFailure] = useState<string | null>(null);

  const { data, isLoading, error } = useQuery<NotificationSettings>({
    queryKey: ["notification-settings"],
    queryFn: api.notificationSettings,
  });

  const update = useMutation({
    mutationFn: (changes: Partial<NotificationSettings>) =>
      api.updateNotificationSettings(changes),
    // Written straight into the cache rather than invalidated: a checkbox that waits
    // for a refetch before it moves feels broken, and the response is the whole row.
    onSuccess: (fresh) => {
      setFailure(null);
      queryClient.setQueryData(["notification-settings"], fresh);
    },
    onError: (mutationError) =>
      setFailure(mutationError instanceof Error ? mutationError.message : "Could not save"),
  });

  return (
    <Section
      title="Emails"
      blurb="Four automated emails, each one switchable. Turning one off changes nothing on
        the dashboards — a request still arrives there either way."
    >
      {failure && <Alert>{failure}</Alert>}
      {error && <Alert>{(error as Error).message}</Alert>}
      {isLoading && <Spinner label="Loading email settings" />}

      {/* Delivery status first, and stated either way. A screen full of live-looking
          switches on a deployment with no mail provider key is the single most
          confusing thing this page could show. */}
      {data &&
        (data.email_configured ? (
          <Alert tone="success">
            Email delivery is configured. The switches below are live.
          </Alert>
        ) : (
          <Alert tone="warning">
            <span className="font-semibold">Nothing is being delivered.</span> No mail
            provider key is set on the server, so these messages are written to the server
            log instead of sent. This one is not fixable here — it needs{" "}
            <span className="font-mono">RESEND_API_KEY</span> or{" "}
            <span className="font-mono">SENDGRID_API_KEY</span> in the deployment&apos;s
            configuration, because a sending credential does not belong in the database.
          </Alert>
        ))}

      {data && (
        <>
          <ToggleCard
            heading="To the visitor"
            rows={TOGGLES.filter((toggle) => toggle.to === "visitor")}
            data={data}
            canEdit={canEdit}
            pending={update.isPending}
            onToggle={(key, on) => update.mutate({ [key]: on })}
          />
          <ToggleCard
            heading="To staff, when a request needs approving"
            rows={TOGGLES.filter((toggle) => toggle.to === "staff")}
            data={data}
            canEdit={canEdit}
            pending={update.isPending}
            onToggle={(key, on) => update.mutate({ [key]: on })}
          />
          <LastChanged by={data.updated_by_email} at={data.updated_at} />
        </>
      )}
    </Section>
  );
}

function ToggleCard({
  heading,
  rows,
  data,
  canEdit,
  pending,
  onToggle,
}: {
  heading: string;
  rows: typeof TOGGLES;
  data: NotificationSettings;
  canEdit: boolean;
  pending: boolean;
  onToggle: (key: keyof NotificationSettings, on: boolean) => void;
}) {
  return (
    <Card className="p-0">
      <p className="border-b border-line px-5 py-3 text-xs font-bold uppercase tracking-wider text-ink-soft">
        {heading}
      </p>
      <div className="divide-y divide-line">
        {rows.map((toggle) => (
          <label
            key={toggle.key}
            className={
              canEdit
                ? "flex cursor-pointer items-start gap-4 p-5 transition-colors hover:bg-lavender/40"
                : "flex items-start gap-4 p-5"
            }
          >
            {/* Native checkbox, styled. accent-color gets the brand purple on the box
                the platform already knows how to make accessible. */}
            <input
              type="checkbox"
              className="mt-0.5 h-5 w-5 shrink-0 rounded accent-brand-600 enabled:cursor-pointer"
              checked={data[toggle.key] as boolean}
              disabled={!canEdit || pending}
              onChange={(event) => onToggle(toggle.key, event.target.checked)}
            />
            <span className="min-w-0">
              <span className="block font-semibold text-ink">{toggle.title}</span>
              <span className="mt-1 block text-sm text-ink-soft">{toggle.body}</span>
            </span>
          </label>
        ))}
      </div>
    </Card>
  );
}

// --- 3. Visitor photos -------------------------------------------------------------

function PhotoSection({ canEdit }: { canEdit: boolean }) {
  const queryClient = useQueryClient();
  const [failure, setFailure] = useState<string | null>(null);
  const [purged, setPurged] = useState<number | null>(null);

  const { data, isLoading, error } = useQuery<PhotoPolicy>({
    queryKey: ["photo-policy"],
    queryFn: api.photoPolicy,
  });

  const save = useMutation({
    mutationFn: (changes: Partial<PhotoPolicy>) => api.updatePhotoPolicy(changes),
    onSuccess: (fresh) => {
      setFailure(null);
      queryClient.setQueryData(["photo-policy"], fresh);
      // The upload form caches the size cap for the session; a change here has to reach
      // it or the next photo is compressed against the old number.
      void queryClient.invalidateQueries({ queryKey: ["photo-limit"] });
    },
    onError: (saveError) =>
      setFailure(saveError instanceof Error ? saveError.message : "Could not save"),
  });

  const purge = useMutation({
    mutationFn: api.purgePhotos,
    onSuccess: (fresh) => {
      setFailure(null);
      setPurged(fresh.last_purge_count);
      queryClient.setQueryData(["photo-policy"], fresh);
    },
    onError: (purgeError) =>
      setFailure(purgeError instanceof Error ? purgeError.message : "The sweep could not run"),
  });

  return (
    <Section
      title="Visitor photos"
      blurb="A photograph of a person is personal data. This is the window the platform can
        point at when somebody asks how long it holds one."
    >
      {failure && <Alert>{failure}</Alert>}
      {error && <Alert>{(error as Error).message}</Alert>}
      {isLoading && <Spinner label="Loading photo policy" />}

      {data && (
        <>
          {/* Keyed on the saved value so each card remounts when the server confirms a
              change, which resets its input box. */}
          <RetentionCard
            key={`retention-${data.retention_days}`}
            data={data}
            save={save}
            purge={purge}
            purged={purged}
            canEdit={canEdit}
          />
          <SizeCard key={`size-${data.max_photo_kb}`} data={data} save={save} canEdit={canEdit} />
          <LastChanged by={data.updated_by_email} at={data.updated_at} />
        </>
      )}
    </Section>
  );
}

type Save = ReturnType<typeof useMutation<PhotoPolicy, Error, Partial<PhotoPolicy>>>;
type Purge = ReturnType<typeof useMutation<PhotoPolicy, Error, void>>;

/** Retention is the one control on this page that destroys data, so it is the one that
 * gets the warning and its own save. */
function RetentionCard({
  data,
  save,
  purge,
  purged,
  canEdit,
}: {
  data: PhotoPolicy;
  save: Save;
  purge: Purge;
  purged: number | null;
  canEdit: boolean;
}) {
  const [days, setDays] = useState(String(data.retention_days));
  const parsed = Number(days);
  const valid =
    Number.isInteger(parsed) &&
    parsed >= data.min_retention_days &&
    parsed <= data.max_retention_days;
  const changed = valid && parsed !== data.retention_days;
  // Shortening the window means the next sweep deletes photographs that are currently
  // being kept. That is worth naming before it happens, not after.
  const shortening = changed && parsed < data.retention_days;

  return (
    <Card className="space-y-5">
      <Field
        label="Keep photographs for"
        hint="Photographs and printed badges are deleted once a visit is older than this. The
          visit record itself is kept — who came, when, which department approved it — so the
          register stays complete without holding on to anyone's face."
      >
        <span className="flex flex-wrap items-center gap-3">
          <NumberInput
            value={days}
            unit="days"
            low={data.min_retention_days}
            high={data.max_retention_days}
            disabled={!canEdit || save.isPending || !data.purge_enabled}
            onChange={setDays}
          />
          {canEdit && (
            <Button
              type="button"
              disabled={!changed || save.isPending || !data.purge_enabled}
              onClick={() => save.mutate({ retention_days: parsed })}
            >
              {save.isPending ? "Saving..." : "Save"}
            </Button>
          )}
        </span>
      </Field>

      {!valid && days !== "" && (
        <Alert>
          Enter a whole number of days between {data.min_retention_days} and{" "}
          {data.max_retention_days}. A badge carries the visitor&apos;s photograph, so
          same-day deletion would break check-in — switch the sweep off below if that is
          what you want.
        </Alert>
      )}

      {shortening && (
        <Alert tone="warning">
          This shortens the window from {data.retention_days} to {parsed} days. The next
          sweep will permanently delete photographs that are currently kept. It cannot be
          undone.
        </Alert>
      )}

      <label
        className={`flex items-start gap-3 border-t border-line pt-4 ${canEdit ? "cursor-pointer" : ""}`}
      >
        <input
          type="checkbox"
          className="mt-0.5 h-5 w-5 shrink-0 rounded accent-brand-600 enabled:cursor-pointer"
          checked={data.purge_enabled}
          disabled={!canEdit || save.isPending}
          onChange={(event) => save.mutate({ purge_enabled: event.target.checked })}
        />
        <span>
          <span className="font-semibold text-ink">Delete them automatically</span>
          <span className="mt-1 block text-sm text-ink-soft">
            Off keeps every photograph for as long as its visit record exists. Choose that
            only if something requires it — an indefinitely kept image of a visitor is the
            harder position to defend.
          </span>
        </span>
      </label>

      <div className="flex flex-wrap items-center gap-3 border-t border-line pt-4">
        {canEdit && (
          <Button
            type="button"
            variant="outline"
            disabled={purge.isPending || !data.purge_enabled}
            onClick={() => purge.mutate()}
          >
            {purge.isPending ? "Running..." : "Run the sweep now"}
          </Button>
        )}
        {/* A policy nobody can watch work is a policy nobody trusts. */}
        <p className="text-sm text-ink-soft">{sweepSummary(data, purged)}</p>
      </div>
    </Card>
  );
}

/** What the sweep last did: this session's run if there was one, otherwise the row's
 * own bookkeeping.
 *
 * A function with early returns rather than the nested ternary this replaces. That is
 * not only for reading: the ternary-inside-ternary with template literals in each arm
 * reproducibly crashed the Turbopack minifier worker (exit 3221226505, a native stack
 * overrun) during `next build`, while building fine in dev. Flat statements, no
 * recursion for the minifier to fall into. */
function sweepSummary(data: PhotoPolicy, purged: number | null): string {
  const files = (n: number) => `${n} file${n === 1 ? "" : "s"}`;
  if (purged !== null) {
    if (purged === 0) return "Nothing was past the window.";
    return `Deleted ${files(purged)}.`;
  }
  if (!data.last_purge_at) return "Runs daily. It has not run yet on this deployment.";
  const when = formatDateTime(data.last_purge_at);
  return `Runs daily. Last run ${when}, ${files(data.last_purge_count)} deleted.`;
}

function SizeCard({
  data,
  save,
  canEdit,
}: {
  data: PhotoPolicy;
  save: Save;
  canEdit: boolean;
}) {
  const [kb, setKb] = useState(String(data.max_photo_kb));
  const parsed = Number(kb);
  const valid = Number.isInteger(parsed) && parsed >= 32 && parsed <= data.max_photo_kb_ceiling;
  const changed = valid && parsed !== data.max_photo_kb;

  return (
    <Card className="space-y-5">
      <Field
        label="Largest stored photograph"
        hint="Visitors are not asked to resize anything — the browser shrinks the photo before
          uploading and the server re-encodes what it receives. Lower it to save storage; above
          about 300KB there is little visible difference on a badge."
      >
        <span className="flex flex-wrap items-center gap-3">
          <NumberInput
            value={kb}
            unit="KB"
            low={32}
            high={data.max_photo_kb_ceiling}
            disabled={!canEdit || save.isPending}
            onChange={setKb}
          />
          {canEdit && (
            <Button
              type="button"
              disabled={!changed || save.isPending}
              onClick={() => save.mutate({ max_photo_kb: parsed })}
            >
              {save.isPending ? "Saving..." : "Save"}
            </Button>
          )}
        </span>
      </Field>

      {!valid && kb !== "" && (
        <Alert>Enter a whole number between 32 and {data.max_photo_kb_ceiling} KB.</Alert>
      )}

      <p className="border-t border-line pt-4 text-sm text-ink-soft">
        {data.max_photo_kb_ceiling}KB is the ceiling and cannot be raised from this screen.
        JPEG and PNG only; every upload is decoded and re-encoded by the server, so what is
        stored is an image the platform produced rather than the file it was handed.
      </p>
    </Card>
  );
}
