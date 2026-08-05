"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, LogIn, LogOut } from "lucide-react";
import { useRef, useState } from "react";

import { Alert, Button, Input, Label, Spinner } from "@/components/ui";
import { publicApi } from "@/lib/api";
import type { PublicVisit, VisitState } from "@/lib/types";
import { cn, formatClock, formatMinutes } from "@/lib/utils";

/** How often the board refreshes itself. Someone standing in the lobby watching it
 * should see their own check-in land without reloading the page. */
const POLL_MS = 60_000;

/** Visitor-facing state copy. Deliberately not the desk's wording from
 * visit-card.tsx: "Do not admit" is an instruction to a receptionist, and a visitor
 * reading it about their own visit learns nothing they can act on. */
const STATE_COPY: Record<VisitState, { label: string; tone: string }> = {
  not_approved: { label: "Awaiting approval", tone: "bg-amber-50 text-amber-800" },
  not_checked_in: { label: "Approved", tone: "bg-emerald-50 text-emerald-700" },
  // Solid navy, not a tint. "On site" and "Checked out" are the two states nobody
  // should have to squint at, and two pale greys made them near-identical.
  on_site: { label: "On site", tone: "bg-navy text-white" },
  overdue: { label: "Past your time", tone: "bg-amber-100 text-amber-900" },
  checked_out: { label: "Checked out", tone: "bg-slate-100 text-slate-600" },
};

/** Today's board, plus the code box that lets a visitor stamp themselves in and out.
 *
 * A client island on an otherwise static page: the board has to stay live, and the
 * check-in is a write. Everything here is unauthenticated -- the code from the badge
 * email is the only thing standing in for identity, which is why nothing on this
 * screen will act on a name alone. */
export function TodayPanel() {
  const queryClient = useQueryClient();
  const codeInput = useRef<HTMLInputElement>(null);
  const [code, setCode] = useState("");
  const [visit, setVisit] = useState<PublicVisit | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // Kept apart from `notice` because it is an instruction, not a result. Rendering
  // "now type your code" in success green tells the visitor they are done.
  const [hint, setHint] = useState<string | null>(null);

  const { data: board, isLoading } = useQuery<PublicVisit[]>({
    queryKey: ["public-today"],
    queryFn: publicApi.today,
    refetchInterval: POLL_MS,
  });

  const act = useMutation({
    mutationFn: ({ action, forCode }: { action: "find" | "in" | "out"; forCode: string }) =>
      action === "find"
        ? publicApi.visit(forCode)
        : action === "in"
          ? publicApi.selfCheckIn(forCode)
          : publicApi.selfCheckOut(forCode),
    onMutate: () => {
      setFailure(null);
      setNotice(null);
      setHint(null);
    },
    onSuccess: (updated, { action }) => {
      setVisit(updated);
      if (action === "in")
        setNotice(
          `You are checked in${updated.due_at ? `. Please be out by ${formatClock(updated.due_at)}` : ""}.`,
        );
      if (action === "out") setNotice("You are checked out. Thanks for visiting.");
      // The board shows the state we just changed, so it is stale the moment this
      // resolves -- refetch rather than wait out the poll interval.
      void queryClient.invalidateQueries({ queryKey: ["public-today"] });
    },
    onError: (error) => {
      setVisit(null);
      setFailure(error instanceof Error ? error.message : "That did not go through");
    },
  });

  /* A row is a prompt, never an action. Clicking your own name focuses the code box
     because the code is the only proof this is you -- letting a click alone check
     somebody in would mean anyone in the lobby could close a stranger's visit. */
  function pickRow(row: PublicVisit) {
    setVisit(null);
    setFailure(null);
    setNotice(null);
    setHint(`Enter the code from ${row.visitor_name.split(" ")[0]}'s badge email to continue.`);
    codeInput.current?.focus();
    codeInput.current?.scrollIntoView({ block: "center", behavior: "smooth" });
  }

  return (
    <section className="border-y border-line bg-white">
      <div className="mx-auto max-w-5xl px-5 py-14 sm:px-8 sm:py-16">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="text-xl font-bold sm:text-2xl">Today at reception</h2>
          {board && board.length > 0 && (
            <p className="text-sm text-ink-soft">
              {board.length} visit{board.length > 1 ? "s" : ""} planned
            </p>
          )}
        </div>

        {isLoading && <Spinner label="Loading today's visits" />}

        {board && board.length === 0 && (
          <p className="mt-6 text-ink-soft">
            Nothing is booked for today yet. Requested a visit? It appears here once the date
            comes round.
          </p>
        )}

        {board && board.length > 0 && (
          <ul className="mt-6 divide-y divide-line rounded-xl border border-line">
            {board.map((row) => (
              <li key={row.reference}>
                <button
                  type="button"
                  onClick={() => pickRow(row)}
                  className="flex w-full flex-wrap items-center gap-x-4 gap-y-1 px-4 py-4 text-left transition-colors hover:bg-lavender sm:px-6"
                >
                  {/* whitespace-nowrap and wide enough for "09:00 AM": a 12-hour
                      locale wrapped the meridiem onto its own line. */}
                  <span className="w-20 shrink-0 whitespace-nowrap font-mono text-sm text-ink-soft">
                    {row.scheduled_at ? formatClock(row.scheduled_at) : "--:--"}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-semibold text-ink">
                      {row.visitor_name}
                      {row.company && (
                        <span className="font-normal text-ink-soft"> · {row.company}</span>
                      )}
                    </span>
                    <span className="block truncate text-sm text-ink-soft">
                      {[row.department_name, row.host].filter(Boolean).join(" — ") ||
                        "Awaiting routing"}
                    </span>
                  </span>
                  <StateChip state={row.visit_state} />
                </button>
              </li>
            ))}
          </ul>
        )}

        <form
          className="mt-10 rounded-xl border border-line bg-lavender/40 p-6"
          onSubmit={(event) => {
            event.preventDefault();
            if (code.trim()) act.mutate({ action: "find", forCode: code.trim() });
          }}
        >
          {/* "Check your status" rather than "Check yourself in or out": the button below
              only looks the visit up. Whether checking in is even offered depends on what
              comes back -- a visitor still waiting on approval was being invited to do
              something the platform was about to refuse. */}
          <Label htmlFor="visit-code">Check your status</Label>
          <p className="mt-1 text-sm text-ink-soft">
            Enter the code from your badge email — the same one printed on the badge as{" "}
            <span className="font-mono">ID</span>. You can check yourself in or out from
            here once your visit is approved.
          </p>
          <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-center">
            <Input
              id="visit-code"
              ref={codeInput}
              className="h-12 font-mono uppercase sm:max-w-xs"
              placeholder="A1B2C3D4"
              autoComplete="off"
              spellCheck={false}
              maxLength={16}
              value={code}
              onChange={(event) => setCode(event.target.value)}
            />
            <Button variant="accent" type="submit" disabled={act.isPending || !code.trim()}>
              {act.isPending ? "Checking..." : "Find my visit"}
            </Button>
          </div>

          {failure && (
            <div className="mt-4">
              <Alert>{failure}</Alert>
            </div>
          )}
          {hint && (
            <div className="mt-4">
              <Alert tone="info">{hint}</Alert>
            </div>
          )}
          {notice && (
            <div className="mt-4">
              <Alert tone="success">{notice}</Alert>
            </div>
          )}

          {visit && (
            <div className="mt-5 rounded-lg border border-line bg-white p-5">
              <div className="flex flex-wrap items-center gap-2">
                <p className="font-bold text-ink">{visit.visitor_name}</p>
                <StateChip state={visit.visit_state} />
              </div>
              <p className="mt-1 text-sm text-ink-soft">
                {[visit.department_name, visit.host].filter(Boolean).join(" — ")}
                {visit.due_at && !visit.checked_out_at && visit.minutes_remaining != null && (
                  <>
                    {" · "}
                    {visit.minutes_remaining < 0
                      ? `${formatMinutes(visit.minutes_remaining)} over your time`
                      : `${formatMinutes(visit.minutes_remaining)} left`}
                  </>
                )}
              </p>

              {/* Approval first, then what you can do about it. A visitor who has just
                  typed their code is asking one question -- am I approved? -- and the
                  answer has to be a sentence, not only a chip they have to decode. */}
              <div className="mt-4">
                {visit.visit_state === "not_approved" ? (
                  <p className="text-sm text-ink-soft">
                    <span className="font-semibold text-amber-800">Pending approval.</span>{" "}
                    {visit.department_name ?? "Your host"} has not approved this visit yet, so
                    there is no badge to download. It arrives by email as soon as they do —
                    check back here or see reception.
                  </p>
                ) : (
                  <>
                    <p className="text-sm text-ink-soft">
                      <span className="font-semibold text-emerald-700">Approved.</span>{" "}
                      {visit.visit_state === "checked_out"
                        ? "This visit is closed. Ask reception if you need to come back in."
                        : "Your badge is ready — download it below, or use the copy in your email."}
                    </p>
                    <div className="mt-3 flex flex-wrap items-center gap-3">
                      {visit.badge_ready && <BadgeDownload code={visit.reference} />}
                      {visit.visit_state === "not_checked_in" && (
                        <Button
                          variant="accent"
                          type="button"
                          disabled={act.isPending}
                          onClick={() => act.mutate({ action: "in", forCode: visit.reference })}
                        >
                          <LogIn className="h-4 w-4" />
                          {act.isPending ? "Working..." : "Check in"}
                        </Button>
                      )}
                      {(visit.visit_state === "on_site" || visit.visit_state === "overdue") && (
                        <Button
                          variant="accent"
                          type="button"
                          disabled={act.isPending}
                          onClick={() => act.mutate({ action: "out", forCode: visit.reference })}
                        >
                          <LogOut className="h-4 w-4" />
                          {act.isPending ? "Working..." : "Check out"}
                        </Button>
                      )}
                    </div>
                    {(visit.visit_state === "on_site" || visit.visit_state === "overdue") && (
                      <p className="mt-2 text-sm text-ink-soft">
                        Handed anything in at the desk? Collect it there — checking out here
                        does not release your belongings.
                      </p>
                    )}
                  </>
                )}
              </div>
            </div>
          )}
        </form>
      </div>
    </section>
  );
}

/** Pulls the badge PNG and saves it. An object URL rather than an <a href> because
 * the code travels in a POST body -- putting it in a link would put it in browser
 * history, which is the thing publicApi keeps it out of everywhere else. */
function BadgeDownload({ code }: { code: string }) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);

  async function download() {
    setBusy(true);
    setFailed(null);
    try {
      const blob = await publicApi.badge(code);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `visitor-badge-${code}.png`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (error) {
      setFailed(error instanceof Error ? error.message : "We could not fetch your badge");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <Button variant="secondary" type="button" disabled={busy} onClick={download}>
        <Download className="h-4 w-4" />
        {busy ? "Fetching..." : "Download badge"}
      </Button>
      {failed && <p className="mt-1 text-sm text-red-700">{failed}</p>}
    </div>
  );
}

function StateChip({ state }: { state: VisitState }) {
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
