"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useMemo, useState } from "react";

import {
  Alert,
  Button,
  Card,
  EmptyState,
  Input,
  OUTCOME_LABELS,
  OutcomeBadge,
  Pagination,
  Select,
  Spinner,
  StatusBadge,
  outcomeOf,
} from "@/components/ui";
import { api } from "@/lib/api";
import type {
  AuditFilters,
  DateField,
  Department,
  Page,
  ReportBucket,
  SubmissionRow,
  VisitorReport,
} from "@/lib/types";
import {
  RANGE_PRESETS,
  type RangePreset,
  bucketRange,
  cn,
  formatDateTime,
  formatDateValue,
  formatMinutes,
  isoDate,
  isoMonth,
  presetRange,
} from "@/lib/utils";
import { useDebounced } from "@/lib/use-debounced";
import { useSession } from "@/lib/use-session";

const PAGE_SIZES = [20, 50, 100];

/** The outcomes worth filtering by. `not_approved` is missing on purpose -- the status
 * filter next to it already says "pending" and "rejected", which is the same cut with
 * more detail. */
const OUTCOMES = ["not_checked_in", "on_site", "overdue", "checked_out", "no_show"] as const;

export default function AuditPage() {
  const { isSuperAdmin } = useSession();

  const [preset, setPreset] = useState<RangePreset>("this_month");
  const [month, setMonth] = useState(() => isoMonth(new Date()));
  const [custom, setCustom] = useState({ date_from: isoDate(-29), date_to: isoDate() });

  const [dateField, setDateField] = useState<DateField>("scheduled_at");
  const [status, setStatus] = useState("");
  const [outcome, setOutcome] = useState("");
  const [source, setSource] = useState("");
  const [departmentId, setDepartmentId] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);

  // One request per search, not one per keystroke.
  const q = useDebounced(search.trim());

  // The single filter object. Both queries below send exactly this, which is what
  // makes a stat tile and the rows underneath it describe the same set of visits.
  const filters: AuditFilters = useMemo(() => {
    const range = presetRange(preset, month, custom);
    return {
      ...range,
      date_field: dateField,
      status,
      department_id: departmentId,
      source,
      visit_state: outcome,
      q,
    };
  }, [preset, month, custom, dateField, status, departmentId, source, outcome, q]);

  const report = useQuery<VisitorReport>({
    queryKey: ["visitor-report", filters],
    queryFn: () => api.visitorReport({ ...filters }),
    // Keep the last window's numbers on screen while the next one loads: the tiles are
    // the page's anchor, and blanking them on every filter change reads as an error.
    placeholderData: keepPreviousData,
    staleTime: 60_000,
  });

  const log = useQuery<Page<SubmissionRow>>({
    queryKey: ["audit-log", filters, page, pageSize],
    queryFn: () => api.listSubmissions({ ...filters, page, page_size: pageSize }),
    placeholderData: keepPreviousData,
    staleTime: 60_000,
  });

  const { data: departments } = useQuery<Department[]>({
    queryKey: ["departments"],
    queryFn: api.listDepartments,
    enabled: isSuperAdmin,
    staleTime: 5 * 60_000,
  });

  /** Every filter change puts you back on page 1. Landing on page 7 of a two-page
   * result is an empty table that looks like a bug. */
  function apply(change: () => void) {
    change();
    setPage(1);
  }

  function drillInto(bucket: ReportBucket) {
    apply(() => {
      setCustom(bucketRange(bucket.key));
      setPreset("custom");
    });
  }

  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);

  /** Downloads exactly the window and filters on screen. */
  async function exportExcel() {
    setExporting(true);
    setExportError(null);
    try {
      const blob = await api.exportVisitors({ ...filters });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `visitors_${filters.date_from}_to_${filters.date_to}.xlsx`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setExportError((err as Error).message);
    } finally {
      setExporting(false);
    }
  }

  const data = report.data;
  const error = report.error ?? log.error ?? (exportError ? new Error(exportError) : null);

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-bold">Visitor audit</h1>
        <p className="mt-1 max-w-3xl text-ink-soft">
          Every visit on the platform, by month or by any window you choose. Open a row
          for the full record.
        </p>
      </header>

      {/* --- window --- */}
      <Card className="space-y-4 p-4 sm:p-5">
        <div className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-end">
          <Field label="Period" className="sm:w-48">
            <Select
              value={preset}
              onChange={(event) => apply(() => setPreset(event.target.value as RangePreset))}
              aria-label="Period"
            >
              {Object.entries(RANGE_PRESETS).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </Select>
          </Field>

          {/* Native month and date inputs: a calendar, keyboard entry and the
              viewer's own locale, none of it our code. */}
          {preset === "month" && (
            <Field label="Month" className="sm:w-44">
              <Input
                type="month"
                value={month}
                onChange={(event) => apply(() => setMonth(event.target.value || month))}
                aria-label="Month"
              />
            </Field>
          )}

          {preset === "custom" && (
            <>
              <Field label="From" className="sm:w-40">
                <Input
                  type="date"
                  value={custom.date_from}
                  max={custom.date_to}
                  onChange={(event) =>
                    apply(() => setCustom((c) => ({ ...c, date_from: event.target.value || c.date_from })))
                  }
                  aria-label="From date"
                />
              </Field>
              <Field label="To" className="sm:w-40">
                <Input
                  type="date"
                  value={custom.date_to}
                  min={custom.date_from}
                  onChange={(event) =>
                    apply(() => setCustom((c) => ({ ...c, date_to: event.target.value || c.date_to })))
                  }
                  aria-label="To date"
                />
              </Field>
            </>
          )}

          <Field label="Count by" className="sm:w-52">
            <Select
              value={dateField}
              onChange={(event) => apply(() => setDateField(event.target.value as DateField))}
              aria-label="Count by"
            >
              <option value="scheduled_at">Visit date</option>
              <option value="created_at">Date requested</option>
            </Select>
          </Field>

          <p className="text-sm text-ink-soft sm:ml-auto sm:pb-2.5">
            {formatDateValue(filters.date_from)} — {formatDateValue(filters.date_to)}
          </p>
          <Button variant="secondary" onClick={exportExcel} disabled={exporting}>
            {exporting ? "Exporting…" : "Export to Excel"}
          </Button>
        </div>

        {dateField === "scheduled_at" && (
          // Not every record has a visit date: a walk-in typed on a form with no date
          // field has nothing to schedule. Saying so beats a total that quietly omits
          // them.
          <p className="text-xs text-ink-soft">
            Counted by the date the visitor was expected. Requests with no visit date —
            walk-ins on a form without a date field — appear under{" "}
            <span className="font-semibold">Date requested</span>.
          </p>
        )}

        {/* --- narrowing --- */}
        <div className="flex flex-col gap-3 border-t border-line pt-4 sm:flex-row sm:flex-wrap sm:items-center">
          <Input
            className="sm:max-w-xs"
            placeholder="Search by visitor name or email"
            value={search}
            onChange={(event) => apply(() => setSearch(event.target.value))}
            aria-label="Search the visitor log"
          />
          <Select
            className="sm:max-w-[10rem]"
            value={status}
            onChange={(event) => apply(() => setStatus(event.target.value))}
            aria-label="Filter by status"
          >
            <option value="">Any status</option>
            <option value="pending">Pending</option>
            <option value="approved">Approved</option>
            <option value="rejected">Rejected</option>
          </Select>
          <Select
            className="sm:max-w-[11rem]"
            value={outcome}
            onChange={(event) => apply(() => setOutcome(event.target.value))}
            aria-label="Filter by outcome"
          >
            <option value="">Any outcome</option>
            {OUTCOMES.map((state) => (
              <option key={state} value={state}>
                {OUTCOME_LABELS[state][0]}
              </option>
            ))}
          </Select>
          <Select
            className="sm:max-w-[10rem]"
            value={source}
            onChange={(event) => apply(() => setSource(event.target.value))}
            aria-label="Filter by source"
          >
            <option value="">Any source</option>
            <option value="staff">Reception</option>
            <option value="public">Visitor portal</option>
          </Select>
          {isSuperAdmin && (
            <Select
              className="sm:max-w-[12rem]"
              value={departmentId}
              onChange={(event) => apply(() => setDepartmentId(event.target.value))}
              aria-label="Filter by department"
            >
              <option value="">All departments</option>
              {(departments ?? []).map((department) => (
                <option key={department.id} value={department.id}>
                  {department.name}
                </option>
              ))}
            </Select>
          )}
          {(status || outcome || source || departmentId || search) && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() =>
                apply(() => {
                  setStatus("");
                  setOutcome("");
                  setSource("");
                  setDepartmentId("");
                  setSearch("");
                })
              }
            >
              Clear filters
            </Button>
          )}
        </div>
      </Card>

      {error && <Alert>{(error as Error).message}</Alert>}
      {report.isLoading && <Spinner label="Counting visitors" />}

      {data && (
        <>
          {data.truncated && (
            <Alert tone="info">
              This window holds more visits than the dashboard reads in one pass. The totals
              below are a floor — narrow the period for exact figures.
            </Alert>
          )}

          {/* Tiles are buttons: the number and the rows behind it are the same query,
              so clicking one applies the filter rather than explaining it. */}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            <Stat label="Visitors" value={data.total} big />
            <Stat
              label="Approved"
              value={data.by_status.approved ?? 0}
              active={status === "approved"}
              onClick={() => apply(() => setStatus(status === "approved" ? "" : "approved"))}
            />
            <Stat
              label="Pending"
              value={data.by_status.pending ?? 0}
              active={status === "pending"}
              onClick={() => apply(() => setStatus(status === "pending" ? "" : "pending"))}
            />
            <Stat
              label="Rejected"
              value={data.by_status.rejected ?? 0}
              active={status === "rejected"}
              onClick={() => apply(() => setStatus(status === "rejected" ? "" : "rejected"))}
            />
            <Stat
              label="Turned up"
              value={data.arrived}
              hint={data.total ? `${Math.round((data.arrived / data.total) * 100)}% of requests` : undefined}
            />
            <Stat
              label="No shows"
              value={data.no_show}
              active={outcome === "no_show"}
              onClick={() => apply(() => setOutcome(outcome === "no_show" ? "" : "no_show"))}
            />
          </div>

          <div className="grid gap-4 lg:grid-cols-3">
            <Trend report={data} onDrill={drillInto} />
            <div className="space-y-4">
              <Card className="p-4 sm:p-5">
                <h2 className="font-semibold text-ink">On site now</h2>
                <dl className="mt-3 space-y-2 text-sm">
                  <Row term="Currently in the building" value={data.by_state.on_site ?? 0} />
                  <Row term="Past their allowed time" value={data.by_state.overdue ?? 0} />
                  <Row term="Still expected" value={data.by_state.not_checked_in ?? 0} />
                  <Row
                    term="Average stay"
                    value={
                      data.avg_minutes_on_site === null
                        ? "—"
                        : formatMinutes(data.avg_minutes_on_site)
                    }
                  />
                </dl>
              </Card>

              <Card className="p-4 sm:p-5">
                <h2 className="font-semibold text-ink">By department</h2>
                {data.departments.length === 0 ? (
                  <p className="mt-3 text-sm text-ink-soft">No visits in this window.</p>
                ) : (
                  <dl className="mt-3 space-y-2 text-sm">
                    {data.departments.slice(0, 8).map((bucket) => (
                      <Row key={bucket.key} term={bucket.label} value={bucket.total} />
                    ))}
                  </dl>
                )}
              </Card>
            </div>
          </div>
        </>
      )}

      {/* --- the log itself --- */}
      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-lg font-bold">Visitor log</h2>
          <label className="flex items-center gap-2 text-sm text-ink-soft">
            Rows per page
            <Select
              className="h-9 w-20"
              value={pageSize}
              onChange={(event) => apply(() => setPageSize(Number(event.target.value)))}
              aria-label="Rows per page"
            >
              {PAGE_SIZES.map((size) => (
                <option key={size} value={size}>
                  {size}
                </option>
              ))}
            </Select>
          </label>
        </div>

        {log.isLoading && <Spinner label="Loading the visitor log" />}

        {log.data?.items.length === 0 && (
          <EmptyState
            title="No visits match these filters"
            hint="Widen the period, or clear a filter."
          />
        )}

        {log.data && log.data.items.length > 0 && <LogTable rows={log.data.items} />}

        {log.data && (
          <Pagination
            page={log.data.page}
            pageSize={log.data.page_size}
            total={log.data.total}
            busy={log.isFetching}
            onPage={setPage}
          />
        )}
      </section>
    </div>
  );
}

function Field({
  label,
  className,
  children,
}: {
  label: string;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <label className={className}>
      <span className="mb-1 block text-xs font-bold uppercase tracking-wide text-ink-soft">
        {label}
      </span>
      {children}
    </label>
  );
}

function Stat({
  label,
  value,
  hint,
  big,
  active,
  onClick,
}: {
  label: string;
  value: number;
  hint?: string;
  big?: boolean;
  active?: boolean;
  onClick?: () => void;
}) {
  const body = (
    <>
      <span className="block text-xs font-bold uppercase tracking-wide text-ink-soft">{label}</span>
      <span className={big ? "mt-1 block text-3xl font-bold text-ink" : "mt-1 block text-2xl font-bold text-ink"}>
        {value.toLocaleString()}
      </span>
      {hint && <span className="mt-0.5 block text-xs text-ink-soft">{hint}</span>}
    </>
  );
  const shell = "rounded-xl border p-4 text-left";
  if (!onClick) {
    return <div className={`${shell} border-line bg-white`}>{body}</div>;
  }
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={`${shell} transition-colors ${
        active ? "border-brand-600 bg-brand-50" : "border-line bg-white hover:bg-lavender"
      }`}
    >
      {body}
    </button>
  );
}

function Row({ term, value }: { term: string; value: number | string }) {
  return (
    <div className="flex items-baseline justify-between gap-3">
      <dt className="text-ink-soft">{term}</dt>
      <dd className="font-semibold text-ink">
        {typeof value === "number" ? value.toLocaleString() : value}
      </dd>
    </div>
  );
}

/** Columns from divs and one percentage. ponytail: no chart library for a bar per day
 * -- the whole thing is a flex row, and the tallest bar defines the scale. */
function Trend({
  report,
  onDrill,
}: {
  report: VisitorReport;
  onDrill: (bucket: ReportBucket) => void;
}) {
  const peak = Math.max(1, ...report.buckets.map((b) => b.total));
  const single = report.buckets.length === 1;

  return (
    <Card className="lg:col-span-2 p-4 sm:p-5">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-semibold text-ink">
          Visitors per {report.granularity === "month" ? "month" : "day"}
        </h2>
        <p className="text-xs text-ink-soft">
          Bars are requests; the darker part is who turned up. Click one to zoom in.
        </p>
      </div>

      <div className="mt-4 flex h-40 items-end gap-1 overflow-x-auto pb-1">
        {report.buckets.map((bucket) => (
          <button
            key={bucket.key}
            type="button"
            disabled={single}
            onClick={() => onDrill(bucket)}
            title={`${bucket.label} — ${bucket.total} request${bucket.total === 1 ? "" : "s"}, ${
              bucket.arrived
            } arrived`}
            aria-label={`${bucket.label}: ${bucket.total} requests, ${bucket.arrived} arrived`}
            className="group flex h-full min-w-6 flex-1 flex-col justify-end rounded-t disabled:cursor-default"
          >
            {/* A quiet day keeps a hairline on the baseline. At zero height it drew
                nothing at all, and a window with one busy day in thirty read as a
                chart that had failed to load rather than as a quiet month. */}
            <span
              className={cn(
                "flex w-full flex-col justify-end rounded-t",
                bucket.total ? "bg-brand-200 group-hover:bg-brand-300" : "bg-line",
              )}
              style={
                bucket.total ? { height: `${Math.max(4, (bucket.total / peak) * 100)}%` } : { height: 2 }
              }
            >
              <span
                className="w-full rounded-t bg-brand-600"
                style={{
                  height: bucket.total ? `${(bucket.arrived / bucket.total) * 100}%` : 0,
                }}
              />
            </span>
          </button>
        ))}
      </div>

      {/* Every label at 31 days is unreadable; the ends and the peak are the ones
          anybody reads off a trend anyway. */}
      <div className="mt-2 flex justify-between text-xs text-ink-soft">
        <span>{report.buckets[0]?.label}</span>
        <span>{report.buckets[report.buckets.length - 1]?.label}</span>
      </div>
    </Card>
  );
}

function LogTable({ rows }: { rows: SubmissionRow[] }) {
  return (
    <>
      {/* Phones: one card per row. A seven-column table on a 390px screen is a
          horizontal scroll nobody discovers. */}
      <ul className="space-y-3 sm:hidden">
        {rows.map((row) => (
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
                <OutcomeBadge state={outcomeOf(row)} />
              </div>
              <p className="mt-2 text-xs text-ink-soft">
                {row.department_name ?? "Unrouted"} ·{" "}
                {row.scheduled_at ? formatDateTime(row.scheduled_at) : formatDateTime(row.created_at)}
              </p>
            </Link>
          </li>
        ))}
      </ul>

      <div className="hidden overflow-x-auto rounded-xl border border-line sm:block">
        <table className="w-full min-w-[48rem] text-left text-sm">
          <thead className="bg-lavender text-xs uppercase tracking-wide text-ink-soft">
            <tr>
              <th className="px-4 py-3 font-semibold">Visitor</th>
              <th className="px-4 py-3 font-semibold">Department</th>
              <th className="px-4 py-3 font-semibold">Visit date</th>
              <th className="px-4 py-3 font-semibold">On site</th>
              <th className="px-4 py-3 font-semibold">Status</th>
              <th className="px-4 py-3 font-semibold">Outcome</th>
              <th className="px-4 py-3" />
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.id} className="border-t border-line">
                <td className="px-4 py-3">
                  <div className="font-semibold text-ink">{row.summary.primary}</div>
                  {row.summary.secondary && (
                    <div className="text-xs text-ink-soft">{row.summary.secondary}</div>
                  )}
                </td>
                <td className="px-4 py-3">
                  {row.department_name ?? <span className="text-ink-soft">Unrouted</span>}
                  {row.requested_approver_name && (
                    <div className="text-xs text-ink-soft">{row.requested_approver_name}</div>
                  )}
                </td>
                <td className="px-4 py-3 text-ink-soft">
                  {row.scheduled_at ? formatDateTime(row.scheduled_at) : "—"}
                  <div className="text-xs">
                    requested {formatDateTime(row.created_at)}
                  </div>
                </td>
                <td className="px-4 py-3 text-ink-soft">
                  {row.checked_in_at ? (
                    <>
                      {formatDateTime(row.checked_in_at)}
                      <div className="text-xs">
                        {row.checked_out_at ? `left ${formatDateTime(row.checked_out_at)}` : "still in"}
                      </div>
                    </>
                  ) : (
                    "—"
                  )}
                </td>
                <td className="px-4 py-3">
                  <StatusBadge status={row.status} />
                </td>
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
    </>
  );
}
