"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, Printer } from "lucide-react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { useState } from "react";

import {
  Alert,
  Button,
  Card,
  FieldError,
  Input,
  Label,
  Spinner,
  StatusBadge,
  Textarea,
} from "@/components/ui";
import { absoluteUrl, api } from "@/lib/api";
import { isVisible, ordered } from "@/lib/rhf-rules";
import type { FieldDef, Submission } from "@/lib/types";
import { formatDateTime, formatMinutes } from "@/lib/utils";
import { useSession } from "@/lib/use-session";

/** Offered on approval. The custom box handles anything else. */
const DURATION_CHOICES = [30, 60, 120, 240, 480];

export default function SubmissionDetailPage() {
  const { id } = useParams<{ id: string }>();
  const justCreated = useSearchParams().get("created") === "1";
  const { canApprove } = useSession();
  const queryClient = useQueryClient();
  const [note, setNote] = useState("");
  const [allowedMinutes, setAllowedMinutes] = useState(120);
  const [actionError, setActionError] = useState<string | null>(null);

  const { data: submission, isLoading, error } = useQuery<Submission>({
    queryKey: ["submission", id],
    queryFn: () => api.getSubmission(id),
  });

  const review = useMutation({
    mutationFn: ({ decision }: { decision: "approve" | "reject" }) =>
      decision === "approve" ? api.approve(id, note, allowedMinutes) : api.reject(id, note),
    onSuccess: (updated) => {
      queryClient.setQueryData(["submission", id], updated);
      queryClient.invalidateQueries({ queryKey: ["submissions"] });
      setActionError(null);
    },
    onError: (mutationError) =>
      setActionError(mutationError instanceof Error ? mutationError.message : "Action failed"),
  });

  if (isLoading) return <Spinner label="Loading submission" />;
  if (error) return <Alert>{(error as Error).message}</Alert>;
  if (!submission) return null;

  // The API has already decided this user may see the record; a department admin
  // reaching this page is by definition an admin of its department.
  const canReview = canApprove && submission.status === "pending";
  const shown = ordered(submission.template_snapshot).filter((field) =>
    isVisible(field, submission.data),
  );

  return (
    <div className="space-y-6">
      <div>
        <Link href="/submissions" className="text-sm font-semibold text-brand-600 hover:underline">
          ← All requests
        </Link>
        <div className="mt-2 flex flex-wrap items-center gap-3">
          <h1 className="text-2xl font-bold">{submission.template_name}</h1>
          <StatusBadge status={submission.status} />
          {submission.department_name && (
            <span className="rounded-full bg-brand-50 px-3 py-1 text-xs font-bold uppercase tracking-wide text-brand-700">
              {submission.department_name}
            </span>
          )}
        </div>
        <p className="mt-1 text-sm text-ink-soft">
          {submission.source === "public"
            ? "Requested by the visitor through the portal"
            : "Registered by staff"}
          {submission.submitted_by_email ? ` · ${submission.submitted_by_email}` : ""} ·{" "}
          {formatDateTime(submission.created_at)}
        </p>
        {submission.requested_approver_name && (
          <p className="mt-1 text-sm text-ink-soft">
            The visitor asked for <strong>{submission.requested_approver_name}</strong>. Any admin of{" "}
            {submission.department_name ?? "the department"} can decide.
          </p>
        )}
        {submission.scheduled_at && (
          <p className="mt-1 text-sm text-ink-soft">
            Expected {formatDateTime(submission.scheduled_at)}
          </p>
        )}
      </div>

      {justCreated && submission.status === "pending" && (
        <Alert tone="success">
          Request submitted. An acknowledgement email has been sent and the department will review
          it.
        </Alert>
      )}

      {/* Rendered from the submission's own snapshot -- editing the template
          later cannot change what is shown here. Conditional fields are filtered
          against the answers *on this record*, so a visitor who said "no
          electronics" does not get an empty Electronic Items table pinned to their
          request, and a reviewer is not left wondering whether it failed to load. */}
      <Card className="space-y-5">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-ink-soft">Details</h2>
        <dl className="grid gap-5 sm:grid-cols-2">
          {shown
            .filter((field) => field.type !== "group")
            .map((field) => (
              <ValueRow key={field.key} field={field} value={submission.data[field.key]} />
            ))}
        </dl>

        {shown
          .filter((field) => field.type === "group")
          .map((field) => (
            <GroupTable
              key={field.key}
              field={field}
              rows={(submission.data[field.key] as Record<string, unknown>[]) ?? []}
            />
          ))}
      </Card>

      {submission.status !== "pending" && (
        <Card className="space-y-2">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-ink-soft">Review</h2>
          <p className="text-sm text-ink-soft">
            {submission.status === "approved" ? "Approved" : "Rejected"} by{" "}
            {submission.reviewed_by_email ?? "an administrator"}
            {submission.reviewed_at ? ` on ${formatDateTime(submission.reviewed_at)}` : ""}
          </p>
          {submission.review_note && <p className="text-ink">{submission.review_note}</p>}
        </Card>
      )}

      {submission.badge_blob_path && <BadgePanel submissionId={submission.id} />}

      {submission.status === "approved" && <VisitTrail submission={submission} />}

      {canReview && (
        <Card className="space-y-4">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-ink-soft">Decision</h2>
          {actionError && <Alert>{actionError}</Alert>}

          <div>
            <Label htmlFor="allowed">Time allowed on site</Label>
            <p className="mt-0.5 text-sm text-ink-soft">
              Counts from the moment reception scans the badge in. Reception is alerted when it runs
              out, and can extend it.
            </p>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              {DURATION_CHOICES.map((choice) => (
                <button
                  key={choice}
                  type="button"
                  onClick={() => setAllowedMinutes(choice)}
                  aria-pressed={allowedMinutes === choice}
                  className={
                    allowedMinutes === choice
                      ? "rounded-full bg-brand-600 px-4 py-2 text-sm font-semibold text-white"
                      : "rounded-full bg-lavender-200 px-4 py-2 text-sm font-semibold text-brand-700 hover:bg-brand-100"
                  }
                >
                  {formatMinutes(choice)}
                </button>
              ))}
              <label className="flex items-center gap-2 text-sm text-ink-soft">
                <span className="sr-only sm:not-sr-only">Custom</span>
                <Input
                  id="allowed"
                  type="number"
                  min={5}
                  max={1440}
                  step={5}
                  className="h-11 w-24"
                  value={allowedMinutes}
                  onChange={(event) => setAllowedMinutes(Number(event.target.value))}
                />
                min
              </label>
            </div>
          </div>

          <div>
            <Label htmlFor="note">Note (optional)</Label>
            <Textarea
              id="note"
              rows={3}
              className="mt-1.5"
              placeholder="Visible to the visitor on rejection, and stored on the record."
              value={note}
              onChange={(event) => setNote(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-3 sm:flex-row">
            <Button
              onClick={() => review.mutate({ decision: "approve" })}
              disabled={review.isPending || allowedMinutes < 5}
            >
              {review.isPending ? "Working..." : "Approve and issue badge"}
            </Button>
            <Button
              variant="danger"
              onClick={() => review.mutate({ decision: "reject" })}
              disabled={review.isPending}
            >
              Reject
            </Button>
          </div>
        </Card>
      )}
    </div>
  );
}

/** What happened on site, once the badge exists: nothing yet, in, or in and out. */
function VisitTrail({ submission }: { submission: Submission }) {
  return (
    <Card className="space-y-3">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-ink-soft">On site</h2>
      {submission.allowed_minutes && (
        <p className="text-sm text-ink-soft">
          Allowed {formatMinutes(submission.allowed_minutes)} from check-in.
        </p>
      )}
      {submission.checked_in_at ? (
        <dl className="grid gap-4 sm:grid-cols-2">
          <div>
            <dt className="text-xs font-semibold uppercase tracking-wide text-ink-soft">
              Checked in
            </dt>
            <dd className="mt-1 text-ink">
              {formatDateTime(submission.checked_in_at)}
              {submission.checked_in_by_email ? ` by ${submission.checked_in_by_email}` : ""}
            </dd>
          </div>
          <div>
            <dt className="text-xs font-semibold uppercase tracking-wide text-ink-soft">
              {submission.checked_out_at ? "Checked out" : "Due out"}
            </dt>
            <dd className="mt-1 text-ink">
              {submission.checked_out_at
                ? `${formatDateTime(submission.checked_out_at)}${
                    submission.checked_out_by_email ? ` by ${submission.checked_out_by_email}` : ""
                  }`
                : submission.due_at
                  ? formatDateTime(submission.due_at)
                  : "—"}
            </dd>
          </div>
        </dl>
      ) : (
        <p className="text-sm text-ink-soft">
          Not checked in yet. Reception scans the badge QR on arrival.
        </p>
      )}
    </Card>
  );
}

function ValueRow({ field, value }: { field: FieldDef; value: unknown }) {
  return (
    <div>
      <dt className="text-xs font-semibold uppercase tracking-wide text-ink-soft">{field.label}</dt>
      <dd className="mt-1 text-ink">
        {field.type === "image" && value ? (
          <PrivateImage path={String(value)} alt={field.label} />
        ) : value === null || value === undefined || value === "" ? (
          <span className="text-ink-soft">—</span>
        ) : typeof value === "boolean" ? (
          // "true" is a serialisation detail, not an answer anyone gave.
          value ? "Yes" : "No"
        ) : (
          String(value)
        )}
      </dd>
    </div>
  );
}

function GroupTable({ field, rows }: { field: FieldDef; rows: Record<string, unknown>[] }) {
  const children = ordered(field.fields ?? []);
  return (
    <div>
      <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-soft">{field.label}</h3>
      {rows.length === 0 ? (
        <p className="mt-1 text-sm text-ink-soft">None declared.</p>
      ) : (
        <div className="mt-2 overflow-x-auto rounded-lg border border-line">
          <table className="w-full text-left text-sm">
            <thead className="bg-lavender text-xs uppercase tracking-wide text-ink-soft">
              <tr>
                {children.map((child) => (
                  <th key={child.key} className="px-3 py-2 font-semibold">
                    {child.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, index) => (
                <tr key={index} className="border-t border-line">
                  {children.map((child) => (
                    <td key={child.key} className="px-3 py-2">
                      {row[child.key] == null || row[child.key] === "" ? (
                        <span className="text-ink-soft">—</span>
                      ) : (
                        String(row[child.key])
                      )}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/** Stored files are private; fetch a short-lived signed URL to display one. */
function PrivateImage({ path, alt }: { path: string; alt: string }) {
  const { data, error } = useQuery({
    queryKey: ["file-url", path],
    queryFn: () => api.fileUrl(path),
    staleTime: 4 * 60_000, // below the 5-minute signed-URL lifetime (SAS_TTL_MINUTES)
  });

  if (error) return <span className="text-sm text-ink-soft">Image unavailable</span>;
  if (!data) return <div className="h-32 w-24 animate-pulse rounded-lg bg-lavender-200" />;
  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={absoluteUrl(data.url)}
      alt={alt}
      className="h-32 w-24 rounded-lg border border-line object-cover"
    />
  );
}

/** The issued badge, shown rather than linked.
 *
 * An administrator checking a record wants to see what the visitor is holding --
 * the photo, the name, the validity window -- without opening a blank tab and
 * losing their place. Print is here too, since a visitor who lost their badge is
 * the reason anyone opens this. */
function BadgePanel({ submissionId }: { submissionId: string }) {
  const { data, error } = useQuery({
    queryKey: ["badge-url", submissionId],
    queryFn: () => api.badgeUrl(submissionId),
    // Refetch before the SAS URL expires, or the <img> silently 403s.
    staleTime: 4 * 60_000, // below the 5-minute signed-URL lifetime (SAS_TTL_MINUTES)
  });

  const url = data ? absoluteUrl(data.url) : null;

  return (
    <Card className="space-y-4">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-ink-soft">Badge</h2>

      {error ? (
        <FieldError>{(error as Error).message}</FieldError>
      ) : (
        <div className="flex flex-col gap-5 sm:flex-row sm:items-start">
          {url ? (
            /* eslint-disable-next-line @next/next/no-img-element */
            <img
              src={url}
              alt="The visitor badge issued for this visit"
              className="w-full max-w-[17rem] rounded-lg border border-line"
            />
          ) : (
            <div className="aspect-[620/940] w-full max-w-[17rem] animate-pulse rounded-lg bg-lavender-200" />
          )}

          <div className="space-y-3 sm:flex-1">
            <p className="text-sm text-ink-soft">
              The QR carries a signed check-in link. Reception scans it on arrival — a copy of it
              cannot be used twice, and an edited one will not verify.
            </p>
            <div className="flex flex-wrap gap-2">
              <Button
                variant="secondary"
                size="sm"
                disabled={!url}
                onClick={() => url && printImage(url)}
              >
                <Printer className="h-4 w-4" />
                Print
              </Button>
              {/* No separate Download button: `download` is ignored on a
                  cross-origin href, which the API and the blob store both are, so
                  it would silently navigate instead. Open it and save from there. */}
              <Button
                variant="outline"
                size="sm"
                disabled={!url}
                onClick={() => url && window.open(url, "_blank", "noopener")}
              >
                <ExternalLink className="h-4 w-4" />
                Open full size
              </Button>
            </div>
            <p className="text-xs text-ink-soft">
              Links are time-limited. The visitor also received their own copy by email.
            </p>
          </div>
        </div>
      )}
    </Card>
  );
}

/** Print just the badge. A hidden iframe rather than window.print() on the page,
 * which would print the whole record around it. */
function printImage(url: string) {
  const frame = document.createElement("iframe");
  frame.style.cssText = "position:fixed;width:0;height:0;border:0;visibility:hidden";
  frame.srcdoc = `<style>@page{margin:8mm}img{width:100%}</style><img src="${url}" alt="">`;
  frame.onload = () => {
    const win = frame.contentWindow;
    const image = frame.contentDocument?.images[0];
    const go = () => {
      win?.focus();
      win?.print();
      // Leave it long enough for the print dialog to read the document.
      setTimeout(() => frame.remove(), 60_000);
    };
    // Printing before the PNG has decoded produces a blank page.
    if (image && !image.complete) image.onload = go;
    else go();
  };
  document.body.append(frame);
}
