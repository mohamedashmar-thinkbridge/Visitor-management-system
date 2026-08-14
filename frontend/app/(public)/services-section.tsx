"use client";

import { ArrowUpRight } from "lucide-react";
import { useState } from "react";

/** thinkbridge's three offerings, matching the `#service-main` section of
 * thinkbridge.com. Copy, colours, proportions, easing and behaviour are taken from the
 * live site; its heading face is Test Tiempos Headline, which is not licensed to us, so
 * headings are set in the app's own Mulish/Avenir stack.
 *
 * How the site builds it, and why this mirrors it:
 *   - `.tab-flex` is a flex row at least 580px tall: illustration LEFT at 35%, the
 *     offering list RIGHT at 65% behind 40px of padding.
 *   - Each row is one `<a data-link="/thinkai">` wrapping the name, the description and
 *     the capability grid. The whole row is the link, not a button with a link in it.
 *   - Pointing at a row opens it. The description and each capability column start at
 *     `opacity:0; translate3d(0,10px,0)` and animate in, staggered.
 *   - The illustration belongs to the left column and swaps as rows open, which is why
 *     this is a state-driven island rather than a stack of <details>.
 *
 * Hover cannot be the only way in, so focus opens a row too (keyboard) and on a
 * pointer without hover every row is open from the start -- see NO_HOVER below. */

const OFFERINGS = [
  {
    /** Wordmarks split so "think" carries the bold, per the house style. */
    prefix: "think",
    name: "AI",
    /** The site's own `data-link`, absolute because we are not on that domain. */
    href: "https://www.thinkbridge.com/thinkai",
    headline: "Outcome-oriented AI transformation for businesses",
    body: "Working with you to understand how your business runs, surface AI and automation opportunities worth pursuing, and hand you a roadmap you can act on — or let us help you make it real.",
    capabilities: [
      "AI Maturity Assessment",
      "AI Agent Strategy & Design",
      "AI Integration & Deployment",
      "AI Governance & Usage Frameworks",
    ],
    image: { src: "/think-ai.webp", width: 560, height: 560 },
  },
  {
    prefix: "think",
    name: "One",
    href: "https://www.thinkbridge.com/thinkone",
    headline: "AI-native business systems, using our proprietary 6-step method.",
    body: "For the internal operating layer of your business. Business systems built with precision on your data and tech stack for optimal efficiency.",
    capabilities: [
      "Business Operating Systems",
      "ERP Replacement & Consolidation",
      "PE Carve-out & TSA Exit Systems",
      "Managed Care (thinkCare)",
    ],
    image: { src: "/think-one.webp", width: 560, height: 560 },
  },
  {
    prefix: "think",
    name: "Team",
    href: "https://www.thinkbridge.com/thinkteam",
    headline: "Agentic Pods. AI-augmented expert teams.",
    body: "Agentic, product thinking, dedicated pod of senior engineers paired with AI Agents for customer-facing apps, AI features, and platform engineering.",
    capabilities: [
      "AI Ops & Agent Infrastructure",
      "Customer-facing Software",
      "Agentic Engineering Pods",
      "Fractional Technology Leadership",
    ],
    image: { src: "/think-team.webp", width: 720, height: 636 },
  },
];

/** The site's `.line-gradient`: 1px, orange fading through half-white to nothing. */
const HAIRLINE = "h-px bg-[linear-gradient(273deg,#df6404,#ffffff80_62%,#fff0)]";

/** A pointer that cannot hover gets every row open, because there is no gesture left
 * that reveals one: a tap on these rows follows the link. Keyed off the input device
 * rather than the viewport, so a hover-less large tablet is covered too. */
const NO_HOVER = "[@media(hover:none)]:block";

/** opacity 0 -> 1 with a 10px rise, which is the site's own reveal, staggered down the
 * panel the way its three interaction targets fire in sequence. `both` holds the
 * from-state through the delay, or each element would flash in before animating.
 *
 * Written out rather than built from a delay argument: Tailwind finds class names by
 * scanning this file as text, so an interpolated `${delay}ms` produces a class that is
 * never generated and an element that never animates. */
const RISE = "animate-[tb-rise_.4s_ease-out_both]";
const RISE_60 = "animate-[tb-rise_.4s_ease-out_60ms_both]";
const RISE_120 = "animate-[tb-rise_.4s_ease-out_120ms_both]";

export function ServicesSection() {
  const [active, setActive] = useState(0);
  const shown = OFFERINGS[active];

  return (
    // The site's .services-section background, verbatim. Near-black over the page's
    // white down to #1b1833 -- which is all but the app's own --color-ink, so the band
    // reads as part of this product rather than pasted in from elsewhere.
    <section id="services" className="bg-[linear-gradient(#000000e6,#1b1833)] text-white">
      <div className="mx-auto max-w-5xl px-5 py-12 sm:px-8 sm:py-24">
        <p className="text-sm font-bold uppercase tracking-[0.18em] text-accent">What we do</p>
        <h2 className="mt-4 max-w-2xl text-2xl font-bold leading-tight sm:text-4xl">
          One accountable team. Three core offerings.
        </h2>
        <p className="mt-4 text-lg text-white/70">
          Scaling from discovery to production and operation.
        </p>

        {/* .tab-flex. Below lg it collapses to a single column and the illustration is
            dropped rather than stacked: on a phone every row is already open, so one
            picture beside three descriptions would belong to none of them -- and it
            saves a ~100KB fetch on the connection least able to afford it. */}
        <div className="mt-10 flex gap-0 sm:mt-14 lg:min-h-[580px]">
          <div className="hidden items-center justify-center lg:flex lg:w-[35%]">
            {/* A plain <img> like the Brand lockup: vendored, already sized for its box,
                and next/image has nothing left to optimise here. Keyed on the source so
                React remounts it and the fade replays on swap. */}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              key={shown.image.src}
              src={shown.image.src}
              alt=""
              width={shown.image.width}
              height={shown.image.height}
              loading="lazy"
              className="h-auto w-full max-w-[300px] animate-[tb-fade_.4s_ease-out] object-contain"
            />
          </div>

          <div className="flex w-full flex-col lg:w-[65%] lg:pl-10">
            {OFFERINGS.map((offering, index) => {
              const isActive = index === active;
              return (
                <div key={offering.name}>
                  <a
                    href={offering.href}
                    // New tab: a visitor part-way through checking in should not be
                    // navigated off the portal by pointing at the wrong thing.
                    target="_blank"
                    rel="noreferrer"
                    // Pointing opens it, as on the site. Focus does too, so the panel is
                    // reachable without a pointer; Enter then follows the link.
                    onMouseEnter={() => setActive(index)}
                    onFocus={() => setActive(index)}
                    className="group block"
                  >
                    <div
                      className={`flex items-center justify-between gap-4 py-5 text-2xl leading-tight transition-[transform,color] duration-200 ease-[cubic-bezier(.19,1,.22,1)] group-hover:translate-x-2 group-hover:text-white sm:py-6 sm:text-4xl lg:text-5xl ${
                        // Closed rows sit back so the open one reads as chosen.
                        isActive ? "text-white" : "text-white/55"
                      }`}
                    >
                      <h3>
                        <span className="font-bold">{offering.prefix}</span>
                        <span className="font-light">{offering.name}</span>
                      </h3>
                      {/* The site's link affordance is an orange up-right arrow, not a
                          disclosure marker -- following the row leaves for
                          thinkbridge.com, it does not expand something in place. */}
                      <ArrowUpRight
                        aria-hidden
                        className="h-6 w-6 shrink-0 text-accent transition-transform duration-200 ease-[cubic-bezier(.19,1,.22,1)] group-hover:-translate-y-1 group-hover:translate-x-1"
                      />
                    </div>

                    <div className={`pb-8 ${isActive ? "block" : `hidden ${NO_HOVER}`}`}>
                      <p className={`text-lg font-semibold sm:text-xl ${RISE}`}>
                        {offering.headline}
                      </p>
                      <p className={`mt-3 text-white/70 ${RISE_60}`}>{offering.body}</p>

                      <p className="mt-7 text-xs font-bold uppercase tracking-wider text-accent">
                        Capabilities
                      </p>
                      {/* ._1-to-1-grid, at its 20px gutter. */}
                      <ul
                        className={`mt-3 grid list-disc gap-5 pl-5 text-white/80 marker:text-accent sm:grid-cols-2 ${RISE_120}`}
                      >
                        {offering.capabilities.map((capability) => (
                          <li key={capability}>{capability}</li>
                        ))}
                      </ul>
                    </div>
                  </a>

                  <div aria-hidden className={HAIRLINE} />
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </section>
  );
}
