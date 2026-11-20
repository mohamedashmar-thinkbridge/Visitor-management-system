"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";

import {
  Alert,
  EmptyState,
  Input,
  OutcomeBadge,
  Pagination,
  Select,
  Spinner,
  StatusBadge,
  outcomeOf,
} from "@/components/ui";
import { api, publicApi } from "@/lib/api";
import type { Department, Page, SubmissionRow } from "@/lib/types";
import { cn, formatDateTime } from "@/lib/utils";
import { useDebounced } from "@/lib/use-debounced";
import { useSession } from "@/lib/use-session";

const PAGE_SIZE = 20;

/** Active / History / All, and the `visit_state` each sends.
 *
 * The register only grows, so an unfiltered list is a screen whose usefulness decays:
 * the handful of requests somebody has to do something about today end up under every
 * visit the building has ever had. Active is the default for that reason.
 *
 * The split itself is the server's -- `_settled_clauses` in services/reporting.py -- and
 * the two halves are defined as complements of one list there, so nothing can fall
 * between them. "" is All, which `query()` drops from the query string entirely. */
const VIEWS = [
  ["active", "Active", "Still waiting on a decision, an arrival or a departure."],
  ["history", "History", "Visited, no-show, or refused. Nothing left to do."],
  ["", "All", "Every request, in one list."],
] as const;

type View = (typeof VIEWS)[number][0];

export default function SubmissionsPage() {
  const { user, canApprove, isSuperAdmin } = useSession();
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [departmentId, setDepartmentId] = useState("");
  const [mine, setMine] = useState(false);
  const [view, setView] = useState<View>("active");
  const [page, setPage] = useState(1);

  // One request when typing stops, not one per keystroke.
  const q = useDebounced(search.trim());

  const { data, isLoading, error, isFetching } = useQuery<Page<SubmissionRow>>({
    queryKey: ["submissions", { q, status, departmentId, mine, view, page }],
    queryFn: () =>
      api.listSubmissions({
        q,
        status,
        department_id: departmentId,
        mine,
        visit_state: view,
        page,
        page_size: PAGE_SIZE,
      }),
    // Show the page you were on while the next one loads. Without this every page turn
    // unmounted the table into a spinner and the layout jumped.
    placeholderData: keepPreviousData,
    staleTime: 30_000,
  });

  // Visibility is uniform -- everyone sees every department's requests -- so
  // everyone benefits from being able to narrow the list down to one. GET
  // /departments is super-admin only (it also lists inactive/orphan ones for
  // department management), so everyone else reads the public list instead --
  // the same one the walk-in form uses from a signed-in screen.
  const { data: departments } = useQuery<Department[]>({
    queryKey: isSuperAdmin ? ["departments"] : ["public-departments"],
    queryFn: isSuperAdmin ? api.listDepartments : publicApi.departments,
    staleTime: 5 * 60_000,
  });

  const reset = () => setPage(1);

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-bold">Requests</h1>
        <p className="mt-1 max-w-3xl text-ink-soft">
          Every visit request, across all departments.
          {user?.role === "admin" && " You can approve the ones for your assigned departments."}
        </p>
      </header>

      {/* Inline rather than a shared component: this is the only tab strip in the app,
          and ui.Pagination's own comment sets the house rule -- extract at two. */}
      <div
        role="tablist"
        aria-label="Which requests to show"
        className="flex w-full gap-1 rounded-xl bg-lavender p-1 sm:w-auto sm:self-start"
      >
        {VIEWS.map(([value, label, hint]) => (
          <button
            key={value || "all"}
            type="button"
            role="tab"
            aria-selected={view === value}
            title={hint}
            onClick={() => {
              setView(value);
              reset();
            }}
            className={cn(
              "flex-1 rounded-lg px-4 py-2 text-sm font-semibold transition-colors sm:flex-none",
              view === value
                ? "bg-white text-brand-700 shadow-sm"
                : "text-ink-soft hover:text-ink",
            )}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-center">
        <Input
          className="sm:max-w-xs"
          placeholder="Search by name or email"
          value={search}
          onChange={(event) => {
            setSearch(event.target.value);
            reset();
          }}
          aria-label="Search requests"
        />
        <Select
          className="sm:max-w-[11rem]"
          value={status}
          onChange={(event) => {
            setStatus(event.target.value);
            reset();
          }}
          aria-label="Filter by status"
        >
          <option value="">All statuses</option>
          <option value="pending">Pending</option>
          <option value="approved">Approved</option>
          <option value="rejected">Rejected</option>
        </Select>

        <Select
          className="sm:max-w-[12rem]"
          value={departmentId}
          onChange={(event) => {
            setDepartmentId(event.target.value);
            reset();
          }}
          aria-label="Filter by department"
        >
          <option value="">All departments</option>
          {(departments ?? []).map((department) => (
            <option key={department.id} value={department.id}>
              {department.name}
            </option>
          ))}
        </Select>

        {canApprove && (
          <label className="flex items-center gap-2 text-sm font-semibold text-ink-soft">
            <input
              type="checkbox"
              className="h-4 w-4 accent-brand-600"
              checked={mine}
              onChange={(event) => {
                setMine(event.target.checked);
                reset();
              }}
            />
            Only requests that named me
          </label>
        )}
      </div>

      {error && <Alert>{(error as Error).message}</Alert>}
      {isLoading && <Spinner label="Loading submissions" />}

      {data && data.items.length === 0 && (
        <EmptyState
          title={view === "active" ? "Nothing needs attention" : "Nothing to show"}
          hint={
            q || status || mine || departmentId
              ? "Try a different search or filter."
              : view === "active"
                ? "Every request has been dealt with. Finished visits are under History."
                : view === "history"
                  ? "No finished visits yet."
                  : "New visits will appear here."
          }
        />
      )}

      {/* Phones: one card per row. A 6-column table on a 390px screen is a
          horizontal scroll nobody discovers. */}
      {data && data.items.length > 0 && (
        <ul className="space-y-3 sm:hidden">
          {data.items.map((row) => (
            <li key={row.id}>
              <Link
                href={`/submissions/${row.id}`}
                className="block rounded-xl border border-line p-4 active:bg-lavender"
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="truncate font-semibold text-ink">{row.summary.primary}</p>
                    {row.summary.secondary && (
                      <p className="truncate text-sm text-ink-soft">{row.summary.secondary}</p>
                    )}
                  </div>
                  <div className="flex shrink-0 flex-col items-end gap-1">
                    <StatusBadge status={row.status} />
                    <OutcomeBadge state={outcomeOf(row)} />
                  </div>
                </div>
                <p className="mt-2 text-xs text-ink-soft">
                  {row.department_name ?? "No department"} · {formatDateTime(row.created_at)}
                  {row.source === "public" && " · from the portal"}
                </p>
              </Link>
            </li>
          ))}
        </ul>
      )}

      {data && data.items.length > 0 && (
        <div className="hidden overflow-x-auto rounded-xl border border-line sm:block">
          <table className="w-full min-w-[42rem] text-left text-sm">
            <thead className="bg-lavender text-xs uppercase tracking-wide text-ink-soft">
              <tr>
                <th className="px-4 py-3 font-semibold">Visitor</th>
                <th className="px-4 py-3 font-semibold">Department</th>
                <th className="px-4 py-3 font-semibold">Visiting</th>
                <th className="px-4 py-3 font-semibold">Submitted</th>
                <th className="px-4 py-3 font-semibold">Status</th>
                <th className="px-4 py-3 font-semibold">Outcome</th>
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
                  <td className="px-4 py-3">
                    {row.department_name ? (
                      <span className="text-ink">{row.department_name}</span>
                    ) : (
                      <span className="text-ink-soft">Unrouted</span>
                    )}
                    {row.requested_approver_name && (
                      <div className="text-xs text-ink-soft">
                        asked for {row.requested_approver_name}
                      </div>
                    )}
                  </td>
                  <td className="px-4 py-3 text-ink-soft">
                    {row.scheduled_at ? formatDateTime(row.scheduled_at) : "-"}
                  </td>
                  <td className="px-4 py-3 text-ink-soft">
                    {formatDateTime(row.created_at)}
                    <div className="text-xs">
                      {row.source === "public" ? "visitor portal" : (row.submitted_by_email ?? "-")}
                    </div>
                  </td>
                  <td className="px-4 py-3">
                    <StatusBadge status={row.status} />
                  </td>
                  {/* Without this every History row reads "Approved" and the tab says
                      nothing -- visited, never turned up and refused look identical. */}
                  <td className="px-4 py-3">
                    <OutcomeBadge state={outcomeOf(row)} />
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

      {data && (
        <Pagination
          page={data.page}
          pageSize={data.page_size}
          total={data.total}
          busy={isFetching}
          onPage={setPage}
        />
      )}
    </div>
  );
}
