// Mirrors backend/app/models.py. Adding a field type means touching this list,
// field-registry.tsx, and the FieldType Literal in models.py -- nothing else.
export const FIELD_TYPES = [
  "text",
  "email",
  "phone",
  "number",
  "date",
  "time",
  "textarea",
  "dropdown",
  "boolean",
  "image",
  "group",
] as const;

/** What each type is called in the builder's type picker. */
export const FIELD_TYPE_LABELS: Record<FieldType, string> = {
  text: "Text",
  email: "Email",
  phone: "Phone",
  number: "Number",
  date: "Date",
  time: "Time",
  textarea: "Long text",
  dropdown: "Dropdown",
  boolean: "Yes / no",
  image: "Photo",
  group: "Repeating group",
};

export type FieldType = (typeof FIELD_TYPES)[number];
export type FormStatus = "draft" | "published" | "archived";
export type SubmissionStatus = "pending" | "approved" | "rejected";

/** "admin" is a *department* admin, scoped to `User.departments`. "super_admin" is
 * unscoped and owns departments, users and forms. Mirrors the Role literal in
 * backend/app/models.py. */
export type Role = "super_admin" | "admin" | "receptionist";

export const ROLE_LABELS: Record<Role, string> = {
  super_admin: "Super admin",
  admin: "Department admin",
  receptionist: "Receptionist",
};

export type Approver = {
  id: string;
  full_name: string;
};

export type Department = {
  id: string;
  name: string;
  slug: string;
  description: string | null;
  is_active: boolean;
  approvers: Approver[];
};

export type CalendarEntry = {
  id: string;
  visitor_name: string;
  department_name: string | null;
  requested_approver_name: string | null;
  host: string | null;
  scheduled_at: string;
  allowed_minutes: number | null;
  visit_state: VisitState;
};

/** Show a field only when a sibling field has a given value. One condition on one
 * field — see the ShowIf docstring in backend/app/models.py. */
export type ShowIf = {
  field: string;
  equals: unknown;
};

export type FieldDef = {
  key: string;
  type: FieldType;
  label: string;
  placeholder?: string | null;
  description?: string | null;
  tooltip?: string | null;
  required?: boolean;
  read_only?: boolean;
  default?: unknown;
  order?: number;
  show_if?: ShowIf | null;
  regex?: string | null;
  min_length?: number | null;
  max_length?: number | null;
  min_value?: number | null;
  max_value?: number | null;
  options?: string[];
  fields?: FieldDef[];
  max_items?: number | null;
};

export type FileRef = {
  field_key: string;
  blob_path: string;
  filename: string;
  size: number;
  content_type: string;
};

/** Whether a super admin has let this person in at all -- separate from what they may
 * do (Role) and from whether the account is suspended (is_active). Only a Microsoft
 * sign-in ever creates a "pending" one; accounts typed out on the Users screen are
 * approved by the act of creating them. Mirrors AccessStatus in backend/app/models.py. */
export type AccessStatus = "pending" | "approved" | "rejected";

export type User = {
  id: string;
  email: string;
  full_name: string;
  role: Role;
  /** Department ids. Meaningful on `admin` only. */
  departments: string[];
  is_active: boolean;
  access_status: AccessStatus;
  /** null = the default: admins are listed as hosts, super admins are not. */
  show_as_host: boolean | null;
};

/** When `field` (a dropdown) is answered `equals`, the Host picker offers only these
 * departments. Mirrors `HostRule` in backend/app/models.py. */
export type HostRule = { field: string; equals: string; department_ids: string[] };

export type FormTemplate = {
  id: string;
  name: string;
  slug: string;
  description: string | null;
  status: FormStatus;
  /** The one template the visitor portal renders. */
  is_public: boolean;
  fields: FieldDef[];
  host_rules: HostRule[];
  created_at: string;
  updated_at: string;
};

export type Submission = {
  id: string;
  template_id: string;
  template_name: string;
  template_snapshot: FieldDef[];
  data: Record<string, unknown>;
  files: FileRef[];
  status: SubmissionStatus;
  submitted_by_email: string | null;
  department_id: string | null;
  department_name: string | null;
  requested_approver_id: string | null;
  requested_approver_name: string | null;
  scheduled_at: string | null;
  source: "staff" | "public";
  reviewed_by_email: string | null;
  reviewed_at: string | null;
  review_note: string | null;
  badge_blob_path: string | null;
  created_at: string;

  allowed_minutes: number | null;
  checked_in_at: string | null;
  checked_in_by_email: string | null;
  checked_out_at: string | null;
  checked_out_by_email: string | null;
  due_at: string | null;
};

/** How the site runs: its name, its clock, and how long a visit or a session lasts.
 * Mirrors `SiteSettingsOut` in backend/app/schemas.py. These were environment
 * variables; a super admin owns them now. */
export type SiteSettings = {
  org_name: string;
  site_timezone: string;
  /** 24-hour "HH:MM", on the wall clock in `site_timezone`. */
  site_close_time: string;
  default_visit_minutes: number;
  max_visit_minutes: number;
  max_upload_mb: number;
  session_hours: number;
  updated_at: string;
  updated_by_email: string | null;
  /** Bounds the API enforces. Sent so the screen can state them rather than let someone
   * type a number the server will reject. */
  min_visit_minutes: number;
  max_visit_minutes_ceiling: number;
  min_upload_mb: number;
  max_upload_mb_ceiling: number;
  min_session_hours: number;
  max_session_hours: number;
};

/** Which of the six automated emails the platform sends. Mirrors
 * `NotificationSettingsOut` in backend/app/schemas.py. */
export type NotificationSettings = {
  notify_visitor_on_request: boolean;
  notify_visitor_on_decision: boolean;
  notify_department_admins: boolean;
  notify_super_admins: boolean;
  notify_host_on_checkin: boolean;
  notify_host_email_on_request: boolean;
  office_admin_user_id: string | null;
  /** A distribution list instead of one named person. Mutually exclusive with
   * `office_admin_user_id` — the API clears one when the other is set. */
  office_admin_email: string | null;
  allowed_host_email_domains: string[];
  teams_enabled: boolean;
  /** Whether a named host is messaged directly in Teams, with buttons that decide the
   * request. A separate feature from `teams_enabled`, which mirrors events into one
   * shared channel — different audience, different switch. */
  teams_host_chat_enabled: boolean;
  updated_at: string;
  updated_by_email: string | null;
  /** False when no mail provider key is set: the toggles are live, but nothing leaves
   * the server. The screen says so rather than letting someone flip five switches
   * and wonder why no mail arrived. */
  email_configured: boolean;
  /** False when no TEAMS_WEBHOOK_URL is set server-side. Never the URL itself --
   * that stays a deploy-time secret, same reasoning as email_configured above. */
  teams_configured: boolean;
  /** False until the Entra app registration and the Teams app id are both set
   * server-side. Never any of the values — same reasoning as the two above. */
  teams_bot_configured: boolean;
};

/** Mirrors `PortalOptionsOut` in backend/app/schemas.py. */
export type PortalOptions = {
  unlisted_host_enabled: boolean;
};

/** Whether this browser's address may open devtools. Mirrors `DevtoolsAccessOut` in
 * backend/app/schemas.py; see components/devtools-guard.tsx. */
export type DevtoolsAccess = {
  allowed: boolean;
};

/** How large a visitor photograph may be, and how long it is kept. Mirrors
 * `PhotoPolicyOut` in backend/app/schemas.py. */
export type PhotoPolicy = {
  retention_days: number;
  max_photo_kb: number;
  /** Refuse a photo with no recognisable face in it. See backend/app/services/faces.py. */
  require_face: boolean;
  purge_enabled: boolean;
  last_purge_at: string | null;
  last_purge_count: number;
  updated_at: string;
  updated_by_email: string | null;
  /** Bounds the API enforces. Sent so the screen can state them rather than let someone
   * type a number the server will reject. */
  max_photo_kb_ceiling: number;
  min_retention_days: number;
  max_retention_days: number;
};

/** What bounds abuse of the public portal. Mirrors `AbusePolicyOut` in
 * backend/app/schemas.py. Editable, unlike most controls of this kind -- every
 * change emails every other super admin, so the screen stays safe to have. */
export type AbusePolicy = {
  public_email_quota: number;
  public_email_quota_minutes: number;
  visitor_email_hourly_cap: number;
  public_hourly_ceiling: number;
  public_ceiling_quiet_fraction: number;
  block_disposable_email: boolean;
  blocked_email_domains_extra: string[];
  updated_at: string;
  updated_by_email: string | null;
  /** Bounds the API enforces. Sent so the screen can state them rather than let
   * someone type a number the server will reject. */
  max_email_quota_minutes: number;
  max_public_hourly_ceiling: number;
  max_visitor_email_hourly_cap: number;
};

export type VisitState =
  | "not_approved"
  | "not_checked_in"
  | "on_site"
  | "overdue"
  | "checked_out";

/** What a scanned badge buys you: identity and visit state, not form answers. */
export type Visit = {
  id: string;
  template_name: string;
  status: SubmissionStatus;
  visitor_name: string;
  contact: string | null;
  photo_path: string | null;
  host: string | null;
  department_name: string | null;
  /** When they said they were coming. The only meaningful time before they arrive. */
  scheduled_at: string | null;
  allowed_minutes: number | null;
  checked_in_at: string | null;
  checked_out_at: string | null;
  due_at: string | null;
  visit_state: VisitState;
  minutes_remaining: number | null;
};

/** One visit as the unauthenticated portal shows it. Narrower than `Visit`: no
 * contact details, no photo, no submission id. Mirrors `PublicVisitOut` in
 * backend/app/schemas.py. */
export type PublicVisit = {
  /** The short code from the badge email. What the visitor types to check in. */
  reference: string;
  visitor_name: string;
  company: string | null;
  department_name: string | null;
  host: string | null;
  scheduled_at: string | null;
  status: SubmissionStatus;
  visit_state: VisitState;
  /** A badge exists to download. Only true once an approver has issued one. */
  badge_ready: boolean;
  checked_in_at: string | null;
  checked_out_at: string | null;
  due_at: string | null;
  minutes_remaining: number | null;
};

export type SubmissionRow = {
  id: string;
  template_name: string;
  status: SubmissionStatus;
  submitted_by_email: string | null;
  department_name: string | null;
  requested_approver_name: string | null;
  scheduled_at: string | null;
  source: "staff" | "public";
  created_at: string;
  summary: { primary: string; secondary: string };
  /** Did they actually turn up. Derived server-side, so it never goes stale. */
  visit_state: VisitState;
  checked_in_at: string | null;
  checked_out_at: string | null;
};

export type Page<T> = {
  items: T[];
  total: number;
  page: number;
  page_size: number;
};

/** Which timestamp a date window is measured against: when the request was typed, or
 * when the visitor was actually due at the door. */
export type DateField = "created_at" | "scheduled_at";

/** "no_show" is not a `VisitState` — it is `not_checked_in` plus a slot that has
 * already passed. The audit filter accepts both. Mirrors `_state_conditions` in
 * backend/app/services/reporting.py. */
export type OutcomeFilter = VisitState | "no_show" | "";

/** Every filter the audit dashboard applies. Sent verbatim to the report endpoint and
 * to the paginated log, which is the only reason the tiles and the rows agree. */
export type AuditFilters = {
  date_from: string;
  date_to: string;
  date_field: DateField;
  status?: string;
  department_id?: string;
  source?: string;
  visit_state?: string;
  q?: string;
};

export type ReportBucket = {
  key: string;
  label: string;
  total: number;
  arrived: number;
};

/** Mirrors `VisitorReport` in backend/app/schemas.py. */
export type VisitorReport = {
  date_from: string;
  date_to: string;
  date_field: DateField;
  granularity: "day" | "month";
  total: number;
  by_status: Partial<Record<SubmissionStatus, number>>;
  by_state: Partial<Record<VisitState, number>>;
  by_source: Partial<Record<"staff" | "public", number>>;
  arrived: number;
  no_show: number;
  avg_minutes_on_site: number | null;
  buckets: ReportBucket[];
  departments: ReportBucket[];
  /** The window held more rows than the report will read. The numbers are a floor. */
  truncated: boolean;
};

/** One of the seven emails this platform sends, as `MailTemplateOut` in
 * backend/app/schemas.py returns it.
 *
 * `subject`/`heading`/`body` are what is live; the `default_*` triple is what the
 * release ships, and both come back on every read so Revert and "what did I change"
 * need no second request. */
export type MailTemplate = {
  key: string;
  label: string;
  audience: string;
  description: string;

  subject: string;
  heading: string;
  body: string;

  default_subject: string;
  default_heading: string;
  default_body: string;

  /** Every placeholder this email may use. A save naming anything else is refused. */
  placeholders: string[];
  /** Placeholders it may not drop, because losing one breaks the message. */
  required: string[];
  /** The subset whose value is HTML the platform composes -- a styled block, or nothing
   * at all when there is nothing to say. Labelled differently in the editor because
   * they are not words. */
  blocks: string[];

  is_customised: boolean;
  updated_at: string | null;
  updated_by_email: string | null;
};

export type MailStatus = "queued" | "sent" | "failed" | "skipped";

/** One delivery attempt. `error` is the provider's own words on a failure, or which
 * ceiling declined the send -- two different problems with two different fixes. */
export type MailLogRow = {
  id: string;
  to: string;
  cc: string[];
  subject: string;
  template_key: string | null;
  provider: string | null;
  status: MailStatus;
  error: string | null;
  attachments: number;
  at: string;
  settled_at: string | null;
};

export type MailLogPage = {
  items: MailLogRow[];
  total: number;
  page: number;
  page_size: number;
  /** Every status, whatever the filter -- so the failure tile is a number somebody can
   * watch rather than one that appears only once there is bad news. */
  counts: Record<MailStatus, number>;
};

/** One address and every upload it had turned away inside the window. Mirrors
 * `UploadRefusalOut` in backend/app/schemas.py.
 *
 * Only refusals that look like probing are counted -- a visitor who photographed a wall
 * is not on this list. See routers/files.py on the split, which is what keeps the screen
 * worth reading. */
export type UploadRefusal = {
  ip: string;
  attempts: number;
  first_at: string;
  last_at: string;
  /** Reason code -> how many times, e.g. `{"script_extension:php": 9}`. */
  reasons: Record<string, number>;
  /** A few of the names that were tried, newest first. Already sanitised server-side. */
  filenames: string[];
  blocked: boolean;
};

export type UploadRefusals = {
  items: UploadRefusal[];
  window_days: number;
  /** The scan hit its row ceiling, so this is a slice rather than the whole window. */
  truncated: boolean;
};

/** An address a super admin has shut out of the public portal. Signed-in staff are
 * unaffected -- see models.BlockedIP on the backend for why the scope is that narrow. */
export type BlockedIP = {
  id: string;
  ip: string;
  reason: string;
  blocked_by_email: string;
  at: string;
};
