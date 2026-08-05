"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  LogIn,
  LogOut,
  ScanLine,
  TimerReset,
} from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";

import { BadgeScanner, canScanInBrowser } from "@/components/badge-scanner";
import { Alert, Button, Card, EmptyState, Input, Label, Spinner } from "@/components/ui";
import { VisitCard, VisitStateChip } from "@/components/visit-card";
import { api } from "@/lib/api";
import type { Visit } from "@/lib/types";
import { formatClock, formatMinutes, OVERDUE_POLL_MS } from "@/lib/utils";

export default function CheckInPage() {
  // useSearchParams needs a boundary: the QR lands here with ?code=... and the
  // shell around it should still render while that resolves.
  return (
    <Suspense fallback={<Spinner label="Loading the desk" />}>
      <Desk />
    </Suspense>
  );
}

function Desk() {
  const scannedCode = useSearchParams().get("code");
  const queryClient = useQueryClient();
  const [code, setCode] = useState("");
  const [scanning, setScanning] = useState<"camera" | "unsupported" | null>(null);
  const [visit, setVisit] = useState<Visit | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [verifying, setVerifying] = useState(false);

  // A plain async function, not useMutation: this one is kicked off from an
  // effect, and a mutation started in an effect can be left reading a stale
  // isPending after React remounts the component, which strands the button on
  // "Checking...". Own state has no such gap.
  const verify = useCallback(async (raw: string) => {
    setVerifying(true);
    try {
      const found = await api.verifyBadge(raw);
      setVisit(found);
      setFailure(null);
      setNotice(null);
      setScanning(null);
    } catch (error) {
      setVisit(null);
      setFailure(error instanceof Error ? error.message : "That badge could not be read");
    } finally {
      setVerifying(false);
    }
  }, []);

  // A scan that arrived in the URL (phone camera app -> this page) verifies
  // itself, once, so the desk sees the visitor without pressing anything.
  const consumed = useRef<string | null>(null);
  useEffect(() => {
    if (scannedCode && consumed.current !== scannedCode) {
      consumed.current = scannedCode;
      void verify(scannedCode);
    }
  }, [scannedCode, verify]);

  const act = useMutation({
    mutationFn: ({ action, id }: { action: "in" | "out"; id: string }) =>
      action === "in" ? api.checkIn(id) : api.checkOut(id),
    onSuccess: (updated, { action }) => {
      setVisit(updated);
      setFailure(null);
      setNotice(
        action === "in"
          ? `${updated.visitor_name} is checked in${
              updated.due_at ? `, due out by ${formatClock(updated.due_at)}` : ""
            }.`
          : `${updated.visitor_name} is checked out.`,
      );
      void queryClient.invalidateQueries({ queryKey: ["overdue"] });
      void queryClient.invalidateQueries({ queryKey: ["today"] });
      void queryClient.invalidateQueries({ queryKey: ["submission", updated.id] });
    },
    onError: (error) =>
      setFailure(error instanceof Error ? error.message : "That action did not go through"),
  });

  /** Load a visit from one of the panels into the card below, where the check-in,
   * check-out and extend buttons already live. */
  function pick(picked: Visit) {
    setVisit(picked);
    setFailure(null);
    setNotice(null);
  }

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-bold">Reception desk</h1>
        <p className="mt-1 text-ink-soft">
          Scan the QR on an approved visitor&apos;s badge to verify it and stamp them in or out.
        </p>
      </header>

      {/* Scanning comes first. It is what the desk does all day; the lists below are
          for looking somebody up when the badge will not scan or has not arrived. */}
      <Card className="space-y-4">
        {scanning === "camera" && (
          <BadgeScanner onScan={(raw) => void verify(raw)} onClose={() => setScanning(null)} />
        )}
        {scanning === "unsupported" && (
          <Alert tone="info">
            This browser cannot scan in-app. Point the visitor&apos;s own phone camera at the badge
            QR — it opens this page with the code already filled in — or type the code below.
          </Alert>
        )}
        {!scanning && (
          <Button
            size="lg"
            onClick={() => setScanning(canScanInBrowser() ? "camera" : "unsupported")}
            className="w-full"
          >
            <ScanLine className="h-5 w-5" />
            Scan a badge
          </Button>
        )}

        <form
          className="flex flex-col gap-2 sm:flex-row sm:items-end"
          onSubmit={(event) => {
            event.preventDefault();
            if (code.trim()) void verify(code.trim());
          }}
        >
          <div className="flex-1">
            <Label htmlFor="code">Or type the badge code</Label>
            <Input
              id="code"
              className="mt-1.5 h-12 font-mono text-sm"
              placeholder="A1B2C3D4"
              autoComplete="off"
              value={code}
              onChange={(event) => setCode(event.target.value)}
            />
          </div>
          <Button type="submit" variant="secondary" disabled={verifying || !code.trim()}>
            {verifying ? "Checking..." : "Verify"}
          </Button>
        </form>

        {failure && <Alert>{failure}</Alert>}
        {notice && <Alert tone="success">{notice}</Alert>}
      </Card>

      {visit && (
        <Card className="space-y-5">
          <VisitCard visit={visit} />

          <div className="flex flex-wrap gap-3 border-t border-line pt-5">
            {visit.visit_state === "not_checked_in" && (
              <Button
                onClick={() => act.mutate({ action: "in", id: visit.id })}
                disabled={act.isPending}
              >
                <LogIn className="h-4 w-4" />
                {act.isPending ? "Working..." : "Check in"}
              </Button>
            )}
            {(visit.visit_state === "on_site" || visit.visit_state === "overdue") && (
              <>
                <Button
                  onClick={() => act.mutate({ action: "out", id: visit.id })}
                  disabled={act.isPending}
                >
                  <LogOut className="h-4 w-4" />
                  {act.isPending ? "Working..." : "Check out"}
                </Button>
                <ExtendButton visit={visit} onDone={setVisit} onError={setFailure} />
              </>
            )}
            <Link
              href={`/submissions/${visit.id}`}
              className="inline-flex h-11 items-center px-2 text-sm font-semibold text-brand-600 hover:underline"
            >
              Open the full record
            </Link>
          </div>
        </Card>
      )}

      <OverduePanel onPick={pick} />
      <TodayPanel onPick={pick} />
    </div>
  );
}

const EXTEND_CHOICES = [30, 60, 120];

function ExtendButton({
  visit,
  onDone,
  onError,
}: {
  visit: Visit;
  onDone: (visit: Visit) => void;
  onError: (message: string) => void;
}) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const extend = useMutation({
    mutationFn: (minutes: number) => api.extendVisit(visit.id, minutes),
    onSuccess: (updated) => {
      onDone(updated);
      setOpen(false);
      void queryClient.invalidateQueries({ queryKey: ["overdue"] });
      void queryClient.invalidateQueries({ queryKey: ["today"] });
    },
    onError: (error) =>
      onError(error instanceof Error ? error.message : "The stay could not be extended"),
  });

  if (!open)
    return (
      <Button variant="outline" onClick={() => setOpen(true)}>
        <TimerReset className="h-4 w-4" />
        Still here — extend
      </Button>
    );

  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className="text-sm text-ink-soft">Extend from now by</span>
      {EXTEND_CHOICES.map((minutes) => (
        <Button
          key={minutes}
          variant="secondary"
          size="sm"
          disabled={extend.isPending}
          onClick={() => extend.mutate(minutes)}
        >
          {formatMinutes(minutes)}
        </Button>
      ))}
      <Button variant="ghost" size="sm" onClick={() => setOpen(false)}>
        Cancel
      </Button>
    </div>
  );
}

/** Everyone expected at the door today, in the state they are currently in.
 *
 * The desk's running list. It exists because a visitor can now check themselves in
 * from the portal: without it, whoever is on the desk has no way to see that somebody
 * arrived and stamped their own visit. Rows are pickable rather than actionable --
 * the buttons stay in one place, on the card below. */
function TodayPanel({ onPick }: { onPick: (visit: Visit) => void }) {
  // One row expanded at a time. A desk screen with every row open is the wall of text
  // the compact row exists to avoid.
  const [expanded, setExpanded] = useState<string | null>(null);
  const { data, isLoading } = useQuery<Visit[]>({
    queryKey: ["today"],
    queryFn: api.todayVisits,
    refetchInterval: OVERDUE_POLL_MS,
  });

  if (isLoading || !data) return null;
  if (data.length === 0)
    return (
      <EmptyState
        title="Nothing booked for today"
        hint="Approved and requested visits for today appear here as they come in."
      />
    );

  return (
    <div className="overflow-hidden rounded-xl border border-line bg-white">
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-line px-4 py-3 sm:px-5">
        <p className="font-semibold text-ink">Today at the door</p>
        <p className="text-sm text-ink-soft">
          {data.length} visit{data.length > 1 ? "s" : ""}
        </p>
      </div>
      <ul className="divide-y divide-line">
        {data.map((visit) => (
          <TodayRow
            key={visit.id}
            visit={visit}
            open={expanded === visit.id}
            onToggle={() => setExpanded(expanded === visit.id ? null : visit.id)}
            onPick={onPick}
          />
        ))}
      </ul>
    </div>
  );
}

/** One line per visitor: time, name, state, and the two actions. Everything else is
 * behind View — a receptionist scanning the list wants to know who is due and who is
 * still inside, not to read four form answers per person. */
function TodayRow({
  visit,
  open,
  onToggle,
  onPick,
}: {
  visit: Visit;
  open: boolean;
  onToggle: () => void;
  onPick: (visit: Visit) => void;
}) {
  return (
    <li>
      <div className="flex items-center gap-3 px-4 py-2.5 sm:px-5">
        {/* Expected time, not the check-in time: for the visitors who have not turned
            up yet -- the ones the desk is actually watching for -- it is the only time
            that exists. Arrival and due-out are in the card behind View. */}
        <span className="w-16 shrink-0 whitespace-nowrap font-mono text-xs text-ink-soft">
          {visit.scheduled_at ? formatClock(visit.scheduled_at) : "—"}
        </span>
        <span className="min-w-0 flex-1 truncate font-semibold text-ink">
          {visit.visitor_name}
        </span>
        <VisitStateChip state={visit.visit_state} />
        <Button variant="ghost" size="sm" onClick={onToggle} aria-expanded={open}>
          {open ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
          View
        </Button>
        <Button variant="outline" size="sm" onClick={() => onPick(visit)}>
          Open
        </Button>
      </div>

      {open && (
        <div className="border-t border-line bg-lavender/40 px-4 py-4 sm:px-5">
          <VisitCard visit={visit} compact />
        </div>
      )}
    </li>
  );
}

/** The overstay notification. Polled rather than pushed -- see the note on
 * GET /submissions/overdue. */
function OverduePanel({ onPick }: { onPick: (visit: Visit) => void }) {
  // No refetchInterval here on purpose. The app shell polls this same key and is
  // always mounted, so a second interval would double the request rate for one
  // list. This observer just reads what the shell already keeps fresh.
  const { data, isLoading } = useQuery<Visit[]>({
    queryKey: ["overdue"],
    queryFn: api.overdueVisits,
  });

  // Nothing at all when nobody is overdue. It used to render a reassuring empty state,
  // but "Today at the door" now sits below it and shows overdue visitors among the
  // rest -- so an empty box was taking the top of the desk's screen to say nothing.
  if (isLoading || !data || data.length === 0) return null;

  return (
    <div className="rounded-xl border border-amber-300 bg-amber-50/60">
      <div className="flex items-center gap-2 border-b border-amber-200 px-4 py-3 sm:px-6">
        <AlertTriangle className="h-5 w-5 shrink-0 text-amber-700" />
        <p className="font-semibold text-amber-900">
          {data.length} visitor{data.length > 1 ? "s" : ""} past the allowed time
        </p>
      </div>
      <ul className="divide-y divide-amber-200">
        {data.map((visit) => (
          <li key={visit.id} className="px-4 py-4 sm:px-6">
            <VisitCard visit={visit} compact />
            <Button
              variant="outline"
              size="sm"
              className="mt-3 bg-white"
              onClick={() => onPick(visit)}
            >
              Check them out or extend
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );
}
