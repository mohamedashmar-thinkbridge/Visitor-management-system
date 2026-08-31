"use client";

/** The last resort: the root layout itself threw, so it is being replaced.
 *
 * Two constraints make this file look unlike every other one in the app, and both come
 * from the Next docs for this convention rather than from taste:
 *
 *   * it must render its own <html> and <body>, because there is no layout left, and
 *   * it does not get globals.css -- so `bg-lavender`, `text-ink`, the Mulish variable
 *     and every other Tailwind class here would be inert.
 *
 * Hence inline styles with the literal values from app/globals.css. They are duplicated
 * on purpose and the token names are written next to them, so that a palette change shows
 * up here as a stale comment rather than as a page that silently stops matching.
 *
 * `metadata` is unsupported in this file; React's own <title> element is not.
 *
 * The logo still works, because components/brand.tsx renders a plain <img> from /public
 * and needs no CSS -- but it is inlined here anyway rather than imported, since anything
 * pulled in is one more module that has to have survived whatever broke the layout.
 */
export default function GlobalError({
  error,
  retry,
}: {
  error: Error & { digest?: string };
  retry: () => void;
}) {
  const ink = "#1f1235"; // --color-ink
  const inkSoft = "#6b7280"; // --color-ink-soft
  const lavender = "#f6f4ff"; // --color-lavender
  const line = "#e7e3f5"; // --color-line
  const brand = "#6d28d9"; // --color-brand-600

  return (
    <html lang="en">
      <body
        style={{
          margin: 0,
          minHeight: "100vh",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          padding: "2rem 1.25rem",
          background: lavender,
          color: ink,
          fontFamily: '"Avenir Next LT Pro", "Avenir Next", system-ui, sans-serif',
          WebkitFontSmoothing: "antialiased",
        }}
      >
        <title>Something went wrong</title>
        <div
          style={{
            width: "100%",
            maxWidth: "32rem",
            background: "#ffffff",
            border: `1px solid ${line}`,
            borderRadius: "0.75rem",
            padding: "2.5rem 2rem",
            textAlign: "center",
          }}
        >
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src="/thinkbridge-logo.svg" alt="thinkbridge" width={77} height={15} style={{ height: "1.75rem", width: "auto" }} />

          <h1 style={{ margin: "2rem 0 0", fontSize: "1.25rem", fontWeight: 700 }}>
            Something went wrong
          </h1>
          <p style={{ margin: "0.5rem 0 0", fontSize: "0.875rem", color: inkSoft }}>
            The page could not be loaded. Try again — if it keeps happening, tell reception
            and quote the reference below.
          </p>
          {error.digest && (
            <p style={{ margin: "0.75rem 0 0", fontSize: "0.75rem", color: inkSoft, fontFamily: "ui-monospace, monospace" }}>
              Reference: {error.digest}
            </p>
          )}

          <div style={{ marginTop: "2rem", display: "flex", gap: "0.75rem", justifyContent: "center", flexWrap: "wrap" }}>
            <button
              type="button"
              onClick={() => retry()}
              style={{
                background: brand,
                color: "#ffffff",
                border: "none",
                borderRadius: "0.5rem",
                padding: "0.5rem 1rem",
                fontSize: "0.875rem",
                fontWeight: 600,
                fontFamily: "inherit",
                cursor: "pointer",
              }}
            >
              Try again
            </button>
            {/* A plain anchor, not next/link, and the rule is silenced rather than
                obeyed: this file only renders because the root layout threw, so a
                client-side route transition would be asking the thing that just broke to
                carry us somewhere. A full page load is the point. */}
            {/* eslint-disable-next-line @next/next/no-html-link-for-pages */}
            <a
              href="/"
              style={{
                border: `1px solid ${line}`,
                color: ink,
                borderRadius: "0.5rem",
                padding: "0.5rem 1rem",
                fontSize: "0.875rem",
                fontWeight: 600,
                textDecoration: "none",
              }}
            >
              Back to the visitor portal
            </a>
          </div>
        </div>
      </body>
    </html>
  );
}
