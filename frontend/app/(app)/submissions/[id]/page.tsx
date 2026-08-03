"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { useState } from "react";

import {
  Alert,
  Button,
  Card,
  FieldError,
  Label,
  Spinner,
  StatusBadge,
  Textarea,
} from "@/components/ui";
import { absoluteUrl, api } from "@/lib/api";
import { ordered } from "@/lib/rhf-rules";
import type { FieldDef, Submission } from "@/lib/types";
import { formatDateTime } from "@/lib/utils";
import { useSession } from "@/lib/use-session";

export default function SubmissionDetailPage() {
  const { id } = useParams<{ id: string }>();
  const justCreated = useSearchParams().get("created") === "1";
  const { isAdmin } = useSession();
  const queryClient = useQueryClient();
  const [note, setNote] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);

  const { data: submission, isLoading, error } = useQuery<Submission>({
    queryKey: ["submission", id],
    queryFn: () => api.getSubmission(id),
  });

  const review = useMutation({
    mutationFn: ({ decision }: { decision: "approve" | "reject" }) =>
      decision === "approve" ? api.approve(id, note) : api.reject(id, note),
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

  const canReview = isAdmin && submission.status === "pending";

  return (
    <div className="space-y-6">
      <div>
        <Link href="/submissions" className="text-sm font-semibold text-brand-600 hover:underline">
          ← All submissions
        </Link>
        <div className="mt-2 flex flex-wrap items-center gap-3">
          <h1 className="text-2xl font-bold">{submission.template_name}</h1>
          <StatusBadge status={submission.status} />
        </div>
        <p className="mt-1 text-sm text-ink-soft">
          Submitted {formatDateTime(submission.created_at)}
          {submission.submitted_by_email ? ` by ${submission.submitted_by_email}` : ""}
        </p>
      </div>

      {justCreated && submission.status === "pending" && (
        <Alert tone="success">
          Request submitted. An acknowledgement email has been sent and an administrator will
          review it.
        </Alert>
      )}

      {/* Rendered from the submission's own snapshot -- editing the template
          later cannot change what is shown here. */}
      <Card className="space-y-5">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-ink-soft">Details</h2>
        <dl className="grid gap-5 sm:grid-cols-2">
          {ordered(submission.template_snapshot)
            .filter((field) => field.type !== "group")
            .map((field) => (
              <ValueRow key={field.key} field={field} value={submission.data[field.key]} />
            ))}
        </dl>

        {ordered(submission.template_snapshot)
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
          {submission.badge_blob_path && <BadgeLink submissionId={submission.id} />}
        </Card>
      )}

      {canReview && (
        <Card className="space-y-4">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-ink-soft">Decision</h2>
          {actionError && <Alert>{actionError}</Alert>}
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
          <div className="flex gap-3">
            <Button
              onClick={() => review.mutate({ decision: "approve" })}
              disabled={review.isPending}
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

function ValueRow({ field, value }: { field: FieldDef; value: unknown }) {
  return (
    <div>
      <dt className="text-xs font-semibold uppercase tracking-wide text-ink-soft">{field.label}</dt>
      <dd className="mt-1 text-ink">
        {field.type === "image" && value ? (
          <PrivateImage path={String(value)} alt={field.label} />
        ) : value === null || value === undefined || value === "" ? (
          <span className="text-ink-soft">—</span>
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
    staleTime: 10 * 60_000,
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

function BadgeLink({ submissionId }: { submissionId: string }) {
  const [failure, setFailure] = useState<string | null>(null);

  async function open() {
    try {
      const { url } = await api.badgeUrl(submissionId);
      window.open(absoluteUrl(url), "_blank", "noopener");
    } catch (badgeError) {
      setFailure(badgeError instanceof Error ? badgeError.message : "Could not open badge");
    }
  }

  return (
    <div className="pt-2">
      <Button variant="secondary" size="sm" onClick={open}>
        View badge
      </Button>
      <FieldError>{failure}</FieldError>
      <p className="mt-2 text-xs text-ink-soft">
        The link is time-limited. The visitor received their own copy by email.
      </p>
    </div>
  );
}
