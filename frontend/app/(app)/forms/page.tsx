"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowRight } from "lucide-react";
import Link from "next/link";

import { Alert, Card, EmptyState, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import type { FormTemplate } from "@/lib/types";

export default function FormsPage() {
  const { data, isLoading, error } = useQuery<FormTemplate[]>({
    queryKey: ["forms", "published"],
    queryFn: () => api.listForms("published"),
  });

  return (
    <div className="space-y-8">
      <header>
        <h1 className="text-2xl font-bold">Start a new visit</h1>
        <p className="mt-1 text-ink-soft">Choose the form that matches the request.</p>
      </header>

      {isLoading && <Spinner label="Loading forms" />}
      {error && <Alert>{(error as Error).message}</Alert>}

      {data && data.length === 0 && (
        <EmptyState
          title="No published forms yet"
          hint="An administrator needs to publish a form before visits can be registered."
        />
      )}

      <div className="grid gap-4 sm:grid-cols-2">
        {data?.map((form) => (
          <Link key={form.id} href={`/forms/${form.id}`} className="group">
            <Card className="h-full transition-colors group-hover:border-brand-200 group-hover:bg-brand-50/40">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <h2 className="font-semibold text-ink">{form.name}</h2>
                  {form.description && (
                    <p className="mt-1 text-sm text-ink-soft">{form.description}</p>
                  )}
                  <p className="mt-3 text-xs text-ink-soft">
                    {form.fields.length} field{form.fields.length === 1 ? "" : "s"}
                  </p>
                </div>
                <ArrowRight className="mt-1 h-5 w-5 shrink-0 text-brand-500" />
              </div>
            </Card>
          </Link>
        ))}
      </div>
    </div>
  );
}
