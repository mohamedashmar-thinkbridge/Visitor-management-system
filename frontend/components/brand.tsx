/** The company lockup: official wordmark plus what this product is.
 *
 * The SVG is vendored in /public rather than hotlinked from the corporate CDN --
 * the visitor portal has to render on a phone with a flaky connection at the front
 * door, and a broken logo is the first thing anyone notices.
 *
 * It is cropped to the name alone; the artwork's "there's a new way there" tagline is
 * clipped by its viewBox. See the comment in the SVG before changing that.
 *
 * A plain <img>, not next/image: the file is a 6KB vector, so there is nothing to
 * optimise and no layout shift to prevent. */
export function Brand({
  subtitle = "Visitor Desk",
  tone = "light",
  className = "",
}: {
  subtitle?: string | null;
  /** "light" for white surfaces, "dark" for a coloured one. Only "light" has callers
   * since the visitor header went white; kept for the next dark surface. */
  tone?: "light" | "dark";
  className?: string;
}) {
  return (
    <span className={`flex items-center gap-3 ${className}`}>
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img
        src="/thinkbridge-logo.svg"
        alt="thinkbridge"
        width={77}
        height={15}
        // ~153px wide at sm and up, in the range the company site's own nav uses. The
        // 5.1:1 lockup makes width a function of height, so the tightest surface sets
        // the ceiling: a 240px sidebar with 187px of usable width.
        className="h-6 w-auto sm:h-8"
      />
      {/* The subtitle is desktop-only. That was a hard constraint when the wordmark
          carried the tagline and rendered 225px wide -- most of a 360px phone's 320px
          content box, so the divider and this label overflowed into whatever sat
          beside them. Cropped to the name it is 111px on a phone, which leaves room
          again; the guard stays because nothing asked for it back. */}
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
