"use client";

import { CalendarDays, Clock } from "lucide-react";
import { useRef } from "react";
import { useController, useFormContext } from "react-hook-form";

import { FieldError, Input, Label } from "@/components/ui";
import { rulesFor } from "@/lib/rhf-rules";
import type { FieldDef } from "@/lib/types";
import { cn, formatDateValue, formatTimeValue, isoDate, isoTime } from "@/lib/utils";

/** A date field and the time field that follows it, as one question.
 *
 * "When are you visiting?" is one thing a visitor decides, and asking it as two
 * stacked fields with two labels and two rows of shortcut chips made the middle of the
 * form look like a settings screen. They stay two template fields and two answers --
 * the platform still stores a date and a time, and `scheduled_at` is still derived from
 * them -- but they are asked once.
 *
 * Still `<input type="date">` / `type="time"` underneath. Clicking either one opens the
 * browser's own calendar or clock, which on a phone or tablet is the OS wheel: no
 * JavaScript picker beats it for touch, and it is keyboard- and screen-reader-correct
 * for free. The presets are here because reception types "today" all day long.
 */
export function WhenField({
  dateField,
  timeField,
}: {
  dateField: FieldDef;
  timeField: FieldDef;
}) {
  const { control } = useFormContext();
  const date = useController({ name: dateField.key, control, rules: rulesFor(dateField) });
  const time = useController({ name: timeField.key, control, rules: rulesFor(timeField) });

  const dateRef = useRef<HTMLInputElement | null>(null);
  const timeRef = useRef<HTMLInputElement | null>(null);

  const dateText = typeof date.field.value === "string" ? date.field.value : "";
  const timeText = typeof time.field.value === "string" ? time.field.value : "";
  const readOnly = dateField.read_only || timeField.read_only;
  const required = dateField.required || timeField.required;

  // "Visit Date" -> "Visit Date & Time". Derived from the template's own label rather
  // than hardcoded, so a Contractor form calling it "Start Date" reads correctly too.
  const heading = /date$/i.test(dateField.label)
    ? `${dateField.label} & Time`
    : `${dateField.label} & ${timeField.label}`;

  const presets = [
    { label: "Today", apply: () => date.field.onChange(isoDate(0)) },
    { label: "Tomorrow", apply: () => date.field.onChange(isoDate(1)) },
    { label: "Next week", apply: () => date.field.onChange(isoDate(7)) },
    { label: "Now", apply: () => time.field.onChange(isoTime()) },
    { label: "09:00", apply: () => time.field.onChange("09:00") },
    { label: "14:00", apply: () => time.field.onChange("14:00") },
  ];
  const active = new Set(
    [
      dateText === isoDate(0) && "Today",
      dateText === isoDate(1) && "Tomorrow",
      dateText === isoDate(7) && "Next week",
      timeText === "09:00" && "09:00",
      timeText === "14:00" && "14:00",
    ].filter(Boolean) as string[],
  );

  const error = date.fieldState.error?.message ?? time.fieldState.error?.message;

  return (
    <fieldset>
      <Label htmlFor={dateField.key} title={dateField.tooltip ?? undefined}>
        {heading}
        {required && (
          <span className="ml-1 text-rose-600" aria-hidden>
            *
          </span>
        )}
      </Label>
      {dateField.description && (
        <p className="mt-0.5 text-sm text-ink-soft">{dateField.description}</p>
      )}

      <div className="mt-1.5 flex flex-col gap-2 sm:flex-row">
        <Picker
          name={dateField.key}
          type="date"
          icon={<CalendarDays className="h-5 w-5" />}
          value={dateText}
          invalid={!!date.fieldState.error}
          readOnly={readOnly}
          inputRef={dateRef}
          controllerRef={date.field.ref}
          onChange={date.field.onChange}
          onBlur={date.field.onBlur}
          className="sm:flex-[3]"
        />
        <Picker
          name={timeField.key}
          type="time"
          icon={<Clock className="h-5 w-5" />}
          value={timeText}
          invalid={!!time.fieldState.error}
          readOnly={readOnly}
          inputRef={timeRef}
          controllerRef={time.field.ref}
          onChange={time.field.onChange}
          onBlur={time.field.onBlur}
          className="sm:flex-[2]"
        />
      </div>

      {!readOnly && (
        <div className="mt-2 flex flex-wrap gap-2">
          {presets.map((preset) => (
            <button
              key={preset.label}
              type="button"
              onClick={preset.apply}
              aria-pressed={active.has(preset.label)}
              className={cn(
                "rounded-full px-3 py-1.5 text-xs font-semibold transition-colors",
                active.has(preset.label)
                  ? "bg-brand-600 text-white"
                  : "bg-lavender-200 text-brand-700 hover:bg-brand-100",
              )}
            >
              {preset.label}
            </button>
          ))}
        </div>
      )}

      {/* The answer echoed back in words. "2026-08-10" is not verifiable at a glance,
          and an off-by-one month should be obvious before submitting, not after. */}
      {(dateText || timeText) && (
        <p className="mt-2 text-sm font-medium text-ink">
          {[dateText && formatDateValue(dateText), timeText && formatTimeValue(timeText)]
            .filter(Boolean)
            .join(" at ")}
        </p>
      )}
      <FieldError>{error}</FieldError>
    </fieldset>
  );
}

function Picker({
  name,
  type,
  icon,
  value,
  invalid,
  readOnly,
  inputRef,
  controllerRef,
  onChange,
  onBlur,
  className,
}: {
  name: string;
  type: "date" | "time";
  icon: React.ReactNode;
  value: string;
  invalid: boolean;
  readOnly?: boolean;
  inputRef: React.MutableRefObject<HTMLInputElement | null>;
  controllerRef: (node: HTMLInputElement | null) => void;
  onChange: (value: string) => void;
  onBlur: () => void;
  className?: string;
}) {
  /** Not supported on Firefox or older Safari, where the native icon still works. */
  const open = () => inputRef.current?.showPicker?.();

  return (
    <div className={cn("relative", className)}>
      <Input
        id={name}
        type={type}
        value={value}
        readOnly={readOnly}
        invalid={invalid}
        className="h-12 pr-11"
        onChange={(event) => onChange(event.target.value)}
        onBlur={onBlur}
        // The whole control is the hit target, not just the native icon.
        onClick={readOnly ? undefined : open}
        ref={(node) => {
          inputRef.current = node;
          controllerRef(node);
        }}
      />
      <button
        type="button"
        tabIndex={-1}
        aria-hidden
        disabled={readOnly}
        onClick={open}
        className="absolute inset-y-0 right-0 flex w-11 items-center justify-center text-ink-soft"
      >
        {icon}
      </button>
    </div>
  );
}
