import { CalendarCheck, IdCard, ScanLine, Send } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";

import { StaffShortcut } from "./staff-shortcut";
import { TodayPanel } from "./today-panel";

export const metadata: Metadata = {
  title: "Visit thinkbridge",
  description: "Request a visit to thinkbridge and collect your visitor badge at reception.",
};

/** The visitor's home. A server component -- there is nothing here that needs a
 * session, and someone standing in the lobby on hotel wifi should get HTML on the
 * first paint. The client islands are today's board and the signed-in staff hint. */
const STEPS = [
  {
    icon: Send,
    title: "Send your request",
    body: "Tell us who you are and when you are coming. Pick your host from the list — the request goes to their department.",
  },
  {
    icon: CalendarCheck,
    title: "Your host's department approves it",
    body: "It goes straight to that department's approvers — not to a shared inbox. Anyone there can approve it if your host is away.",
  },
  {
    icon: IdCard,
    title: "Your badge arrives by email",
    body: "An approved visit sends you a badge with a QR code, a short reference code, and how long you may stay on site.",
  },
  {
    icon: ScanLine,
    title: "Check in when you arrive",
    body: "Enter your code under Check your status to see where your visit stands and check yourself in, or show the badge QR at the desk. Check out the same way when you leave.",
  },
];

export default function VisitorHome() {
  return (
    <>
      {/* Deliberately a gradient and not a photograph. It began as a legibility scrim
          over an office picture, the picture was dropped, and these four stops are that
          scrim already composited against the company purple -- so what renders is
          unchanged, from one paint instead of an image request.
          #1c1834 is within a hair of --color-ink, so the hero and the dark services
          band below it read as one surface. */}
      <section className="bg-[linear-gradient(100deg,#1c1834_0%,#201835_40%,#2e173d_72%,#3a1643_100%)] text-white">
        <div className="mx-auto max-w-5xl px-5 py-16 sm:px-8 sm:py-24">
          {/* Same orange eyebrow as "What we do" in the services band below, so the two
              dark sections read as one voice. It was accent-soft back when this band was
              the solid company purple, where the orange fell to 4.0:1; against this
              gradient it clears 4.5:1 at the container's left edge, where it sits. */}
          <p className="text-sm font-bold uppercase tracking-[0.18em] text-accent">
            Visitor desk
          </p>
          <h1 className="mt-5 max-w-2xl text-3xl font-bold leading-tight sm:text-5xl">
            Coming to see us? Request your visit before you arrive.
          </h1>
          <p className="mt-5 max-w-xl text-lg text-white/70">
            One form, approved by the department you are visiting, and your badge is waiting in
            your inbox before you reach the door.
          </p>
          {/* items-start, matching the closing CTA at the foot of this page. Without
              it the column stretches its children, so this button went edge-to-edge on
              a phone while the identical one below stayed content-width. */}
          <div className="mt-9 flex flex-col items-start gap-3 sm:flex-row sm:items-center">
            <Link
              href="/request"
              className="inline-flex h-12 items-center justify-center rounded-lg bg-accent px-7 text-base font-bold text-white transition-colors hover:bg-[#c25603]"
            >
              Request a visit
            </Link>
            <p className="text-sm text-white/60 sm:ml-2">Takes about two minutes.</p>
          </div>
        </div>
      </section>

      <TodayPanel />

      <section className="mx-auto max-w-5xl px-5 py-14 sm:px-8 sm:py-20">
        <h2 className="text-xl font-bold text-accent sm:text-2xl">How it works</h2>
        <ol className="mt-8 grid gap-6 sm:grid-cols-2">
          {STEPS.map((step, index) => {
            const Icon = step.icon;
            return (
              <li key={step.title} className="flex gap-4">
                <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-lg bg-accent-soft text-accent">
                  <Icon className="h-5 w-5" />
                </span>
                <div>
                  <p className="text-xs font-bold uppercase tracking-wider text-ink-soft">
                    Step {index + 1}
                  </p>
                  <h3 className="mt-1 font-bold text-ink">{step.title}</h3>
                  <p className="mt-1.5 text-ink-soft">{step.body}</p>
                </div>
              </li>
            );
          })}
        </ol>
      </section>

      <section className="border-y border-line bg-lavender">
        <div className="mx-auto grid max-w-5xl gap-10 px-5 py-14 sm:grid-cols-2 sm:px-8 sm:py-16">
          <div>
            <h2 className="text-xl font-bold text-accent">On the day</h2>
            <ul className="mt-4 space-y-2.5 text-ink-soft">
              <li>Bring photo ID that matches the name on your request.</li>
              <li>Have your badge email open, or printed — you need the code either way.</li>
              <li>
                Declare each laptop, tablet, USB drive or camera on the form — reception checks
                these in and out.
              </li>
              <li>
                Check out when you leave, and collect anything you handed in at the desk on your
                way past.
              </li>
            </ul>
          </div>
          <div>
            <h2 className="text-xl font-bold text-accent">Running late or plans changed?</h2>
            <p className="mt-4 text-ink-soft">
              Your badge is valid for a set number of minutes from the moment you check in, not
              from your booked time. If you need longer once you are on site, ask your host or
              reception to extend it.
            </p>
            <p className="mt-4 text-ink-soft">
              If your visit is cancelled, tell the person you were meeting — the request expires on
              its own.
            </p>
          </div>
        </div>
      </section>

      {/* Just the staff hint now -- the hero already has the one "Request a visit"
          button this page needs, and repeating it here was the same action twice. */}
      <section className="mx-auto max-w-5xl px-5 py-12 sm:px-8">
        <StaffShortcut />
      </section>
    </>
  );
}
