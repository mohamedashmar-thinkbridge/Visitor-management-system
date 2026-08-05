"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Alert, Button, Card, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import type { NotificationSettings, PhotoPolicy } from "@/lib/types";
import { useSession } from "@/lib/use-session";
import { formatDateTime } from "@/lib/utils";

/** The two cross-department policies on one screen: which emails go out, and how long
 * a visitor's photograph is kept. They were a page each under /admin, which put them
 * behind a nav item a department admin never saw -- and a department admin is exactly
 * who asks why an alert never arrived or why a photograph has gone.
 *
 * Both roles read; only a super admin writes, which is what the API has always
 * enforced. Rather than hide the controls from a department admin, they are shown
 * disabled: "you cannot change this" is more use than an empty page, and the answer
 * they came for is the current value.
 *
 * ponytail: one route with two sections rather than tabs. Two sections fit on a
 * screen; a tab bar is state to hold and a URL to keep in sync for no gain. */
export default function SettingsPage() {
  const { user } = useSession();
  const canEdit = user?.role === "super_admin";

  return (
    <div className="space-y-8">
      <header>
        <h1 className="text-2xl font-bold">Settings</h1>
        <p className="mt-1 max-w-3xl text-ink-soft">
          Platform-wide policy: the automated emails a visit sends, and how long visitor
          photographs are kept.
        </p>
      </header>

      {!canEdit && (
        <Alert tone="info">
          These are read-only for you. Only a super admin can change platform policy — ask
          yours if a setting below is wrong.
        </Alert>
      )}

      <NotificationsSection canEdit={canEdit} />
      <PhotosSection canEdit={canEdit} />
    </div>
  );
}

/** One row per email the platform can send, in the order a visit actually happens.
 * Written out rather than derived from the object's keys: the order is the story,
 * and the wording is what makes a toggle safe to flip. */
const TOGGLES: {
  key: keyof NotificationSettings;
  title: string;
  who: string;
  body: string;
}[] = [
  {
    key: "notify_visitor_on_request",
    title: "Request received",
    who: "To the visitor",
    body: "A thank-you with their reference code and a pending-approval status, sent the moment they submit the form. Without it they have no code to check their status or check themselves in with.",
  },
  {
    key: "notify_department_admins",
    title: "New request waiting",
    who: "To the department's approvers",
    body: "A nudge to go and review it. The request appears on their Requests dashboard whether this is on or not.",
  },
  {
    key: "notify_super_admins",
    title: "New request waiting",
    who: "To super admins",
    body: "The same nudge, for every request in the building. Off by default — the dashboard already shows them all.",
  },
  {
    key: "notify_visitor_on_decision",
    title: "Approved or declined",
    who: "To the visitor",
    body: "On approval: the badge as a PDF attachment, who approved it, and any note they left. On rejection: the reason.",
  },
];

function NotificationsSection({ canEdit }: { canEdit: boolean }) {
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
    <section className="space-y-4">
      <div>
        <h2 className="text-lg font-bold">Notifications</h2>
        <p className="mt-1 max-w-3xl text-sm text-ink-soft">
          Which emails the platform sends as a visit moves from request to badge. Turning one
          off changes nothing on the dashboards — a request still arrives there either way.
        </p>
      </div>

      {failure && <Alert>{failure}</Alert>}
      {error && <Alert>{(error as Error).message}</Alert>}
      {isLoading && <Spinner label="Loading notification settings" />}

      {data && !data.email_configured && (
        <Alert tone="warning">
          No mail provider key is configured, so nothing will actually be sent — messages are
          written to the server log instead. Set <span className="font-mono">RESEND_API_KEY</span> or{" "}
          <span className="font-mono">SENDGRID_API_KEY</span> to start delivering these.
        </Alert>
      )}

      {data && (
        <Card className="divide-y divide-line p-0">
          {TOGGLES.map((toggle) => {
            const on = data[toggle.key] as boolean;
            return (
              <label
                key={toggle.key}
                className={cnRow(canEdit)}
              >
                {/* Native checkbox, styled. accent-color gets the brand purple on the
                    box the platform already knows how to make accessible. */}
                <input
                  type="checkbox"
                  className="mt-1 h-5 w-5 shrink-0 rounded accent-brand-600 enabled:cursor-pointer"
                  checked={on}
                  disabled={!canEdit || update.isPending}
                  onChange={(event) => update.mutate({ [toggle.key]: event.target.checked })}
                />
                <span className="min-w-0">
                  <span className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-ink">{toggle.title}</span>
                    <span className="rounded-full bg-lavender px-2.5 py-0.5 text-xs font-semibold text-ink-soft">
                      {toggle.who}
                    </span>
                  </span>
                  <span className="mt-1 block text-sm text-ink-soft">{toggle.body}</span>
                </span>
              </label>
            );
          })}
        </Card>
      )}

      {data?.updated_by_email && (
        <p className="text-sm text-ink-soft">
          Last changed by {data.updated_by_email} on {formatDateTime(data.updated_at)}.
        </p>
      )}
    </section>
  );
}

/** A row is only a pointer when it does something. */
function cnRow(canEdit: boolean) {
  return canEdit
    ? "flex cursor-pointer items-start gap-4 p-5 transition-colors hover:bg-lavender/40"
    : "flex items-start gap-4 p-5";
}

/** Photo size and retention.
 *
 * Deliberately two controls and one switch. Retention is the one that destroys data, so
 * it is the one that gets the explanation and the confirmation. */
function PhotosSection({ canEdit }: { canEdit: boolean }) {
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
    <section className="space-y-4">
      <div>
        <h2 className="text-lg font-bold">Photos and retention</h2>
        <p className="mt-1 max-w-3xl text-sm text-ink-soft">
          How large a visitor&apos;s photograph may be, and how long the platform keeps it. A
          photograph of a person is personal data — the retention window below is what the
          platform can point at when somebody asks how long it is held.
        </p>
      </div>

      {failure && <Alert>{failure}</Alert>}
      {error && <Alert>{(error as Error).message}</Alert>}
      {isLoading && <Spinner label="Loading photo policy" />}

      {data && (
        <>
          {/* Keyed on the saved value so each card remounts when the server confirms a
              change, which resets its input box. The alternative is an effect that
              setStates on every server response, and that cascades a render per keystroke
              round-trip. */}
          <RetentionCard
            key={`retention-${data.retention_days}`}
            data={data}
            save={save}
            purge={purge}
            purged={purged}
            canEdit={canEdit}
          />
          <SizeCard key={`size-${data.max_photo_kb}`} data={data} save={save} canEdit={canEdit} />
        </>
      )}

      {data?.updated_by_email && (
        <p className="text-sm text-ink-soft">
          Last changed by {data.updated_by_email} on {formatDateTime(data.updated_at)}.
        </p>
      )}
    </section>
  );
}

type Save = ReturnType<typeof useMutation<PhotoPolicy, Error, Partial<PhotoPolicy>>>;
type Purge = ReturnType<typeof useMutation<PhotoPolicy, Error, void>>;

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
      <div>
        <h3 className="font-semibold text-ink">Retention</h3>
        <p className="mt-1 text-sm text-ink-soft">
          Photographs and printed badges are deleted once a visit record is older than this.
          The visit record itself is kept — who visited, when, which department approved it —
          so the register stays complete without holding on to anyone&apos;s face.
        </p>
      </div>

      <div className="flex flex-wrap items-end gap-3">
        <label className="block">
          <span className="mb-1 block text-sm font-semibold text-ink">Keep photographs for</span>
          <span className="flex items-center gap-2">
            <input
              type="number"
              inputMode="numeric"
              min={data.min_retention_days}
              max={data.max_retention_days}
              value={days}
              disabled={!canEdit || save.isPending || !data.purge_enabled}
              onChange={(event) => setDays(event.target.value)}
              className="h-11 w-28 rounded-lg border border-line px-3 text-ink disabled:bg-lavender disabled:text-ink-soft"
            />
            <span className="text-sm text-ink-soft">days</span>
          </span>
        </label>
        {canEdit && (
          <Button
            type="button"
            disabled={!changed || save.isPending || !data.purge_enabled}
            onClick={() => save.mutate({ retention_days: parsed })}
          >
            {save.isPending ? "Saving..." : "Save"}
          </Button>
        )}
      </div>

      {!valid && days !== "" && (
        <Alert>
          Enter a whole number of days between {data.min_retention_days} and{" "}
          {data.max_retention_days}. A badge carries the visitor&apos;s photograph, so same-day
          deletion would break check-in — turn retention off below if that is what you want.
        </Alert>
      )}

      {shortening && (
        <Alert tone="warning">
          Saving this shortens the window from {data.retention_days} to {parsed} days. The next
          sweep will permanently delete photographs that are currently kept. This cannot be
          undone.
        </Alert>
      )}

      <label className={`flex items-start gap-3 border-t border-line pt-4 ${canEdit ? "cursor-pointer" : ""}`}>
        <input
          type="checkbox"
          className="mt-1 h-5 w-5 shrink-0 rounded accent-brand-600 enabled:cursor-pointer"
          checked={data.purge_enabled}
          disabled={!canEdit || save.isPending}
          onChange={(event) => save.mutate({ purge_enabled: event.target.checked })}
        />
        <span>
          <span className="font-semibold text-ink">Delete photographs automatically</span>
          <span className="mt-1 block text-sm text-ink-soft">
            Off keeps every photograph for as long as its visit record exists. Choose this only
            if something requires it — an indefinitely kept image of a visitor is the harder
            position to defend.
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
      <div>
        <h3 className="font-semibold text-ink">Size limit</h3>
        <p className="mt-1 text-sm text-ink-soft">
          The largest a stored photograph may be. Visitors are not asked to resize anything —
          the browser shrinks the photo to fit before uploading, and the server re-encodes what
          it receives. Lower it to save storage; there is little visible difference on a badge
          above about 300KB.
        </p>
      </div>

      <div className="flex flex-wrap items-end gap-3">
        <label className="block">
          <span className="mb-1 block text-sm font-semibold text-ink">Maximum photo size</span>
          <span className="flex items-center gap-2">
            <input
              type="number"
              inputMode="numeric"
              min={32}
              max={data.max_photo_kb_ceiling}
              value={kb}
              disabled={!canEdit || save.isPending}
              onChange={(event) => setKb(event.target.value)}
              className="h-11 w-28 rounded-lg border border-line px-3 text-ink disabled:bg-lavender disabled:text-ink-soft"
            />
            <span className="text-sm text-ink-soft">KB</span>
          </span>
        </label>
        {canEdit && (
          <Button
            type="button"
            disabled={!changed || save.isPending}
            onClick={() => save.mutate({ max_photo_kb: parsed })}
          >
            {save.isPending ? "Saving..." : "Save"}
          </Button>
        )}
      </div>

      {!valid && kb !== "" && (
        <Alert>Enter a whole number between 32 and {data.max_photo_kb_ceiling} KB.</Alert>
      )}

      <p className="border-t border-line pt-4 text-sm text-ink-soft">
        {data.max_photo_kb_ceiling}KB is the ceiling and cannot be raised from this screen. JPEG
        and PNG are the only formats accepted; every upload is decoded and re-encoded by the
        server, so what is stored is an image the platform produced rather than the file it was
        handed.
      </p>
    </Card>
  );
}
