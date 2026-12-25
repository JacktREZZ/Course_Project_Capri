export type Role = "user" | "assistant";
export type Priority = "low" | "medium" | "high";
export type TaskStatus = "todo" | "done";

export interface Reminder {
  id: number;
  remind_at: string;
  kind: "day_before" | "day_of";
  sent: boolean;
}

export interface Task {
  id: number;
  title: string;
  description: string | null;
  due_at: string | null;
  priority: Priority;
  status: TaskStatus;
  created_at: string;
  reminders: Reminder[];
}

export interface Conversation {
  id: number;
  title: string;
  created_at: string;
}

export interface Message {
  id: number;
  role: Role;
  content: string;
  created_at: string;
}

export interface ChatResponse {
  conversation_id: number;
  reply: string;
}

export interface ReportResponse {
  result: string;
}

export type ReportTool = "outline" | "proofread" | "summarize";

export interface InternshipSearch {
  id: number;
  field: string;
  keywords: string[];
  location: string | null;
  active: boolean;
  created_at: string;
  last_checked_at: string | null;
  next_check_at: string | null;
  last_error: string | null;
  found_count: number;
}

export interface InternshipPosting {
  id: number;
  source: string;
  title: string;
  company: string;
  location: string;
  url: string;
  posted_at: string | null;
  first_seen_at: string;
  announced: boolean;
}
