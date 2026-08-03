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
  "image",
  "group",
] as const;

export type FieldType = (typeof FIELD_TYPES)[number];
export type FormStatus = "draft" | "published" | "archived";
export type SubmissionStatus = "pending" | "approved" | "rejected";
export type Role = "admin" | "receptionist";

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

export type User = {
  id: string;
  email: string;
  full_name: string;
  role: Role;
  is_active: boolean;
};

export type FormTemplate = {
  id: string;
  name: string;
  slug: string;
  description: string | null;
  status: FormStatus;
  fields: FieldDef[];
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
  reviewed_by_email: string | null;
  reviewed_at: string | null;
  review_note: string | null;
  badge_blob_path: string | null;
  created_at: string;
};

export type SubmissionRow = {
  id: string;
  template_name: string;
  status: SubmissionStatus;
  submitted_by_email: string | null;
  created_at: string;
  summary: { primary: string; secondary: string };
};

export type Page<T> = {
  items: T[];
  total: number;
  page: number;
  page_size: number;
};
