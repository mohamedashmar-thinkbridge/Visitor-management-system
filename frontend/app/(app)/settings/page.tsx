"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import {
  Alert,
  Button,
  Card,
  EmptyState,
  Input,
  Pagination,
  Spinner,
  Textarea,
} from "@/components/ui";
import { api } from "@/lib/api";
import type {
  AbusePolicy,
  BlockedIP,
  MailStatus,
  MailTemplate,
  NotificationSettings,
  PhotoPolicy,
  SiteSettings,
  UploadRefusals,
  User,
} from "@/lib/types";
import { useSession } from "@/lib/use-session";
import { cn, formatDateTime } from "@/lib/utils";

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

      <SectionNav canEdit={canEdit} />

      {!canEdit && (
        <Alert tone="info">
          Read-only for you. Only a super admin can change platform policy — ask yours if
          something below is wrong.
        </Alert>
      )}

      <SiteSection canEdit={canEdit} />
      <EmailSection canEdit={canEdit} />
      <TeamsSection canEdit={canEdit} />
      <PhotoSection canEdit={canEdit} />
      <AbuseSection canEdit={canEdit} />
      {/* All super admin only, and hidden rather than disabled. Unlike the policy
          sections above, there is no current value here a department admin came to look
          up: one is a list of network addresses attached to accusations, one is the words
          the organisation sends under its own name, and one is a list of visitors'
          mailboxes. */}
      {canEdit && <SecuritySection />}
      {canEdit && <MailTemplateSection />}
      {canEdit && <MailLogSection />}
      {canEdit && <PurgeSection />}
    </div>
  );
}

/** The jump strip under the page title. One entry per section, in render order.
 *
 * `label` is deliberately shorter than the heading it points at — the same `label`/`short`
 * split the app's own sidebar makes, and for the same reason: eight full headings in a row
 * wrap onto three lines and stop being scannable. Three of them are email-ish, so the
 * short forms have to stay distinguishable ("Emails" is which ones send, "Templates" is
 * what they say, "Delivery" is what happened to them).
 *
 * `superAdminOnly` mirrors what the page actually renders. A link to a section that is not
 * on the page scrolls nowhere and reads as a bug, which is worse than not offering it.
 */
const SECTIONS: { id: string; label: string; superAdminOnly?: boolean }[] = [
  { id: "site", label: "Site" },
  { id: "emails", label: "Emails" },
  { id: "teams", label: "Teams" },
  { id: "photos", label: "Photos" },
  { id: "abuse", label: "Spam & abuse" },
  { id: "security", label: "Security", superAdminOnly: true },
  { id: "templates", label: "Templates", superAdminOnly: true },
  { id: "delivery", label: "Delivery", superAdminOnly: true },
  { id: "purge", label: "Delete records", superAdminOnly: true },
];

/** Plain fragment links — no JavaScript, no router, no scroll handler. The browser
 * already knows how to jump to an id and how to put it in the back button, and
 * `scroll-mt` on each Section is what stops the heading landing under the strip.
 *
 * Sticky only from `md` up. On a phone the app already has a sticky top bar and a fixed
 * bottom nav; a third persistent strip between them would spend scarce vertical space
 * competing with both. There it stays a table of contents at the top of the page, which is
 * where somebody looks for one anyway.
 *
 * ponytail: no highlighting of the section you are currently in. That needs an
 * IntersectionObserver and a piece of state updated on scroll, for a page of eight
 * headings you can already see. Add it if the page grows enough that people lose their
 * place. */
function SectionNav({ canEdit }: { canEdit: boolean }) {
  const items = SECTIONS.filter((section) => canEdit || !section.superAdminOnly);
  return (
    <nav
      aria-label="Jump to a section"
      className="-mx-4 border-y border-line bg-white/95 px-4 py-2.5 backdrop-blur sm:-mx-6 sm:px-6 md:sticky md:top-0 md:z-10"
    >
      {/* One row that scrolls sideways rather than wrapping: a strip that reflows to
          three lines on a narrow window moves every other link each time the window
          changes. */}
      <ul className="flex gap-2 overflow-x-auto">
        {items.map((section) => (
          <li key={section.id} className="shrink-0">
            <a
              href={`#${section.id}`}
              className="block rounded-full px-3 py-1.5 text-sm font-semibold text-ink-soft hover:bg-lavender hover:text-brand"
            >
              {section.label}
            </a>
          </li>
        ))}
      </ul>
    </nav>
  );
}

/** One heading, one sentence, then the controls. The same shape three times so the page
 * reads as one screen rather than three screens stacked. */
function Section({
  id,
  title,
  blurb,
  children,
}: {
  id: string;
  title: string;
  blurb: string;
  children: React.ReactNode;
}) {
  return (
    /* scroll-mt clears whichever sticky thing is above: the jump strip on a desktop,
       the app's own top bar on a phone. Without it a fragment link lands with the
       heading hidden underneath one of them, which reads as the link being broken. */
    <section id={id} className="scroll-mt-24 space-y-4">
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
      id="site"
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
            ? `It is ${zoneClock} there now. A visitor types a local time on the request form -- this is what makes sure it shows and sorts as the right time everywhere else in the platform.`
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
  to: "visitor" | "staff" | "host";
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
  {
    key: "notify_host_on_checkin",
    to: "host",
    title: "Their visitor has arrived",
    body: "Sent the moment the visitor checks in at reception, to whoever they said they were visiting. Only sends when a host was picked on the form.",
  },
  {
    key: "notify_host_email_on_request",
    to: "host",
    title: "An unlisted host, by email",
    body: "Sent when a visitor names someone who isn't in the approver list, Cc'd to the office admin below. Requires an office admin to be set.",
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
      id="emails"
      title="Emails"
      blurb="Six automated emails, each one switchable. Turning one off changes nothing on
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
            provider is set up on the server, so these messages are only written to a log
            instead of sent. Ask your technical team to add one — this can&apos;t be turned
            on from this screen, on purpose: a sending credential doesn&apos;t belong in the
            database.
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
          <ToggleCard
            heading="To the host, when their visitor checks in"
            rows={TOGGLES.filter((toggle) => toggle.to === "host")}
            data={data}
            canEdit={canEdit}
            pending={update.isPending}
            onToggle={(key, on) => update.mutate({ [key]: on })}
          />
          <OfficeAdminCard data={data} canEdit={canEdit} />
          <LastChanged by={data.updated_by_email} at={data.updated_at} />
        </>
      )}
    </Section>
  );
}

// --- 2b. Microsoft Teams --------------------------------------------------------

function TeamsSection({ canEdit }: { canEdit: boolean }) {
  const queryClient = useQueryClient();
  const [failure, setFailure] = useState<string | null>(null);

  const { data, isLoading, error } = useQuery<NotificationSettings>({
    queryKey: ["notification-settings"],
    queryFn: api.notificationSettings,
  });

  const update = useMutation({
    mutationFn: (changes: Partial<NotificationSettings>) => api.updateNotificationSettings(changes),
    onSuccess: (fresh) => {
      setFailure(null);
      queryClient.setQueryData(["notification-settings"], fresh);
    },
    onError: (mutationError) =>
      setFailure(mutationError instanceof Error ? mutationError.message : "Could not save"),
  });

  return (
    <Section
      id="teams"
      title="Microsoft Teams"
      blurb="Two separate ways to use Teams. One posts a copy of what happens into a
        shared chat everybody can watch. The other starts a private conversation with
        the host a visitor named, and lets them decide the request from there."
    >
      {failure && <Alert>{failure}</Alert>}
      {error && <Alert>{(error as Error).message}</Alert>}
      {isLoading && <Spinner label="Loading Teams settings" />}

      {data && (
        <>
          {data.teams_configured ? (
            <Alert tone="success">
              Shared chat delivery is configured. The first switch below is live.
            </Alert>
          ) : (
            <Alert tone="warning">
              <span className="font-semibold">Nothing will post to the shared chat.</span> No
              webhook URL is set up on the server. Ask your technical team to add one. This
              can&apos;t be turned on from this screen, on purpose: a webhook URL is a
              credential, same as a mail provider key.
            </Alert>
          )}

          <Card className="p-0">
            <label
              className={
                canEdit
                  ? "flex cursor-pointer items-start gap-4 p-5 transition-colors hover:bg-lavender/40"
                  : "flex items-start gap-4 p-5"
              }
            >
              <input
                type="checkbox"
                className="mt-0.5 h-5 w-5 shrink-0 rounded accent-brand-600 enabled:cursor-pointer"
                checked={data.teams_enabled}
                disabled={!canEdit || update.isPending}
                onChange={(event) => update.mutate({ teams_enabled: event.target.checked })}
              />
              <span className="min-w-0">
                <span className="block font-semibold text-ink">Post to the shared Teams chat</span>
                <span className="mt-1 block text-sm text-ink-soft">
                  A new request awaiting approval, a visitor checking in, and an unlisted host
                  being named. Covers those three events regardless of the per-email toggles
                  above. Switching an email off does not stop its Teams post, and vice versa.
                </span>
              </span>
            </label>
          </Card>

          {data.teams_bot_configured ? (
            <Alert tone="success">
              The Teams app is configured. The second switch below is live.
            </Alert>
          ) : (
            <Alert tone="warning">
              <span className="font-semibold">No host will be messaged in Teams.</span> The
              Teams app is not set up on the server yet. It needs an Azure Bot registered
              against your existing Microsoft sign-in app, and the app package published to
              your tenant. Ask your technical team; the steps are in TEAMS-BOT-SETUP.
            </Alert>
          )}

          <Card className="p-0">
            <label
              className={
                canEdit
                  ? "flex cursor-pointer items-start gap-4 p-5 transition-colors hover:bg-lavender/40"
                  : "flex items-start gap-4 p-5"
              }
            >
              <input
                type="checkbox"
                className="mt-0.5 h-5 w-5 shrink-0 rounded accent-brand-600 enabled:cursor-pointer"
                checked={data.teams_host_chat_enabled}
                disabled={!canEdit || update.isPending}
                onChange={(event) =>
                  update.mutate({ teams_host_chat_enabled: event.target.checked })
                }
              />
              <span className="min-w-0">
                <span className="block font-semibold text-ink">
                  Message the host directly, with Accept and Reject
                </span>
                <span className="mt-1 block text-sm text-ink-soft">
                  The host gets a private Teams message with the visitor&rsquo;s photograph, name
                  and company, buttons to accept or reject and a box for a note. The card is
                  redrawn as the decision once they choose, so they can still see who is
                  coming. They are told in the same chat when the visitor checks in, and can
                  type <code>/today</code> or <code>/history</code> there to see their own
                  visits.
                </span>
                <span className="mt-2 block text-sm font-semibold text-ink">
                  Read this before turning it on.
                </span>
                <span className="mt-1 block text-sm text-ink-soft">
                  Accepting approves the visit outright: the badge is issued and sent to the
                  visitor, exactly as if an admin had approved it on the Requests screen. That
                  means a host who has no account here can approve a visit, but only one that
                  names their own address. Everyone else keeps precisely the standing they
                  already have. Every decision is recorded with who made it.
                </span>
              </span>
            </label>
          </Card>
        </>
      )}
      {data && <LastChanged by={data.updated_by_email} at={data.updated_at} />}
    </Section>
  );
}

/** The dropdown value that means "not a person, an address". Not a real id, and it is
 * never sent to the API — picking it only reveals the field below. */
const DISTRIBUTION_LIST = "__distribution_list__";

/** Who gets Cc'd on an unlisted-host notice, and which email domains a visitor may
 * name. Its own card, not another row in ToggleCard: these are not on/off switches. */
function OfficeAdminCard({ data, canEdit }: { data: NotificationSettings; canEdit: boolean }) {
  const queryClient = useQueryClient();
  const [failure, setFailure] = useState<string | null>(null);
  const [domains, setDomains] = useState(data.allowed_host_email_domains.join(", "));
  // Local, because "chose the list option but has not typed an address yet" is a state
  // the saved row cannot represent — it holds one destination or none, never a pending one.
  const [choice, setChoice] = useState(
    data.office_admin_email ? DISTRIBUTION_LIST : (data.office_admin_user_id ?? ""),
  );
  const [listEmail, setListEmail] = useState(data.office_admin_email ?? "");

  const { data: users } = useQuery<User[]>({ queryKey: ["users"], queryFn: api.listUsers });
  const superAdmins = (users ?? []).filter((u) => u.role === "super_admin" && u.is_active);

  const update = useMutation({
    mutationFn: (changes: Partial<NotificationSettings>) => api.updateNotificationSettings(changes),
    onSuccess: (fresh) => {
      setFailure(null);
      queryClient.setQueryData(["notification-settings"], fresh);
    },
    onError: (mutationError) =>
      setFailure(mutationError instanceof Error ? mutationError.message : "Could not save"),
  });

  const parsedDomains = domains
    .split(",")
    .map((d) => d.trim())
    .filter(Boolean);
  const domainsChanged =
    JSON.stringify([...parsedDomains].sort()) !==
    JSON.stringify([...data.allowed_host_email_domains].sort());

  return (
    <Card className="space-y-5">
      <p className="text-xs font-bold uppercase tracking-wider text-ink-soft">
        Unlisted-host requests
      </p>
      <Field
        label="Office admin"
        hint="Cc'd on every email sent to a host who isn't in the approver list. Either one
          super admin — only a super admin can see or approve a request with no department
          attached, which is what an unlisted-host request is — or a distribution list, so
          the request reaches everyone who can act on it instead of one inbox. Unset means
          the portal won't offer this option to visitors at all."
      >
        <select
          className="h-11 w-full max-w-sm rounded-lg border border-line px-3 text-ink disabled:bg-lavender disabled:text-ink-soft sm:max-w-sm"
          value={choice}
          disabled={!canEdit || update.isPending}
          onChange={(event) => {
            setChoice(event.target.value);
            // The list option saves nothing yet — there is no address to save until one
            // is typed into the field it reveals. Every other option is a destination
            // on its own, so it saves on pick, like the rest of this screen.
            if (event.target.value === DISTRIBUTION_LIST) return;
            update.mutate({
              office_admin_user_id: event.target.value || null,
              office_admin_email: null,
            });
          }}
        >
          <option value="">Not set</option>
          {superAdmins.map((admin) => (
            <option key={admin.id} value={admin.id}>
              {admin.full_name} ({admin.email})
            </option>
          ))}
          <option value={DISTRIBUTION_LIST}>A distribution list (email address)</option>
        </select>
      </Field>

      {choice === DISTRIBUTION_LIST && (
        <Field
          label="Distribution list address"
          hint="The group address that reviews these requests, e.g. your reception or
            facilities list. Whoever is on it can act; nobody has to be at their desk."
        >
          <span className="flex flex-wrap items-center gap-3">
            <Input
              type="email"
              className="sm:max-w-lg"
              placeholder="reception@thinkbridge.in"
              value={listEmail}
              disabled={!canEdit || update.isPending}
              onChange={(event) => setListEmail(event.target.value)}
            />
            {canEdit && (
              <Button
                type="button"
                disabled={
                  !listEmail.trim().includes("@") ||
                  listEmail.trim() === data.office_admin_email ||
                  update.isPending
                }
                onClick={() =>
                  update.mutate({
                    office_admin_email: listEmail.trim(),
                    office_admin_user_id: null,
                  })
                }
              >
                {update.isPending ? "Saving..." : "Save"}
              </Button>
            )}
          </span>
        </Field>
      )}

      <Field
        label="Allowed host email domains"
        hint="Comma-separated. A visitor naming an unlisted host must use an address on
          one of these domains."
      >
        <span className="flex flex-wrap items-center gap-3">
          <Input
            className="sm:max-w-lg"
            value={domains}
            disabled={!canEdit || update.isPending}
            onChange={(event) => setDomains(event.target.value)}
          />
          {canEdit && (
            <Button
              type="button"
              disabled={!domainsChanged || !parsedDomains.length || update.isPending}
              onClick={() => update.mutate({ allowed_host_email_domains: parsedDomains })}
            >
              {update.isPending ? "Saving..." : "Save"}
            </Button>
          )}
        </span>
      </Field>

      {failure && <Alert>{failure}</Alert>}
    </Card>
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
      id="photos"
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

      <label
        className={`flex items-start gap-3 border-t border-line pt-4 ${canEdit ? "cursor-pointer" : ""}`}
      >
        <input
          type="checkbox"
          className="mt-0.5 h-5 w-5 shrink-0 rounded accent-brand-600 enabled:cursor-pointer"
          checked={data.require_face}
          disabled={!canEdit || save.isPending}
          onChange={(event) => save.mutate({ require_face: event.target.checked })}
        />
        <span>
          <span className="font-semibold text-ink">Require a face in the photograph</span>
          <span className="mt-1 block text-sm text-ink-soft">
            Refuses a screenshot, a document, or a picture of an object, and asks the visitor
            to take another. The image exists to be matched against the person at the desk and
            printed on their badge, and one without a face in it does neither. Turn this off if
            it is turning real visitors away — nothing else about the upload changes.
          </span>
        </span>
      </label>

      <p className="border-t border-line pt-4 text-sm text-ink-soft">
        {data.max_photo_kb_ceiling}KB is the ceiling and cannot be raised from this screen.
        JPEG and PNG only; every upload is decoded and re-encoded by the server, so what is
        stored is an image the platform produced rather than the file it was handed.
      </p>
    </Card>
  );
}

// --- 4.5. Security: refused uploads, and the addresses shut out for them -------------

/** What each reason code means in words. The codes are written by routers/files.py.
 *
 * An unknown code falls back to the code itself rather than to "Other": a reason added on
 * the backend and forgotten here should look like a gap in this map, not like a category. */
const REFUSAL_LABELS: Record<string, string> = {
  unknown_format: "Not an image or PDF at all",
  malformed_image: "Image header with something else behind it",
};

function refusalLabel(code: string): string {
  if (code.startsWith("script_extension:")) {
    return `Runnable file extension (.${code.slice("script_extension:".length)})`;
  }
  return REFUSAL_LABELS[code] ?? code;
}

function SecuritySection() {
  const queryClient = useQueryClient();
  const [failure, setFailure] = useState<string | null>(null);

  const refusals = useQuery<UploadRefusals>({
    queryKey: ["upload-refusals"],
    queryFn: api.uploadRefusals,
  });
  const blocked = useQuery<BlockedIP[]>({
    queryKey: ["blocked-ips"],
    queryFn: api.blockedIps,
  });

  // Both lists, on both mutations: blocking changes the `blocked` flag on the refusals
  // table as well as adding a row to the other one.
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["upload-refusals"] });
    void queryClient.invalidateQueries({ queryKey: ["blocked-ips"] });
  };

  const block = useMutation({
    mutationFn: ({ ip, reason }: { ip: string; reason: string }) => api.blockIp(ip, reason),
    onSuccess: () => {
      setFailure(null);
      refresh();
    },
    onError: (error) =>
      setFailure(error instanceof Error ? error.message : "Could not block that address"),
  });

  const unblock = useMutation({
    mutationFn: (id: string) => api.unblockIp(id),
    onSuccess: () => {
      setFailure(null);
      refresh();
    },
    onError: (error) =>
      setFailure(error instanceof Error ? error.message : "Could not unblock that address"),
  });

  return (
    <Section
      id="security"
      title="Security"
      blurb="Uploads that were turned away because they looked like probing rather than like
        somebody using the form wrong, and the addresses shut out for them. A photo that was
        simply the wrong thing — a screenshot, a picture of a wall — is not listed here."
    >
      {failure && <Alert>{failure}</Alert>}

      <Card className="space-y-4">
        <div>
          <h3 className="font-semibold text-ink">Refused uploads</h3>
          <p className="mt-1 max-w-3xl text-sm text-ink-soft">
            The last {refusals.data?.window_days ?? 7} days, grouped by the address that sent
            them. One refusal is usually a corrupt file rather than an attack — it is a run of
            them, from one address, with names like <code>photo.php.jpg</code>, that is worth
            acting on.
          </p>
        </div>

        {refusals.error && <Alert>{(refusals.error as Error).message}</Alert>}
        {refusals.isLoading && <Spinner label="Loading refused uploads" />}

        {refusals.data?.truncated && (
          <Alert tone="warning">
            There were more refusals than this screen reads at once, so this is the most
            recent slice rather than the whole week.
          </Alert>
        )}

        {refusals.data && refusals.data.items.length === 0 && (
          <EmptyState
            title="Nothing has been turned away"
            hint="Which is the answer you wanted, if you came here looking for trouble."
          />
        )}

        {refusals.data && refusals.data.items.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[46rem] text-left text-sm">
              <thead className="text-ink-soft">
                <tr className="border-b border-line">
                  <th className="py-2 pr-4 font-semibold">Address</th>
                  <th className="py-2 pr-4 font-semibold">Attempts</th>
                  <th className="py-2 pr-4 font-semibold">What was tried</th>
                  <th className="py-2 pr-4 font-semibold">Last seen</th>
                  <th className="py-2 pr-4 font-semibold" />
                </tr>
              </thead>
              <tbody>
                {refusals.data.items.map((row) => (
                  <tr key={row.ip} className="border-b border-line/60 align-top">
                    <td className="py-3 pr-4 font-mono text-xs text-ink">{row.ip}</td>
                    <td className="py-3 pr-4 text-ink">{row.attempts}</td>
                    <td className="py-3 pr-4">
                      {Object.entries(row.reasons).map(([code, count]) => (
                        <span key={code} className="block text-ink">
                          {refusalLabel(code)}
                          {count > 1 && <span className="text-ink-soft"> &times;{count}</span>}
                        </span>
                      ))}
                      {row.filenames.length > 0 && (
                        <span className="mt-1 block break-all text-xs text-ink-soft">
                          {row.filenames.join(", ")}
                        </span>
                      )}
                    </td>
                    <td className="whitespace-nowrap py-3 pr-4 text-ink-soft">
                      {formatDateTime(row.last_at)}
                    </td>
                    <td className="py-3 pr-4">
                      {row.blocked ? (
                        <span className="text-sm font-semibold text-ink-soft">Blocked</span>
                      ) : (
                        <Button
                          type="button"
                          variant="danger"
                          size="sm"
                          disabled={block.isPending}
                          onClick={() =>
                            block.mutate({
                              ip: row.ip,
                              reason: `${row.attempts} refused upload${row.attempts === 1 ? "" : "s"}`,
                            })
                          }
                        >
                          Block
                        </Button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card className="space-y-4">
        <div>
          <h3 className="font-semibold text-ink">Blocked addresses</h3>
          <p className="mt-1 max-w-3xl text-sm text-ink-soft">
            These addresses cannot reach the visitor portal or upload a file. Signed-in staff
            are <strong>not</strong> affected, so blocking the office&apos;s own address cannot
            lock reception out of this app. Addresses are shared and reassigned — a block turns
            away whoever is behind one today, which may not be who was behind it yesterday.
          </p>
        </div>

        {blocked.error && <Alert>{(blocked.error as Error).message}</Alert>}
        {blocked.isLoading && <Spinner label="Loading blocked addresses" />}

        {blocked.data && blocked.data.length === 0 && (
          <EmptyState title="Nobody is blocked" hint="Block an address from the table above." />
        )}

        {blocked.data && blocked.data.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[42rem] text-left text-sm">
              <thead className="text-ink-soft">
                <tr className="border-b border-line">
                  <th className="py-2 pr-4 font-semibold">Address</th>
                  <th className="py-2 pr-4 font-semibold">Why</th>
                  <th className="py-2 pr-4 font-semibold">Blocked by</th>
                  <th className="py-2 pr-4 font-semibold">When</th>
                  <th className="py-2 pr-4 font-semibold" />
                </tr>
              </thead>
              <tbody>
                {blocked.data.map((row) => (
                  <tr key={row.id} className="border-b border-line/60 align-top">
                    <td className="py-3 pr-4 font-mono text-xs text-ink">{row.ip}</td>
                    <td className="py-3 pr-4 text-ink">{row.reason || "—"}</td>
                    <td className="py-3 pr-4 break-all text-ink-soft">{row.blocked_by_email}</td>
                    <td className="whitespace-nowrap py-3 pr-4 text-ink-soft">
                      {formatDateTime(row.at)}
                    </td>
                    <td className="py-3 pr-4">
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={unblock.isPending}
                        onClick={() => unblock.mutate(row.id)}
                      >
                        Unblock
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </Section>
  );
}

// --- 4. Spam & abuse protection -----------------------------------------------------

function AbuseSection({ canEdit }: { canEdit: boolean }) {
  const { data, isLoading, error } = useQuery<AbusePolicy>({
    queryKey: ["abuse-policy"],
    queryFn: api.abusePolicy,
  });

  return (
    <Section
      id="abuse"
      title="Spam & abuse protection"
      blurb="What stops the visitor request form being used to spam an inbox or flood the
        desk. Saving a change here emails every other super admin, so nobody can quietly
        turn it down."
    >
      {error && <Alert>{(error as Error).message}</Alert>}
      {isLoading && <Spinner label="Loading spam settings" />}
      {data && <AbuseForm key={data.updated_at} data={data} canEdit={canEdit} />}
    </Section>
  );
}

function AbuseForm({ data, canEdit }: { data: AbusePolicy; canEdit: boolean }) {
  const queryClient = useQueryClient();
  const [failure, setFailure] = useState<string | null>(null);
  const [form, setForm] = useState({
    public_email_quota: String(data.public_email_quota),
    public_email_quota_minutes: String(data.public_email_quota_minutes),
    visitor_email_hourly_cap: String(data.visitor_email_hourly_cap),
    public_hourly_ceiling: String(data.public_hourly_ceiling),
    // Shown as a whole-number percentage; stored as a 0-1 fraction.
    quiet_percent: String(Math.round(data.public_ceiling_quiet_fraction * 100)),
    block_disposable_email: data.block_disposable_email,
    blocked_domains: data.blocked_email_domains_extra.join(", "),
  });

  const save = useMutation({
    mutationFn: (changes: Partial<AbusePolicy>) => api.updateAbusePolicy(changes),
    onSuccess: (fresh) => {
      setFailure(null);
      queryClient.setQueryData(["abuse-policy"], fresh);
    },
    onError: (saveError) =>
      setFailure(saveError instanceof Error ? saveError.message : "Could not save"),
  });

  const numbers = {
    public_email_quota: Number(form.public_email_quota),
    public_email_quota_minutes: Number(form.public_email_quota_minutes),
    visitor_email_hourly_cap: Number(form.visitor_email_hourly_cap),
    public_hourly_ceiling: Number(form.public_hourly_ceiling),
    quiet_percent: Number(form.quiet_percent),
  };
  const domains = form.blocked_domains
    .split(",")
    .map((d) => d.trim())
    .filter(Boolean);

  const problem = ((): string | null => {
    if (!Number.isInteger(numbers.public_email_quota) || numbers.public_email_quota < 0)
      return "The request limit must be zero or a whole number.";
    if (
      !Number.isInteger(numbers.public_email_quota_minutes) ||
      numbers.public_email_quota_minutes < 1 ||
      numbers.public_email_quota_minutes > data.max_email_quota_minutes
    )
      return `The time window must be between 1 and ${data.max_email_quota_minutes} minutes.`;
    if (
      !Number.isInteger(numbers.visitor_email_hourly_cap) ||
      numbers.visitor_email_hourly_cap < 0 ||
      numbers.visitor_email_hourly_cap > data.max_visitor_email_hourly_cap
    )
      return `The per-visitor email limit must be between 0 and ${data.max_visitor_email_hourly_cap}.`;
    if (
      !Number.isInteger(numbers.public_hourly_ceiling) ||
      numbers.public_hourly_ceiling < 0 ||
      numbers.public_hourly_ceiling > data.max_public_hourly_ceiling
    )
      return `The hourly ceiling must be between 0 and ${data.max_public_hourly_ceiling}.`;
    if (numbers.quiet_percent < 0 || numbers.quiet_percent > 100)
      return "The quiet threshold must be a percentage between 0 and 100.";
    return null;
  })();

  /** Only what actually moved, same reasoning as SiteForm: the audit log and the
   * super-admin alert should both say what changed, not restate the whole screen. */
  const changes: Partial<AbusePolicy> = {};
  if (numbers.public_email_quota !== data.public_email_quota)
    changes.public_email_quota = numbers.public_email_quota;
  if (numbers.public_email_quota_minutes !== data.public_email_quota_minutes)
    changes.public_email_quota_minutes = numbers.public_email_quota_minutes;
  if (numbers.visitor_email_hourly_cap !== data.visitor_email_hourly_cap)
    changes.visitor_email_hourly_cap = numbers.visitor_email_hourly_cap;
  if (numbers.public_hourly_ceiling !== data.public_hourly_ceiling)
    changes.public_hourly_ceiling = numbers.public_hourly_ceiling;
  const quietFraction = numbers.quiet_percent / 100;
  if (Math.round(quietFraction * 100) !== Math.round(data.public_ceiling_quiet_fraction * 100))
    changes.public_ceiling_quiet_fraction = quietFraction;
  if (form.block_disposable_email !== data.block_disposable_email)
    changes.block_disposable_email = form.block_disposable_email;
  const sortedDomains = [...domains].sort();
  const sortedExisting = [...data.blocked_email_domains_extra].sort();
  if (JSON.stringify(sortedDomains) !== JSON.stringify(sortedExisting))
    changes.blocked_email_domains_extra = domains;
  const dirty = Object.keys(changes).length > 0;

  const set = (key: keyof typeof form) => (value: string) =>
    setForm((current) => ({ ...current, [key]: value }));

  return (
    <Card className="space-y-6">
      <div className="grid gap-6 sm:grid-cols-2">
        <Field
          label="Visit requests per email address"
          hint="How many requests one address may send before it is refused. Resets after
            the time window below."
        >
          <span className="flex flex-wrap items-center gap-2">
            <NumberInput
              value={form.public_email_quota}
              unit="requests"
              low={0}
              high={999}
              disabled={!canEdit || save.isPending}
              onChange={set("public_email_quota")}
            />
            <span className="text-sm text-ink-soft">per</span>
            <NumberInput
              value={form.public_email_quota_minutes}
              unit="minutes"
              low={1}
              high={data.max_email_quota_minutes}
              disabled={!canEdit || save.isPending}
              onChange={set("public_email_quota_minutes")}
            />
          </span>
        </Field>

        <Field
          label="Emails per visitor, per hour"
          hint="Acknowledgement, badge and decision emails to the same visitor address.
            Staff notification email has its own, separate limit."
        >
          <NumberInput
            value={form.visitor_email_hourly_cap}
            unit="emails"
            low={0}
            high={data.max_visitor_email_hourly_cap}
            disabled={!canEdit || save.isPending}
            onChange={set("visitor_email_hourly_cap")}
          />
        </Field>

        <Field
          label="Total requests accepted per hour"
          hint="Across every address. The backstop for someone rotating addresses to get
            around the per-address limit above. 0 turns this off."
        >
          <NumberInput
            value={form.public_hourly_ceiling}
            unit="requests"
            low={0}
            high={data.max_public_hourly_ceiling}
            disabled={!canEdit || save.isPending}
            onChange={set("public_hourly_ceiling")}
          />
        </Field>

        <Field
          label="Go quiet before refusing"
          hint="Once requests reach this share of the ceiling above, the form keeps
            working but stops sending acknowledgement and approver emails -- inboxes are
            protected before requests start being turned away outright."
        >
          <NumberInput
            value={form.quiet_percent}
            unit="% of ceiling"
            low={0}
            high={100}
            disabled={!canEdit || save.isPending}
            onChange={set("quiet_percent")}
          />
        </Field>
      </div>

      <label
        className={`flex items-start gap-3 border-t border-line pt-4 ${canEdit ? "cursor-pointer" : ""}`}
      >
        <input
          type="checkbox"
          className="mt-0.5 h-5 w-5 shrink-0 rounded accent-brand-600 enabled:cursor-pointer"
          checked={form.block_disposable_email}
          disabled={!canEdit || save.isPending}
          onChange={(event) =>
            setForm((current) => ({ ...current, block_disposable_email: event.target.checked }))
          }
        />
        <span>
          <span className="font-semibold text-ink">Refuse throwaway email addresses</span>
          <span className="mt-1 block text-sm text-ink-soft">
            Known temporary-inbox services, such as Mailinator or Guerrilla Mail. A badge
            sent to one reaches nobody, so a request from one is refused up front.
          </span>
        </span>
      </label>

      <Field
        label="Also block these domains"
        hint="Comma-separated, on top of the built-in list. For the 'block one more today'
          case -- no code change needed."
      >
        <Input
          className="sm:max-w-lg"
          placeholder="example.com, another.example"
          value={form.blocked_domains}
          disabled={!canEdit || save.isPending}
          onChange={(event) => set("blocked_domains")(event.target.value)}
        />
      </Field>

      {failure && <Alert>{failure}</Alert>}
      {dirty && problem && <Alert>{problem}</Alert>}

      {canEdit && (
        <div className="flex flex-wrap items-center gap-3 border-t border-line pt-5">
          <Button
            type="button"
            disabled={!dirty || !!problem || save.isPending}
            onClick={() => save.mutate(changes)}
          >
            {save.isPending ? "Saving..." : "Save spam settings"}
          </Button>
          {dirty && !problem && <p className="text-sm text-ink-soft">Unsaved changes.</p>}
          <LastChanged by={data.updated_by_email} at={data.updated_at} />
        </div>
      )}
      {!canEdit && <LastChanged by={data.updated_by_email} at={data.updated_at} />}
    </Card>
  );
}

// --- 5. Email templates -------------------------------------------------------------

/** The words in every email this platform sends, editable without a redeploy.
 *
 * Super admin only, and hidden rather than disabled for everyone else — the same call as
 * the purge section below. There is no current value here a department admin came to look
 * up; these are the words the organisation says under its own name to people outside it.
 *
 * One accordion rather than a list of seven textareas: seven bodies on screen at once is
 * a page nobody reads, and the question somebody arrives with is about one email. */
function MailTemplateSection() {
  const { data, isLoading } = useQuery({
    queryKey: ["mail-templates"],
    queryFn: api.mailTemplates,
  });
  const [open, setOpen] = useState<string | null>(null);

  return (
    <Section
      id="templates"
      title="Email templates"
      blurb="Every email this platform sends, and what it says. Edits take effect on the next
        message — nothing is queued or cached. The double-braced names are filled in per
        message; the branded wrapper, the badge attachment and the reference code are added
        by the platform and cannot be removed from here."
    >
      {isLoading && <Spinner label="Loading email templates" />}
      {data?.map((template) => (
        <MailTemplateCard
          key={template.key}
          template={template}
          open={open === template.key}
          onToggle={() => setOpen(open === template.key ? null : template.key)}
        />
      ))}
    </Section>
  );
}

function MailTemplateCard({
  template,
  open,
  onToggle,
}: {
  template: MailTemplate;
  open: boolean;
  onToggle: () => void;
}) {
  const queryClient = useQueryClient();
  // Seeded from what is live, which is the override if there is one and the built-in if
  // not. That is the "keep the current mail in there" part: nobody starts from a blank
  // box, they start from what is going out today.
  const [subject, setSubject] = useState(template.subject);
  const [heading, setHeading] = useState(template.heading);
  const [body, setBody] = useState(template.body);
  const [failure, setFailure] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  const settled = (fresh: MailTemplate) => {
    setSubject(fresh.subject);
    setHeading(fresh.heading);
    setBody(fresh.body);
    setFailure(null);
    setSaved(true);
    void queryClient.invalidateQueries({ queryKey: ["mail-templates"] });
  };
  const failed = (error: unknown) => {
    setSaved(false);
    setFailure(error instanceof Error ? error.message : "The email could not be saved");
  };

  const save = useMutation({
    mutationFn: () => api.saveMailTemplate(template.key, { subject, heading, body }),
    onSuccess: settled,
    onError: failed,
  });
  const revert = useMutation({
    mutationFn: () => api.revertMailTemplate(template.key),
    onSuccess: settled,
    onError: failed,
  });

  const busy = save.isPending || revert.isPending;
  const changed =
    subject !== template.subject || heading !== template.heading || body !== template.body;

  return (
    <Card className="space-y-4">
      {/* The whole header is the toggle, not a chevron somebody has to aim at. */}
      <button
        type="button"
        className="flex w-full items-start justify-between gap-4 text-left"
        onClick={onToggle}
        aria-expanded={open}
      >
        <span className="min-w-0">
          <span className="block font-semibold text-ink">
            {template.label}
            {template.is_customised && (
              <span className="ml-2 rounded-full bg-lavender px-2 py-0.5 text-xs font-semibold text-brand">
                {/* The leading space is for the accessible name, not the layout -- the
                    margin handles the look, but a screen reader concatenates the two
                    spans and read "Approved, with the badgeedited" without it. */}
                {" edited"}
              </span>
            )}
          </span>
          <span className="mt-1 block text-sm text-ink-soft">{template.audience}</span>
        </span>
        <span className="shrink-0 text-sm text-ink-soft">{open ? "Close" : "Edit"}</span>
      </button>

      {open && (
        <div className="space-y-5 border-t border-line pt-5">
          <p className="max-w-prose text-sm text-ink-soft">{template.description}</p>

          <Field label="Subject" hint="One line. Appears in the recipient's inbox list.">
            <Input
              value={subject}
              disabled={busy}
              onChange={(event) => setSubject(event.target.value)}
            />
          </Field>

          <Field
            label="Heading"
            hint="The line at the top of the message, inside the branded wrapper."
          >
            <Input
              value={heading}
              disabled={busy}
              onChange={(event) => setHeading(event.target.value)}
            />
          </Field>

          <Field
            label="Body"
            hint="HTML. Keep it to paragraphs and bold — email clients are not browsers, and
              anything clever will render differently in each one."
          >
            <Textarea
              rows={10}
              className="font-mono text-[13px]"
              value={body}
              disabled={busy}
              onChange={(event) => setBody(event.target.value)}
            />
          </Field>

          <Placeholders template={template} />

          {failure && <Alert>{failure}</Alert>}
          {saved && !changed && <Alert tone="success">Saved. The next message uses it.</Alert>}

          <div className="flex flex-wrap gap-3">
            <Button type="button" disabled={busy || !changed} onClick={() => save.mutate()}>
              {save.isPending ? "Saving..." : "Save"}
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={busy || !template.is_customised}
              onClick={() => revert.mutate()}
            >
              {revert.isPending ? "Reverting..." : "Reset to the built-in template"}
            </Button>
          </div>

          <LastChanged by={template.updated_by_email} at={template.updated_at ?? ""} />
        </div>
      )}
    </Card>
  );
}

/** What may be dropped into this email, and which of them are words and which are
 * pre-built pieces. Worth the space: a save naming anything not on this list is refused,
 * and the alternative to showing them is a person guessing and getting a 422. */
function Placeholders({ template }: { template: MailTemplate }) {
  const words = template.placeholders.filter((name) => !template.blocks.includes(name));
  return (
    <div className="space-y-3 rounded-lg bg-lavender p-4 text-sm">
      <p className="text-ink-soft">
        <span className="font-semibold text-ink">Words you can drop in:</span>{" "}
        {words.map((name) => `{{${name}}}`).join("  ")}
      </p>
      {template.blocks.length > 0 && (
        <p className="text-ink-soft">
          <span className="font-semibold text-ink">Pre-built pieces:</span>{" "}
          {template.blocks.map((name) => `{{${name}}}`).join("  ")} — the platform builds
          these, and each one disappears on a message that has nothing to put in it.
        </p>
      )}
      {template.required.length > 0 && (
        <p className="text-ink-soft">
          <span className="font-semibold text-ink">Must be kept:</span>{" "}
          {template.required.map((name) => `{{${name}}}`).join("  ")} — this email does not
          work without it, so a save that drops it is refused.
        </p>
      )}
    </div>
  );
}

// --- 5b. Email delivery log ---------------------------------------------------------

const MAIL_TONES: Record<MailStatus, string> = {
  sent: "bg-emerald-50 text-emerald-800",
  failed: "bg-rose-50 text-rose-800",
  skipped: "bg-amber-50 text-amber-900",
  queued: "bg-lavender text-ink-soft",
};

const MAIL_MEANING: Record<MailStatus, string> = {
  sent: "Handed to the provider, which accepted it.",
  failed: "The provider refused it, or the connection did. The reason is on the row.",
  skipped: "The platform declined to send: a rate cap, or no provider configured.",
  queued: "Still in flight — or the process stopped while it was.",
};

/** The statuses that get a row here. "sent" is deliberately not one of them: a
 * successful send is one row per visitor per visit, which is thousands of rows nobody
 * reads and which bury the handful this screen exists for. Its tile keeps the count, so
 * "is anything getting out at all" is still answerable at a glance. */
const LISTED = ["failed", "skipped", "queued"] as const;
type Listed = (typeof LISTED)[number];

/** What became of the mail this platform sent: the messages that did not arrive, listed,
 * and the ones that did, counted.
 *
 * This exists because a failure had nowhere to surface. Delivery is a background task
 * nothing waits on — correctly, since no visitor should wait for a mail server — so a
 * badge that never arrived left a line in the server log and nothing anybody
 * administering the platform could reach. "The visitor says they got nothing" was
 * unanswerable from inside the product.
 *
 * The three listed statuses are the point, and they are three rather than one because a
 * rate cap declining a send and a provider refusing one are different problems with
 * different fixes, and both used to read as silence. */
function MailLogSection() {
  const [status, setStatus] = useState<Listed>("failed");
  const [page, setPage] = useState(1);
  const pageSize = 25;

  const { data, isFetching } = useQuery({
    queryKey: ["mail-log", status, page],
    queryFn: () => api.mailLog({ status, page, page_size: pageSize }),
    // Failures arrive while somebody is looking at this screen, which is the whole
    // reason they came to it.
    refetchInterval: 20000,
  });

  const counts = data?.counts;

  return (
    <Section
      id="delivery"
      title="Email delivery"
      blurb="What became of the mail this platform sent, newest first. Only the messages that
        did not arrive are listed — a successful send is counted in the first tile and nothing
        more. Rows are kept for 90 days and then deleted automatically, each one names a real
        mailbox, and there is no way to edit or remove one: it is the record of what actually
        happened."
    >
      <Card className="space-y-5">
        <div className="grid gap-3 sm:grid-cols-4">
          {/* Not a button, because there is no list of sent mail to filter to. The
              number is the whole answer this tile has to give. */}
          <div title={MAIL_MEANING.sent} className="rounded-xl border border-line px-4 py-3">
            <span className="block text-2xl font-bold text-ink">{counts?.sent ?? "—"}</span>
            <span className="block text-sm text-ink-soft">sent</span>
          </div>
          {LISTED.map((name) => (
            <button
              key={name}
              type="button"
              onClick={() => {
                setStatus(name);
                setPage(1);
              }}
              title={MAIL_MEANING[name]}
              className={cn(
                "rounded-xl border px-4 py-3 text-left",
                status === name ? "border-brand" : "border-line",
              )}
            >
              <span className="block text-2xl font-bold text-ink">
                {counts?.[name] ?? "—"}
              </span>
              <span className="block text-sm capitalize text-ink-soft">{name}</span>
            </button>
          ))}
        </div>

        <p className="text-sm text-ink-soft">
          Showing {status}. {MAIL_MEANING[status]}
        </p>

        {isFetching && !data && <Spinner label="Loading the delivery log" />}

        {data && data.items.length === 0 && (
          <EmptyState
            title={`Nothing ${status}`}
            hint="Which is the answer you wanted, if you came here looking for failures."
          />
        )}

        {data && data.items.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[46rem] text-left text-sm">
              <thead className="text-ink-soft">
                <tr className="border-b border-line">
                  <th className="py-2 pr-4 font-semibold">When</th>
                  <th className="py-2 pr-4 font-semibold">To</th>
                  <th className="py-2 pr-4 font-semibold">Subject</th>
                  <th className="py-2 pr-4 font-semibold">Status</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((row) => (
                  <tr key={row.id} className="border-b border-line/60 align-top">
                    <td className="whitespace-nowrap py-3 pr-4 text-ink-soft">
                      {formatDateTime(row.at)}
                    </td>
                    <td className="py-3 pr-4">
                      <span className="block break-all text-ink">{row.to}</span>
                      {row.cc.length > 0 && (
                        <span className="block break-all text-xs text-ink-soft">
                          cc {row.cc.join(", ")}
                        </span>
                      )}
                    </td>
                    <td className="py-3 pr-4">
                      <span className="block text-ink">{row.subject}</span>
                      {/* The error is the reason this screen exists, so it is on the row
                          rather than behind a click. */}
                      {row.error && (
                        <span className="mt-1 block break-words text-xs text-rose-700">
                          {row.error}
                        </span>
                      )}
                      {row.attachments > 0 && (
                        <span className="mt-1 block text-xs text-ink-soft">
                          {row.attachments} attachment{row.attachments === 1 ? "" : "s"}
                        </span>
                      )}
                    </td>
                    <td className="py-3 pr-4">
                      <span
                        className={cn(
                          "inline-block rounded-full px-2.5 py-1 text-xs font-semibold capitalize",
                          MAIL_TONES[row.status],
                        )}
                      >
                        {row.status}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {data && (
          <Pagination
            page={data.page}
            pageSize={data.page_size}
            total={data.total}
            busy={isFetching}
            onPage={setPage}
          />
        )}
      </Card>
    </Section>
  );
}

// --- 6. Delete visit records -------------------------------------------------------

/** Deleting visit records for a window of days, which nothing else on this platform
 * does -- the photo sweep above deletes a visitor's photograph and keeps the record.
 *
 * It exists because a deployment gets tested before it goes live, and a rehearsal
 * request is indistinguishable from a real one on every other screen: there is no "this
 * was a test" flag to filter on, and adding one would put a lie in the register.
 *
 * Super admin only, and hidden rather than disabled for everyone else -- unlike the rest
 * of this page, where the current value is the answer a department admin came for. There
 * is no value here to read, only a button that destroys records. */
function PurgeSection() {
  const queryClient = useQueryClient();
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [typed, setTyped] = useState("");
  const [failure, setFailure] = useState<string | null>(null);
  const [result, setResult] = useState<{ deleted: number; blobs_deleted: number } | null>(null);

  // ISO dates compare correctly as strings, which is the whole reason these are held as
  // strings rather than Date objects.
  const valid = Boolean(from && to && to >= from);

  // What the window currently holds, so nobody types two dates and finds out afterwards.
  // The same route the audit log pages through, asked for one row and read for its total.
  const { data: preview, isFetching } = useQuery({
    queryKey: ["purge-preview", from, to],
    queryFn: () => api.listSubmissions({ date_from: from, date_to: to, page_size: 1 }),
    enabled: valid,
  });

  const purge = useMutation({
    mutationFn: () => api.purgeSubmissions(from, to),
    onSuccess: (fresh) => {
      setFailure(null);
      setResult(fresh);
      setTyped("");
      // Everything: the rows leave the requests list, the audit tiles, today's panel and
      // the calendar at once, and any of those left cached is a record the screen still
      // shows and the database no longer has.
      void queryClient.invalidateQueries();
    },
    onError: (purgeError) =>
      setFailure(purgeError instanceof Error ? purgeError.message : "The deletion could not run"),
  });

  const total = preview?.total ?? 0;

  return (
    <Section
      id="purge"
      title="Delete visit records"
      blurb="For clearing out the requests a rehearsal left behind. This deletes the records
        themselves — the visitor, their answers, their photograph and their badge — for every
        request created between the two dates. It cannot be undone."
    >
      <Card className="space-y-5">
        <div className="flex flex-wrap items-start gap-4">
          {/* Native date inputs: the browser already knows how to render a calendar in
              the visitor's own locale, and the value it produces is the ISO string the
              API wants. `showPicker` on click opens that calendar from anywhere in the
              field rather than only from the small icon at its right edge, which is the
              part people miss and then type a date by hand into instead. */}
          <Field label="From" hint="">
            <Input
              type="date"
              className="sm:max-w-[12rem]"
              value={from}
              max={to || undefined}
              disabled={purge.isPending}
              onClick={(event) => event.currentTarget.showPicker?.()}
              onChange={(event) => {
                setFrom(event.target.value);
                setTyped("");
              }}
            />
          </Field>
          <Field label="To" hint="">
            <Input
              type="date"
              className="sm:max-w-[12rem]"
              value={to}
              min={from || undefined}
              disabled={purge.isPending}
              onClick={(event) => event.currentTarget.showPicker?.()}
              onChange={(event) => {
                setTo(event.target.value);
                setTyped("");
              }}
            />
          </Field>
        </div>

        {from && to && !valid && <Alert>The second date must not be before the first.</Alert>}

        {valid && (
          <p className="text-sm text-ink-soft">
            {isFetching
              ? "Counting..."
              : `${total} record${total === 1 ? "" : "s"} in that window, counted by the day the request was made.`}
          </p>
        )}

        {valid && total > 0 && (
          <div className="space-y-4 border-t border-line pt-5">
            {/* A typed word, not a second click. The dates are the easy half to get
                wrong -- a slip of a year deletes the live register -- and a confirm
                dialog is dismissed by the same reflex that set the wrong year. */}
            <Field
              label="Type DELETE to confirm"
              hint="Permanent. There is no undo, and nothing is exported first."
            >
              <Input
                className="sm:max-w-[12rem]"
                value={typed}
                placeholder="DELETE"
                disabled={purge.isPending}
                onChange={(event) => setTyped(event.target.value)}
              />
            </Field>
            <Button
              type="button"
              variant="outline"
              disabled={typed !== "DELETE" || purge.isPending}
              onClick={() => purge.mutate()}
            >
              {purge.isPending ? "Deleting..." : `Delete ${total} record${total === 1 ? "" : "s"}`}
            </Button>
          </div>
        )}

        {result && (
          <Alert tone="info">
            Deleted {result.deleted} record{result.deleted === 1 ? "" : "s"} and{" "}
            {result.blobs_deleted} stored file{result.blobs_deleted === 1 ? "" : "s"}. The
            deletion is in the audit log with your name on it.
          </Alert>
        )}
        {failure && <Alert>{failure}</Alert>}
      </Card>
    </Section>
  );
}
