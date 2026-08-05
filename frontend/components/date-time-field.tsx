"use client";

import { CalendarDays, Clock } from "lucide-react";
import { useRef } from "react";
import { useController, useFormContext } from "react-hook-form";

import type { ControlProps } from "@/components/field-registry";
import { FieldError, Input } from "@/components/ui";
import { rulesFor } from "@/lib/rhf-rules";
import { cn, formatDateValue, formatTimeValue, isoDate, isoTime } from "@/lib/utils";

/** Date and time.
 *
 * Still `<input type="date">` / `type="time"` underneath -- on a phone or tablet
 * that is the OS calendar and clock wheel, which no JavaScript picker will beat
 * for touch. What was missing around it, and is added here:
 *
 *  - tapping anywhere on the control opens the picker (`showPicker`), instead of
 *    the tiny native icon being the only hit target
 *  - shortcut chips for the values reception actually types (today, tomorrow, now)
 *  - the value echoed back in words, so "2026-08-10" is verifiable at a glance
 *    and an off-by-one month is obvious before submitting
 */
export function DateTimeField({ field, name }: ControlProps) {
  const isDate = field.type === "date";
  const { control } = useFormContext();
  const {
    field: { value, onChange, onBlur, ref },
    fieldState: { error },
  } = useController({ name, control, rules: rulesFor(field) });
  const inputRef = useRef<HTMLInputElement | null>(null);

  const text = typeof value === "string" ? value : "";
  const chips = isDate
    ? [
        { label: "Today", value: isoDate(0) },
        { label: "Tomorrow", value: isoDate(1) },
        { label: "Next week", value: isoDate(7) },
      ]
    : [
        { label: "Now", value: isoTime() },
        { label: "09:00", value: "09:00" },
        { label: "14:00", value: "14:00" },
      ];

  /** Not supported on Firefox or older Safari, where the native icon still works. */
  function openPicker() {
    inputRef.current?.showPicker?.();
  }

  return (
    <div className="space-y-2">
      <div className="relative">
        <Input
          id={name}
          type={isDate ? "date" : "time"}
          value={text}
          readOnly={field.read_only}
          invalid={!!error}
          className={cn("h-12 pr-11", isDate && "min-w-[10rem]")}
          onChange={(event) => onChange(event.target.value)}
          onBlur={onBlur}
          onClick={field.read_only ? undefined : openPicker}
          ref={(node) => {
            inputRef.current = node;
            ref(node);
          }}
        />
        <button
          type="button"
          tabIndex={-1}
          aria-hidden
          disabled={field.read_only}
          onClick={openPicker}
          className="absolute inset-y-0 right-0 flex w-11 items-center justify-center text-ink-soft"
        >
          {isDate ? <CalendarDays className="h-5 w-5" /> : <Clock className="h-5 w-5" />}
        </button>
      </div>

      {!field.read_only && (
        <div className="flex flex-wrap gap-2">
          {chips.map((chip) => (
            <button
              key={chip.label}
              type="button"
              onClick={() => onChange(chip.value)}
              aria-pressed={text === chip.value}
              className={cn(
                "rounded-full px-3 py-1.5 text-xs font-semibold transition-colors",
                text === chip.value
                  ? "bg-brand-600 text-white"
                  : "bg-lavender-200 text-brand-700 hover:bg-brand-100",
              )}
            >
              {chip.label}
            </button>
          ))}
        </div>
      )}

      {text && (
        <p className="text-sm text-ink-soft">
          {isDate ? formatDateValue(text) : formatTimeValue(text)}
        </p>
      )}
      <FieldError>{error?.message}</FieldError>
    </div>
  );
}
