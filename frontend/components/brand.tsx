/** The company lockup: official wordmark plus what this product is.
 *
 * The SVG is vendored in /public rather than hotlinked from the corporate CDN --
 * the visitor portal has to render on a phone with a flaky connection at the front
 * door, and a broken logo is the first thing anyone notices.
 *
 * A plain <img>, not next/image: the file is a 6KB vector, so there is nothing to
 * optimise and no layout shift to prevent. */
export function Brand({
  subtitle = "Visitor Desk",
  tone = "light",
  className = "",
}: {
  subtitle?: string | null;
  /** "light" for white surfaces, "dark" for the navy header. */
  tone?: "light" | "dark";
  className?: string;
}) {
  return (
    <span className={`flex items-center gap-3 ${className}`}>
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img
        src="/thinkbridge-logo.svg"
        alt="thinkbridge"
        width={148}
        height={16}
        className="h-4 w-auto sm:h-[18px]"
      />
      {/* The subtitle is desktop-only. The wordmark renders 225px wide (it carries the
          tagline, not just the name), which is most of a 360px phone's 320px content
          box -- so the divider and this label had nowhere to go and overflowed into
          whatever sat beside them: "Staff login" on the visitor portal, the account
          menu in the app. Dropped rather than truncated, because "Visi..." next to a
          logo reads as a rendering fault. */}
      {subtitle && (
        <>
          <span
            aria-hidden
            className={`hidden h-5 w-px sm:block ${tone === "dark" ? "bg-white/25" : "bg-line"}`}
          />
          <span
            className={`hidden text-sm font-semibold sm:inline ${tone === "dark" ? "text-white" : "text-ink"}`}
          >
            {subtitle}
          </span>
        </>
      )}
    </span>
  );
}
