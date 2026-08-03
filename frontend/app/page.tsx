"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

import { useSession } from "@/lib/use-session";
import { Spinner } from "@/components/ui";

export default function Home() {
  const { user, isLoading, isAdmin } = useSession();
  const router = useRouter();

  useEffect(() => {
    if (isLoading) return;
    router.replace(!user ? "/login" : isAdmin ? "/submissions" : "/forms");
  }, [isLoading, user, isAdmin, router]);

  return (
    <div className="flex min-h-screen items-center justify-center">
      <Spinner />
    </div>
  );
}
