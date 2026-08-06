"use client";

import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { useForm } from "react-hook-form";

import { API_BASE, api, ApiError } from "@/lib/api";
import { Brand } from "@/components/brand";
import { Alert, Button, Card, FieldError, Input, Label } from "@/components/ui";

type Form = { email: string; password: string };

/** What the API's ?sso_error= codes mean to the person reading them. A handful named,
 * not the dozen the backend distinguishes internally -- everything else is "try
 * again", and the detail belongs in the audit log rather than on a public page. */
const SSO_ERRORS: Record<string, { tone: "info" | "error"; text: string }> = {
  // Not a failure, and it must not read as one: they did everything right and are now
  // waiting on a person. Hence the info tone rather than the red one.
  pending: {
    tone: "info",
    text: "Your request has been sent to the administrator for approval. You will be able to sign in once it is approved.",
  },
  no_access: {
    tone: "error",
    text: "That account does not have access to the visitor desk. Contact a platform admin if you think that is wrong.",
  },
  not_configured: {
    tone: "error",
    text: "Microsoft sign-in is not set up on this deployment. Use your email and password.",
  },
};
const SSO_FALLBACK = {
  tone: "error" as const,
  text: "Microsoft sign-in did not finish. Try again, or use your email and password.",
};

export default function LoginPage() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [failure, setFailure] = useState<string | null>(null);
  const {
    register,
    handleSubmit,
    formState: { errors, isSubmitting },
  } = useForm<Form>({ defaultValues: { email: "", password: "" } });

  async function onSubmit(values: Form) {
    setFailure(null);
    try {
      const user = await api.login(values.email, values.password);
      queryClient.setQueryData(["session"], user);
      // Land where the role's work is: approvers on the queue, the desk on the door.
      // The Microsoft route applies the same rule server side, in routers/auth.py --
      // it redirects rather than returning to this component.
      router.replace(user.role === "receptionist" ? "/checkin" : "/submissions");
    } catch (error) {
      setFailure(
        error instanceof ApiError && error.status === 429
          ? "Too many attempts. Wait a minute and try again."
          : error instanceof ApiError
            ? error.message
            : "Could not reach the server.",
      );
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-lavender px-4 py-12">
      <div className="w-full max-w-sm">
        <div className="mb-8 flex flex-col items-center text-center">
          <Brand subtitle={null} />
          <h1 className="mt-4 text-2xl font-bold text-brand-700">Visitor Desk</h1>
          <p className="mt-2 text-sm text-ink-soft">Sign in to register and review visits.</p>
        </div>

        <Card className="space-y-5">
          <Suspense fallback={null}>
            <SsoNotice />
          </Suspense>
          {failure && <Alert>{failure}</Alert>}

          {/* Always rendered, with no build-time flag deciding it.
              NEXT_PUBLIC_* is inlined by `next build` (see frontend/Dockerfile), so a
              flag here is settable only at image-build time and silently does nothing
              as an app setting on a running container -- the failure being an invisible
              button and no clue why. The backend already knows whether it has an app
              registration: with MS_* unset, /auth/microsoft/start bounces straight back
              to ?sso_error=not_configured and the notice above says so in words. One
              source of truth, and it is the one holding the credentials. */}
          <div className="space-y-5">
            {/* A plain anchor, not next/link and not a fetch: this leaves the app
                entirely, and an OAuth redirect only works as a top-level navigation.
                h-11 to match the Button primitive it sits above. */}
            <a
              href={`${API_BASE}/auth/microsoft/start`}
              className="flex h-11 w-full items-center justify-center gap-2.5 rounded-lg border border-line bg-white font-semibold text-ink transition-colors hover:bg-lavender"
            >
              <MicrosoftMark />
              Sign in with Microsoft
            </a>

            <div className="flex items-center gap-3" aria-hidden>
              <span className="h-px flex-1 bg-line" />
              <span className="text-xs font-semibold uppercase tracking-wider text-ink-soft">
                or
              </span>
              <span className="h-px flex-1 bg-line" />
            </div>
          </div>

          <form onSubmit={handleSubmit(onSubmit)} className="space-y-5" noValidate>
            <div>
              <Label htmlFor="email">Email</Label>
              <Input
                id="email"
                type="email"
                autoComplete="username"
                autoFocus
                className="mt-1.5"
                invalid={!!errors.email}
                {...register("email", { required: "Email is required" })}
              />
              <FieldError>{errors.email?.message}</FieldError>
            </div>

            <div>
              <Label htmlFor="password">Password</Label>
              <Input
                id="password"
                type="password"
                autoComplete="current-password"
                className="mt-1.5"
                invalid={!!errors.password}
                {...register("password", { required: "Password is required" })}
              />
              <FieldError>{errors.password?.message}</FieldError>
            </div>

            <Button type="submit" className="w-full" disabled={isSubmitting}>
              {isSubmitting ? "Signing in..." : "Sign in"}
            </Button>
          </form>
        </Card>

        <p className="mt-6 text-center text-sm text-ink-soft">
          Visiting us?{" "}
          <Link href="/" className="font-semibold text-brand-600 hover:underline">
            Request a visit instead
          </Link>
        </p>
      </div>
    </main>
  );
}

/** Why a Microsoft round trip came back empty-handed.
 *
 * Its own component under a Suspense boundary because useSearchParams forces the
 * client tree above it to be client-rendered on a prerendered route. Isolating it
 * keeps that cost to one line of text instead of the whole sign-in form. */
function SsoNotice() {
  const reason = useSearchParams().get("sso_error");
  if (!reason) return null;
  const notice = SSO_ERRORS[reason] ?? SSO_FALLBACK;
  return <Alert tone={notice.tone}>{notice.text}</Alert>;
}

/** The four-square logo. Hardcoded hex rather than theme colours: Microsoft's brand
 * guidelines fix these exact values, and a button claiming to be Microsoft sign-in
 * has to look like one. Inline because lucide ships no brand marks. */
function MicrosoftMark() {
  return (
    <svg viewBox="0 0 16 16" className="h-4 w-4 shrink-0" aria-hidden focusable="false">
      <path fill="#f25022" d="M0 0h7.6v7.6H0z" />
      <path fill="#7fba00" d="M8.4 0H16v7.6H8.4z" />
      <path fill="#00a4ef" d="M0 8.4h7.6V16H0z" />
      <path fill="#ffb900" d="M8.4 8.4H16V16H8.4z" />
    </svg>
  );
}
