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
      {subtitle && (
        <>
          <span
            aria-hidden
            className={`h-5 w-px ${tone === "dark" ? "bg-white/25" : "bg-line"}`}
          />
          <span
            className={`text-sm font-semibold ${tone === "dark" ? "text-white" : "text-ink"}`}
          >
            {subtitle}
          </span>
        </>
      )}
    </span>
  );
}
