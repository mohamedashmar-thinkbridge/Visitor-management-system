"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";

import { Alert, Button, EmptyState, Input, Select, Spinner, StatusBadge } from "@/components/ui";
import { api } from "@/lib/api";
import type { Page, SubmissionRow } from "@/lib/types";
import { formatDateTime } from "@/lib/utils";
import { useSession } from "@/lib/use-session";

const PAGE_SIZE = 20;

export default function SubmissionsPage() {
  const { isAdmin } = useSession();
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);

  const { data, isLoading, error, isFetching } = useQuery<Page<SubmissionRow>>({
    queryKey: ["submissions", { q, status, page }],
    queryFn: () => api.listSubmissions({ q, status, page, page_size: PAGE_SIZE }),
  });

  const lastPage = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-bold">Submissions</h1>
        <p className="mt-1 text-ink-soft">
          {isAdmin ? "Review and approve visit requests." : "Requests you have submitted."}
        </p>
      </header>

      <div className="flex flex-wrap gap-3">
        <Input
          className="max-w-xs"
          placeholder="Search by name or email"
          value={q}
          onChange={(event) => {
            setQ(event.target.value);
            setPage(1);
          }}
          aria-label="Search submissions"
        />
        <Select
          className="max-w-[11rem]"
          value={status}
          onChange={(event) => {
            setStatus(event.target.value);
            setPage(1);
          }}
          aria-label="Filter by status"
        >
          <option value="">All statuses</option>
          <option value="pending">Pending</option>
          <option value="approved">Approved</option>
          <option value="rejected">Rejected</option>
        </Select>
      </div>

      {error && <Alert>{(error as Error).message}</Alert>}
      {isLoading && <Spinner label="Loading submissions" />}

      {data && data.items.length === 0 && (
        <EmptyState
          title="Nothing to show"
          hint={q || status ? "Try a different search or filter." : "New visits will appear here."}
        />
      )}

      {data && data.items.length > 0 && (
        <div className="overflow-x-auto rounded-xl border border-line">
          <table className="w-full min-w-[42rem] text-left text-sm">
            <thead className="bg-lavender text-xs uppercase tracking-wide text-ink-soft">
              <tr>
                <th className="px-4 py-3 font-semibold">Visitor</th>
                <th className="px-4 py-3 font-semibold">Form</th>
                <th className="px-4 py-3 font-semibold">Submitted</th>
                {isAdmin && <th className="px-4 py-3 font-semibold">By</th>}
                <th className="px-4 py-3 font-semibold">Status</th>
                <th className="px-4 py-3" />
              </tr>
            </thead>
            <tbody>
              {data.items.map((row) => (
                <tr key={row.id} className="border-t border-line">
                  <td className="px-4 py-3">
                    <div className="font-semibold text-ink">{row.summary.primary}</div>
                    {row.summary.secondary && (
                      <div className="text-xs text-ink-soft">{row.summary.secondary}</div>
                    )}
                  </td>
                  <td className="px-4 py-3 text-ink-soft">{row.template_name}</td>
                  <td className="px-4 py-3 text-ink-soft">{formatDateTime(row.created_at)}</td>
                  {isAdmin && (
                    <td className="px-4 py-3 text-ink-soft">{row.submitted_by_email ?? "-"}</td>
                  )}
                  <td className="px-4 py-3">
                    <StatusBadge status={row.status} />
                  </td>
                  <td className="px-4 py-3 text-right">
                    <Link
                      href={`/submissions/${row.id}`}
                      className="font-semibold text-brand-600 hover:underline"
                    >
                      Open
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {data && data.total > data.page_size && (
        <div className="flex items-center justify-between text-sm text-ink-soft">
          <span>
            Page {data.page} of {lastPage} · {data.total} total
          </span>
          <div className="flex gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={page <= 1 || isFetching}
              onClick={() => setPage((p) => p - 1)}
            >
              Previous
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={page >= lastPage || isFetching}
              onClick={() => setPage((p) => p + 1)}
            >
              Next
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
