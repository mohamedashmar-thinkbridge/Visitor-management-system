import type {
  AbusePolicy,
  BlockedIP,
  CalendarEntry,
  Department,
  DevtoolsAccess,
  FieldDef,
  FormTemplate,
  MailLogPage,
  MailTemplate,
  NotificationSettings,
  Page,
  PhotoPolicy,
  PortalOptions,
  PublicVisit,
  SiteSettings,
  Submission,
  SubmissionRow,
  UploadRefusals,
  User,
  Visit,
  VisitorReport,
} from "./types";

/** Exported because the Microsoft sign-in button is a plain link to the API rather
 * than a fetch -- an OAuth redirect has to be a top-level navigation -- and it must
 * resolve the API the same way every other call here does. */
export const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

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
  const response = await fetch(`${API_BASE}${path}`, {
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

type Params = Record<string, string | number | boolean | undefined>;

/** Query string from a filter object, dropping anything unset. Empty string counts as
 * unset: every filter control in the app uses "" for "no filter", and forwarding it
 * would make the API reject `status=` rather than ignore it. */
function query(params: Params): string {
  return String(
    new URLSearchParams(
      Object.entries(params)
        .filter(([, value]) => value !== undefined && value !== "" && value !== false)
        .map(([key, value]) => [key, String(value)]),
    ),
  );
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
    departments?: string[];
  }) => request<User>("/users", { method: "POST", body: JSON.stringify(payload) }),
  updateUser: (id: string, payload: Record<string, unknown>) =>
    request<User>(`/users/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteUser: (id: string) => request<void>(`/users/${id}`, { method: "DELETE" }),

  // departments (super admin)
  listDepartments: () => request<Department[]>("/departments"),
  createDepartment: (payload: { name: string; slug: string; description?: string | null }) =>
    request<Department>("/departments", { method: "POST", body: JSON.stringify(payload) }),
  updateDepartment: (id: string, payload: Record<string, unknown>) =>
    request<Department>(`/departments/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteDepartment: (id: string, reassignTo: string | null) =>
    request<void>(`/departments/${id}${reassignTo ? `?reassign_to=${reassignTo}` : ""}`, {
      method: "DELETE",
    }),

  // notifications. Readable by anyone signed in -- a department admin should be able
  // to see why they are not getting request alerts. Writable by a super admin only.
  notificationSettings: () => request<NotificationSettings>("/notifications/settings"),
  updateNotificationSettings: (changes: Partial<NotificationSettings>) =>
    request<NotificationSettings>("/notifications/settings", {
      method: "PATCH",
      body: JSON.stringify(changes),
    }),

  // how the site runs: name, timezone, closing time, visit and session lengths. Same
  // split again -- a receptionist can read when the site closes without asking anyone.
  siteSettings: () => request<SiteSettings>("/site-settings"),
  updateSiteSettings: (changes: Partial<SiteSettings>) =>
    request<SiteSettings>("/site-settings", { method: "PATCH", body: JSON.stringify(changes) }),

  // photo size and retention. Same split as notifications: readable by anyone signed
  // in, writable by a super admin -- a department admin whose visitor's photo has gone
  // should be able to see the window it went under.
  photoPolicy: () => request<PhotoPolicy>("/photo-policy"),
  updatePhotoPolicy: (changes: Partial<PhotoPolicy>) =>
    request<PhotoPolicy>("/photo-policy", { method: "PATCH", body: JSON.stringify(changes) }),
  /** Run the retention sweep now instead of waiting for the daily one. */
  purgePhotos: () => request<PhotoPolicy>("/photo-policy/purge", { method: "POST" }),

  // the words in every email, and what happened to each one sent. Super admin only,
  // both halves -- unlike the settings above, which any signed-in user may read. The
  // templates are what the organisation says under its own name, and the log is a list
  // of visitor addresses.
  mailTemplates: () => request<MailTemplate[]>("/mail/templates"),
  saveMailTemplate: (key: string, payload: { subject: string; heading: string; body: string }) =>
    request<MailTemplate>(`/mail/templates/${key}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  /** Back to the copy the release ships. A delete, not a restore -- see the route. */
  revertMailTemplate: (key: string) =>
    request<MailTemplate>(`/mail/templates/${key}`, { method: "DELETE" }),
  mailLog: (params: { status?: string; page?: number; page_size?: number }) =>
    request<MailLogPage>(`/mail/log?${query(params)}`),

  // spam & abuse protection. Same split as the others; a write also emails every
  // other super admin -- see models.AbusePolicy on the backend for why.
  abusePolicy: () => request<AbusePolicy>("/abuse-policy"),
  updateAbusePolicy: (changes: Partial<AbusePolicy>) =>
    request<AbusePolicy>("/abuse-policy", { method: "PATCH", body: JSON.stringify(changes) }),

  // refused uploads and the addresses shut out for them. Super admin on every call,
  // read included -- a list of network addresses attached to accusations is not
  // something a receptionist needs, and the point of the screen is the Block button.
  uploadRefusals: () => request<UploadRefusals>("/security/upload-refusals"),
  blockedIps: () => request<BlockedIP[]>("/security/blocked-ips"),
  blockIp: (ip: string, reason: string) =>
    request<BlockedIP>("/security/blocked-ips", {
      method: "POST",
      body: JSON.stringify({ ip, reason }),
    }),
  unblockIp: (id: string) =>
    request<void>(`/security/blocked-ips/${id}`, { method: "DELETE" }),

  // calendar
  /** `from`/`to` are ISO dates. The backend caps the span at 31 days. */
  calendar: (from: string, to: string) =>
    request<CalendarEntry[]>(`/calendar?from=${from}&to=${to}`),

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
  listSubmissions: (params: Params) => request<Page<SubmissionRow>>(`/submissions?${query(params)}`),
  /** Delete every visit record created in a date window. Super admin only, and
   * irreversible — see the route's docstring for why it exists. */
  purgeSubmissions: (date_from: string, date_to: string) =>
    request<{ deleted: number; blobs_deleted: number }>("/submissions/purge", {
      method: "POST",
      body: JSON.stringify({ date_from, date_to, confirm: true }),
    }),

  // audit
  /** Totals, trend and breakdowns for one date window. Takes the same filters as
   * `listSubmissions` on purpose -- a stat tile has to agree with the rows it sits
   * above. Approvers only; the API answers 403 to a receptionist. */
  visitorReport: (params: Params) => request<VisitorReport>(`/reports/visitors?${query(params)}`),
  /** The same window as an .xlsx. Bypasses `request` because the body is a workbook,
   * not JSON. */
  exportVisitors: async (params: Params): Promise<Blob> => {
    const response = await fetch(`${API_BASE}/reports/visitors.xlsx?${query(params)}`, {
      credentials: "include",
    });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new ApiError(response.status, detailOf(body) ?? "The export failed");
    }
    return response.blob();
  },
  getSubmission: (id: string) => request<Submission>(`/submissions/${id}`),
  createSubmission: (payload: {
    template_id: string;
    department_id?: string | null;
    requested_approver_id?: string | null;
    requested_host_email?: string | null;
    data: Record<string, unknown>;
    files: unknown[];
  }) => request<Submission>("/submissions", { method: "POST", body: JSON.stringify(payload) }),
  approve: (id: string, note?: string, allowedMinutes?: number) =>
    request<Submission>(`/submissions/${id}/approve`, {
      method: "POST",
      body: JSON.stringify({
        note: note || null,
        allowed_minutes: allowedMinutes ?? null,
      }),
    }),
  reject: (id: string, note?: string) =>
    request<Submission>(`/submissions/${id}/reject`, {
      method: "POST",
      body: JSON.stringify({ note: note || null }),
    }),
  badgeUrl: (id: string) =>
    request<{ url: string; expires_minutes: number }>(`/submissions/${id}/badge`),

  // reception desk
  /** `code` is whatever the scanner produced -- the signed code or the whole URL. */
  verifyBadge: (code: string) =>
    request<Visit>("/submissions/verify", { method: "POST", body: JSON.stringify({ code }) }),
  checkIn: (id: string) => request<Visit>(`/submissions/${id}/check-in`, { method: "POST" }),
  checkOut: (id: string) => request<Visit>(`/submissions/${id}/check-out`, { method: "POST" }),
  extendVisit: (id: string, minutes: number, note?: string) =>
    request<Visit>(`/submissions/${id}/extend`, {
      method: "POST",
      body: JSON.stringify({ minutes, note: note || null }),
    }),
  overdueVisits: () => request<Visit[]>("/submissions/overdue"),
  /** Everyone expected at the door today, whatever state they are in. */
  todayVisits: () => request<Visit[]>("/submissions/today"),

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

/** The visitor portal's calls. No session behind any of them -- that is the point,
 * and keeping them in their own object means an authenticated screen never reaches
 * for one by accident.
 *
 * `code` throughout is the short reference from the badge email, and it always
 * travels in a POST body: a code in a query string would end up in browser history
 * and every access log between here and the server. */
export const publicApi = {
  form: () => request<FormTemplate>("/public/form"),
  departments: () => request<Department[]>("/public/departments"),
  /** Whether the Host dropdown should offer "someone else" at all -- false until a
   * super admin has set an office admin in Settings. */
  portalOptions: () => request<PortalOptions>("/public/portal-options"),
  /** Just the size cap, so the browser knows what to compress to before uploading.
   * Deliberately not the whole policy -- the retention window is not the portal's
   * business. */
  photoLimit: () => request<{ max_photo_kb: number }>("/public/photo-limit"),
  /** Whether this browser's address is on DEVTOOLS_ALLOW_IPS. Public because the guard
   * that calls it runs before anyone has signed in. See components/devtools-guard.tsx. */
  devtoolsAccess: () => request<DevtoolsAccess>("/public/devtools"),
  submit: (payload: {
    template_id: string;
    department_id?: string | null;
    requested_approver_id?: string | null;
    requested_host_email?: string | null;
    data: Record<string, unknown>;
    files: unknown[];
  }) =>
    request<{ id: string; reference: string; message: string }>("/public/submissions", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  upload: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<{
      blob_path: string;
      filename: string;
      size: number;
      content_type: string;
    }>("/public/files", { method: "POST", body: form });
  },

  // Today at the door, and the visitor's own check-in.
  today: () => request<PublicVisit[]>("/public/today"),
  visit: (code: string) =>
    request<PublicVisit>("/public/visit", { method: "POST", body: JSON.stringify({ code }) }),
  selfCheckIn: (code: string) =>
    request<PublicVisit>("/public/visit/check-in", {
      method: "POST",
      body: JSON.stringify({ code }),
    }),
  selfCheckOut: (code: string) =>
    request<PublicVisit>("/public/visit/check-out", {
      method: "POST",
      body: JSON.stringify({ code }),
    }),

  /** The badge PNG itself, not a URL. Bypasses `request` because the body is image
   * bytes rather than JSON -- the backend streams them for the same reason. */
  badge: async (code: string): Promise<Blob> => {
    const response = await fetch(`${API_BASE}/public/visit/badge`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code }),
    });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new ApiError(response.status, detailOf(body) ?? "We could not fetch your badge");
    }
    return response.blob();
  },
};

/** Absolute URL for an <img src>. Relative URLs come from the local-disk dev fallback. */
export function absoluteUrl(url: string): string {
  return url.startsWith("/") ? `${API_BASE}${url}` : url;
}
