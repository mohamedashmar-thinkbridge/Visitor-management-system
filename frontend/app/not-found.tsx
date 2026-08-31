import type { Metadata } from "next";

import { ErrorShell, HomeLink, StaffLink } from "@/components/error-shell";

export const metadata: Metadata = {
  title: "Page not found",
};

/** Every URL this app does not serve.
 *
 * The root `not-found` catches unmatched URLs for the whole application, not just
 * `notFound()` calls -- so this is what answers `/.git`, `/wp-admin`, `/.env` and every
 * other line of whatever wordlist is being pointed at the front door, as well as a member
 * of staff who mistyped something. Before it existed all of those got Next's stock
 * black-on-white "This page could not be found", on the public portal.
 *
 * Says nothing about what does exist. There is no "did you mean", no route list, and no
 * distinction between "never existed" and "you may not see it" -- the first two hand a
 * scanner a map, and the third is an oracle for which URLs are real.
 *
 * It renders inside the root layout only: route-group layouts do not apply here, so
 * neither the app's sidebar nor the portal's header is available and the shell supplies
 * its own framing.
 */
export default function NotFound() {
  return (
    <ErrorShell
      code="404"
      title="We could not find that page"
      actions={
        <>
          <HomeLink />
          <StaffLink />
        </>
      }
    >
      <p>
        The link may be out of date, or the address may have been mistyped. Nothing has gone
        wrong with your visit request — it is still on file.
      </p>
    </ErrorShell>
  );
}
