"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { useForm } from "react-hook-form";

import { api, ApiError } from "@/lib/api";
import { Alert, Button, Card, FieldError, Input, Label } from "@/components/ui";

type Form = { email: string; password: string };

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
      router.replace(user.role === "admin" ? "/submissions" : "/forms");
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
        <div className="mb-8 text-center">
          <h1 className="text-2xl font-bold text-brand-700">Visitor Desk</h1>
          <p className="mt-2 text-sm text-ink-soft">Sign in to register and review visits.</p>
        </div>

        <Card className="space-y-5">
          {failure && <Alert>{failure}</Alert>}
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
      </div>
    </main>
  );
}
