import type {
  FieldDef,
  FormTemplate,
  Page,
  Submission,
  SubmissionRow,
  User,
} from "./types";

const BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

/** Per-field errors from the backend's dynamic validator. */
export class FieldErrors extends Error {
  constructor(public errors: Record<string, string>) {
    super("Validation failed");
  }
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`${BASE}${path}`, {
    ...init,
    // The session is an httpOnly cookie; it only travels if we ask for it.
    credentials: "include",
    headers:
      init.body instanceof FormData
        ? init.headers
        : { "Content-Type": "application/json", ...init.headers },
  });

  if (response.status === 204) return undefined as T;

  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 422 && body.errors) throw new FieldErrors(body.errors);
    throw new ApiError(response.status, detailOf(body) ?? response.statusText);
  }
  return body as T;
}

function detailOf(body: Record<string, unknown>): string | undefined {
  const { detail } = body;
  if (typeof detail === "string") return detail;
  // FastAPI's own 422 shape: [{loc, msg, type}, ...]
  if (Array.isArray(detail)) {
    return detail
      .map((d) => (typeof d === "object" && d && "msg" in d ? String(d.msg) : ""))
      .filter(Boolean)
      .join("; ");
  }
  return undefined;
}

export const api = {
  // auth
  login: (email: string, password: string) =>
    request<User>("/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
  logout: () => request<void>("/auth/logout", { method: "POST" }),
  me: () => request<User>("/auth/me"),

  // users
  listUsers: () => request<User[]>("/users"),
  createUser: (payload: {
    email: string;
    password: string;
    full_name: string;
    role: string;
  }) => request<User>("/users", { method: "POST", body: JSON.stringify(payload) }),
  updateUser: (id: string, payload: Record<string, unknown>) =>
    request<User>(`/users/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),

  // forms
  listForms: (status?: string) =>
    request<FormTemplate[]>(`/forms${status ? `?status=${status}` : ""}`),
  getForm: (id: string) => request<FormTemplate>(`/forms/${id}`),
  createForm: (payload: {
    name: string;
    slug: string;
    description?: string | null;
    fields: FieldDef[];
  }) => request<FormTemplate>("/forms", { method: "POST", body: JSON.stringify(payload) }),
  updateForm: (id: string, payload: Record<string, unknown>) =>
    request<FormTemplate>(`/forms/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  publishForm: (id: string) => request<FormTemplate>(`/forms/${id}/publish`, { method: "POST" }),
  archiveForm: (id: string) => request<FormTemplate>(`/forms/${id}/archive`, { method: "POST" }),

  // submissions
  listSubmissions: (params: Record<string, string | number | undefined>) => {
    const query = new URLSearchParams(
      Object.entries(params)
        .filter(([, v]) => v !== undefined && v !== "")
        .map(([k, v]) => [k, String(v)]),
    );
    return request<Page<SubmissionRow>>(`/submissions?${query}`);
  },
  getSubmission: (id: string) => request<Submission>(`/submissions/${id}`),
  createSubmission: (payload: {
    template_id: string;
    data: Record<string, unknown>;
    files: unknown[];
  }) => request<Submission>("/submissions", { method: "POST", body: JSON.stringify(payload) }),
  approve: (id: string, note?: string) =>
    request<Submission>(`/submissions/${id}/approve`, {
      method: "POST",
      body: JSON.stringify({ note: note || null }),
    }),
  reject: (id: string, note?: string) =>
    request<Submission>(`/submissions/${id}/reject`, {
      method: "POST",
      body: JSON.stringify({ note: note || null }),
    }),
  badgeUrl: (id: string) =>
    request<{ url: string; expires_minutes: number }>(`/submissions/${id}/badge`),

  // files
  upload: (file: File, kind: "photos" | "attachments") => {
    const form = new FormData();
    form.append("file", file);
    return request<{
      blob_path: string;
      filename: string;
      size: number;
      content_type: string;
    }>(`/files?kind=${kind}`, { method: "POST", body: form });
  },
  fileUrl: (path: string) =>
    request<{ url: string; expires_minutes: number }>(
      `/files/url?path=${encodeURIComponent(path)}`,
    ),
};

/** Absolute URL for an <img src>. Relative URLs come from the local-disk dev fallback. */
export function absoluteUrl(url: string): string {
  return url.startsWith("/") ? `${BASE}${url}` : url;
}
