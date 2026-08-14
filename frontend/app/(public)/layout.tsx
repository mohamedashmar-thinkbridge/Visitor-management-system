import Link from "next/link";

import { Brand } from "@/components/brand";

/** Shell for everything a visitor sees. Its own route group because it must NOT
 * inherit the authenticated layout -- no session check, no nav, no overstay
 * banner. The company's own purple and orange rather than the app's brighter violet:
 * this surface belongs to the company, the one behind the login belongs to the
 * platform. */
export default function PublicLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex min-h-screen flex-col bg-white">
      {/* White with a hairline, matching the company site's own nav, and carrying the
          wordmark alone -- no "Visitors" subtitle. The purple starts at the hero
          immediately below, so the header reads as the company's and the band under it
          as this product's. */}
      <header className="border-b border-line bg-white">
        {/* The lockup plus "Staff login" once overran a 360px phone; cropping the
            tagline out of the wordmark bought back ~150px, so this is no longer tight.
            The nowrap and the narrower sub-sm padding stay -- they cost nothing and the
            link is still the wrong thing to let wrap. */}
        <div className="mx-auto flex max-w-5xl items-center gap-2 px-5 py-4 sm:gap-4 sm:px-8">
          <Link href="/" className="rounded-sm">
            <Brand subtitle={null} />
          </Link>
          {/* Orange outline, ink label, bold. Hover fills with #c25603 rather than
              --color-accent: white on the brighter orange is 3.5:1, which fails AA at
              13px, and white on this deeper shade clears 4.5:1. */}
          <Link
            href="/login"
            className="ml-auto shrink-0 whitespace-nowrap rounded-lg border-2 border-accent px-3 py-2 text-sm font-bold text-ink transition-colors hover:border-[#c25603] hover:bg-[#c25603] hover:text-white sm:px-4"
          >
            Staff login
          </Link>
        </div>
      </header>

      <main className="flex-1">{children}</main>

      {/* bg-black/90, verbatim: thinkbridge.com's own footer section
          (class="footer-black") computes to background-color: rgba(0,0,0,0.9), not
          pure black -- matching the class name rather than the computed value would
          have been the wrong 10%. Text flips to white on it, the same swap the hero
          and services bands make for the same reason. */}
      <footer className="bg-black/90">
        <div className="mx-auto max-w-5xl px-5 py-8 text-sm text-white/70 sm:px-8">
          {/* House style bolds "think" and leaves the rest of the wordmark at the
              body weight, the same split the services rows use. */}
          <p className="text-white">
            <span className="font-bold">think</span>
            <span className="font-normal">bridge</span> visitor desk
          </p>
          <p className="mt-1 max-w-xl">
            Requests are reviewed by your host&apos;s department. Your details are held only for
            the visit and the security record that goes with it.
          </p>

          {/* The two certifications from the company site's own footer, vendored the
              same way as the services band's offering images -- plain <img>, already
              sized for its box. */}
          <div className="mt-6 flex items-center gap-6">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src="/gptw-certificate.webp"
              alt="Great Place to Work certified"
              loading="lazy"
              className="h-14 w-auto object-contain"
            />
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src="/iso-certificate.png"
              alt="ISO 27001 certified"
              loading="lazy"
              className="h-14 w-auto object-contain"
            />
          </div>

          {/* Same copyright line and legal links as thinkbridge.com's own footer --
              those pages live on the company site, not this portal, so they point
              there (verified live, both 200) rather than to a 404 on this domain. */}
          <div className="mt-6 flex flex-wrap items-center gap-3 border-t border-white/15 pt-5">
            <p>Copyright © {new Date().getFullYear()} thinkbridge</p>
            <span aria-hidden className="text-white/30">|</span>
            <a
              href="https://www.thinkbridge.com/privacy-policy"
              target="_blank"
              rel="noreferrer"
              className="hover:text-white"
            >
              Privacy Policy
            </a>
            <span aria-hidden className="text-white/30">|</span>
            <a
              href="https://www.thinkbridge.com/terms-and-conditions"
              target="_blank"
              rel="noreferrer"
              className="hover:text-white"
            >
              Terms &amp; Conditions
            </a>
          </div>
        </div>
      </footer>
    </div>
  );
}
