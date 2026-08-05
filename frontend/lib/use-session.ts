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
  const role = query.data?.role;
  return {
    user: query.data,
    isLoading: query.isLoading,
    isAuthenticated: !!query.data,
    /** Owns departments, users and the form builder. */
    isSuperAdmin: role === "super_admin",
    /** May approve a visit request -- a department admin only for their own
     * departments, which the API enforces on every call. */
    canApprove: role === "admin" || role === "super_admin",
    error: query.error,
  };
}
