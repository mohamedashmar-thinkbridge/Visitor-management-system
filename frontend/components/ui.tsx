/* Primitives in the shadcn/ui spirit -- owned, copy-pasteable, Tailwind-only.
 * ponytail: hand-written rather than pulled through the shadcn CLI. Six
 * components did not justify a generator, a registry and a components.json; the
 * CLI is still there if the set grows. */
"use client";

import { cva, type VariantProps } from "class-variance-authority";
import { MoreVertical, X } from "lucide-react";
import * as React from "react";
import { createPortal } from "react-dom";

import { cn } from "@/lib/utils";

const button = cva(
  "inline-flex items-center justify-center gap-2 rounded-lg font-semibold transition-colors disabled:pointer-events-none disabled:opacity-50",
  {
    variants: {
      variant: {
        primary: "bg-brand-600 text-white hover:bg-brand-700",
        secondary: "bg-brand-50 text-brand-700 hover:bg-brand-100",
        outline: "border border-line text-ink hover:bg-lavender",
        ghost: "text-ink-soft hover:bg-lavender hover:text-ink",
        danger: "bg-rose-600 text-white hover:bg-rose-700",
        // The visitor portal's primary. That surface is the company's own purple and
        // orange, while the brand-* violet above belongs to the staff app behind the
        // login. A violet button on the lobby page reads as a different product.
        accent: "bg-accent text-white hover:bg-[#c25603]",
      },
      size: {
        sm: "h-9 px-3 text-sm",
        md: "h-11 px-5",
        // The desk's primary action, sized for a thumb on a tablet at arm's length.
        lg: "h-14 px-6 text-lg",
        icon: "h-9 w-9",
      },
    },
    defaultVariants: { variant: "primary", size: "md" },
  },
);

export function Button({
  className,
  variant,
  size,
  ...props
}: React.ComponentProps<"button"> & VariantProps<typeof button>) {
  return <button className={cn(button({ variant, size }), className)} {...props} />;
}

const controlBase =
  "w-full rounded-lg border bg-white px-3 py-2 text-ink placeholder:text-ink-soft/60 disabled:bg-lavender disabled:text-ink-soft";

export const Input = React.forwardRef<
  HTMLInputElement,
  React.ComponentProps<"input"> & { invalid?: boolean }
>(function Input({ className, invalid, ...props }, ref) {
  return (
    <input
      ref={ref}
      aria-invalid={invalid || undefined}
      className={cn(controlBase, "h-11", invalid ? "border-rose-400" : "border-line", className)}
      {...props}
    />
  );
});

export const Textarea = React.forwardRef<
  HTMLTextAreaElement,
  React.ComponentProps<"textarea"> & { invalid?: boolean }
>(function Textarea({ className, invalid, ...props }, ref) {
  return (
    <textarea
      ref={ref}
      rows={4}
      aria-invalid={invalid || undefined}
      className={cn(controlBase, invalid ? "border-rose-400" : "border-line", className)}
      {...props}
    />
  );
});

export const Select = React.forwardRef<
  HTMLSelectElement,
  React.ComponentProps<"select"> & { invalid?: boolean }
>(function Select({ className, invalid, ...props }, ref) {
  return (
    <select
      ref={ref}
      aria-invalid={invalid || undefined}
      className={cn(
        controlBase,
        // h-12, not the base h-11: matches the date/time inputs it sits beside on the
        // same form, which draw their own picker button at that height.
        "h-12 appearance-none bg-[length:16px] bg-[right_0.75rem_center] bg-no-repeat pr-9",
        invalid ? "border-rose-400" : "border-line",
        className,
      )}
      style={{
        backgroundImage:
          "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16' fill='%236b7280'%3E%3Cpath d='M4 6l4 4 4-4'/%3E%3C/svg%3E\")",
      }}
      {...props}
    />
  );
});

export function Label({ className, ...props }: React.ComponentProps<"label">) {
  return (
    <label
      className={cn("block text-sm font-semibold text-ink", className)}
      {...props}
    />
  );
}

export function FieldError({ children }: { children?: React.ReactNode }) {
  if (!children) return null;
  return (
    <p role="alert" className="mt-1 text-sm text-rose-600">
      {children}
    </p>
  );
}

export function Card({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      className={cn("rounded-xl border border-line bg-white p-6", className)}
      {...props}
    />
  );
}

const STATUS_STYLES: Record<string, string> = {
  pending: "bg-amber-50 text-amber-700",
  approved: "bg-emerald-50 text-emerald-700",
  rejected: "bg-rose-50 text-rose-700",
  published: "bg-emerald-50 text-emerald-700",
  draft: "bg-lavender-200 text-brand-700",
  archived: "bg-slate-100 text-slate-600",
};

export function StatusBadge({ status }: { status: string }) {
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-full px-2.5 py-1 text-xs font-semibold capitalize",
        STATUS_STYLES[status] ?? "bg-lavender-200 text-brand-700",
      )}
    >
      {status}
    </span>
  );
}

export function Spinner({ label = "Loading" }: { label?: string }) {
  return (
    <div className="flex items-center gap-3 py-10 text-ink-soft" role="status">
      <span className="h-4 w-4 animate-spin rounded-full border-2 border-brand-200 border-t-brand-600" />
      {label}
    </div>
  );
}

export function Alert({
  children,
  tone = "error",
}: {
  children: React.ReactNode;
  tone?: "error" | "info" | "success" | "warning";
}) {
  const tones = {
    error: "bg-rose-50 text-rose-700",
    info: "bg-brand-50 text-brand-700",
    success: "bg-emerald-50 text-emerald-700",
    // Amber, matching the overdue banner: "this is misconfigured" is not a failed
    // action, and rose reads as one.
    warning: "bg-amber-50 text-amber-900",
  };
  return (
    <div role="alert" className={cn("rounded-lg px-4 py-3 text-sm", tones[tone])}>
      {children}
    </div>
  );
}

/** Visit outcome, not submission status: whether the person actually turned up.
 * Mirrors `visit_state_of` in backend/app/models.py, plus the `no_show` the audit
 * filter adds on top of it. */
export const OUTCOME_LABELS: Record<string, [label: string, className: string]> = {
  not_approved: ["Not approved", "bg-lavender-200 text-brand-700"],
  not_checked_in: ["Expected", "bg-brand-50 text-brand-700"],
  on_site: ["On site", "bg-emerald-50 text-emerald-700"],
  overdue: ["Overdue", "bg-amber-100 text-amber-800"],
  checked_out: ["Visited", "bg-slate-100 text-slate-600"],
  no_show: ["No show", "bg-rose-50 text-rose-700"],
};

/** The outcome to show for a row: `visit_state`, plus the one case the server does not
 * return.
 *
 * `visit_state_of` in backend/app/models.py answers five values and `no_show` is not
 * among them -- it exists only as a filter (`_state_conditions` in services/reporting.py)
 * because "approved, never arrived, and the slot has gone" needs a condition the five
 * states do not carry. Rendering `visit_state` raw therefore labels a visit nobody is
 * expecting any more as "Expected", which is merely odd on the audit log and actively
 * wrong in the Requests screen's History tab, where every row is by definition finished.
 *
 * Derived from the same three fields the server's filter uses, so the badge and the
 * `no_show` filter cannot disagree about which rows are no-shows. Kept here rather than
 * in either page because both now render it -- the rule Pagination above was extracted
 * under. A missing `scheduled_at` is not a no-show: no date was ever set, so none has
 * passed. Matches `_settled_clauses`, which excludes nulls for the same reason. */
export function outcomeOf(row: {
  visit_state: string;
  status: string;
  scheduled_at: string | null;
}): string {
  if (row.status !== "approved" || row.visit_state !== "not_checked_in") return row.visit_state;
  if (!row.scheduled_at) return row.visit_state;
  return new Date(row.scheduled_at) < new Date() ? "no_show" : row.visit_state;
}

export function OutcomeBadge({ state }: { state: string }) {
  const [label, tone] = OUTCOME_LABELS[state] ?? [state, "bg-lavender-200 text-brand-700"];
  return (
    <span
      className={cn("inline-flex items-center rounded-full px-2.5 py-1 text-xs font-semibold", tone)}
    >
      {label}
    </span>
  );
}

/** The pager both paginated tables use. Extracted only once there were two of them --
 * and only the identical part: the page-size control belongs to the audit log, which
 * is the one people export a hundred rows at a time from. */
export function Pagination({
  page,
  pageSize,
  total,
  busy,
  onPage,
}: {
  page: number;
  pageSize: number;
  total: number;
  busy?: boolean;
  onPage: (page: number) => void;
}) {
  const lastPage = Math.max(1, Math.ceil(total / pageSize));
  if (total <= pageSize) return null;
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 text-sm text-ink-soft">
      <span>
        Page {page} of {lastPage} · {total.toLocaleString()} total
      </span>
      <div className="flex gap-2">
        <Button
          variant="outline"
          size="sm"
          disabled={page <= 1 || busy}
          onClick={() => onPage(page - 1)}
        >
          Previous
        </Button>
        <Button
          variant="outline"
          size="sm"
          disabled={page >= lastPage || busy}
          onClick={() => onPage(page + 1)}
        >
          Next
        </Button>
      </div>
    </div>
  );
}

export function EmptyState({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="rounded-xl bg-lavender px-6 py-14 text-center">
      <p className="font-semibold text-ink">{title}</p>
      {hint && <p className="mt-1 text-sm text-ink-soft">{hint}</p>}
    </div>
  );
}

/** A three-dot trigger and a dropdown of `MenuItem`s.
 *
 * Portaled to `document.body` rather than positioned inline: both tables that use
 * this wrap in `overflow-x-auto` for horizontal scroll, which would clip an
 * absolutely-positioned dropdown living inside it. Position is computed from the
 * trigger's own bounding box on open, so it tracks wherever the row happens to be. */
export function Menu({ label, children }: { label: string; children: React.ReactNode }) {
  const [open, setOpen] = React.useState(false);
  const [pos, setPos] = React.useState({ top: 0, left: 0 });
  const buttonRef = React.useRef<HTMLButtonElement>(null);
  const menuRef = React.useRef<HTMLDivElement>(null);

  React.useEffect(() => {
    if (!open) return;
    function onPointerDown(event: MouseEvent) {
      const target = event.target as Node;
      if (menuRef.current?.contains(target) || buttonRef.current?.contains(target)) return;
      setOpen(false);
    }
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  const toggle = () => {
    if (!open && buttonRef.current) {
      const rect = buttonRef.current.getBoundingClientRect();
      setPos({ top: rect.bottom + 4, left: rect.right });
    }
    setOpen((current) => !current);
  };

  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={toggle}
        className="inline-flex h-9 w-9 items-center justify-center rounded-lg text-ink-soft hover:bg-lavender hover:text-ink"
      >
        <MoreVertical className="h-4 w-4" />
      </button>
      {open &&
        createPortal(
          <div
            ref={menuRef}
            role="menu"
            style={{ position: "fixed", top: pos.top, left: pos.left, transform: "translateX(-100%)" }}
            className="z-50 min-w-[10rem] overflow-hidden rounded-lg border border-line bg-white py-1 shadow-lg"
            onClick={() => setOpen(false)}
          >
            {children}
          </div>,
          document.body,
        )}
    </>
  );
}

export function MenuItem({
  danger,
  className,
  ...props
}: React.ComponentProps<"button"> & { danger?: boolean }) {
  return (
    <button
      type="button"
      role="menuitem"
      className={cn(
        "block w-full px-3 py-2 text-left text-sm text-ink hover:bg-lavender disabled:pointer-events-none disabled:opacity-50",
        danger && "text-rose-700 hover:bg-rose-50",
        className,
      )}
      {...props}
    />
  );
}

/** A form-holding confirmation the plain `window.confirm()` used elsewhere in these
 * screens can't express. Wraps the native `<dialog>` element rather than hand-rolling
 * a backdrop and focus trap -- both come free with `showModal()`. */
export function Modal({
  open,
  onClose,
  title,
  children,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  children: React.ReactNode;
}) {
  const ref = React.useRef<HTMLDialogElement>(null);

  React.useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) dialog.close();
  }, [open]);

  return (
    <dialog
      ref={ref}
      onClose={onClose}
      onCancel={onClose}
      // ponytail: m-auto restores the <dialog> UA centering that Tailwind preflight's `margin: 0` wipes out.
      className="m-auto w-full max-w-md rounded-xl border border-line bg-white p-6 shadow-xl backdrop:bg-ink/40"
    >
      <div className="flex items-start justify-between gap-4">
        <h2 className="text-lg font-bold text-ink">{title}</h2>
        <button type="button" aria-label="Close" onClick={onClose} className="text-ink-soft hover:text-ink">
          <X className="h-5 w-5" />
        </button>
      </div>
      <div className="mt-4">{children}</div>
    </dialog>
  );
}
