"use client";

import { useQuery } from "@tanstack/react-query";

import { api } from "./api";
import type { User } from "./types";

/** The session lives in an httpOnly cookie, so the only way to read it is to ask
 * the API. One query, cached, shared by every consumer. */
export function useSession() {
  const query = useQuery<User>({
    queryKey: ["session"],
    queryFn: api.me,
    retry: false,
    staleTime: 5 * 60_000,
  });
  return {
    user: query.data,
    isLoading: query.isLoading,
    isAuthenticated: !!query.data,
    isAdmin: query.data?.role === "admin",
    error: query.error,
  };
}
