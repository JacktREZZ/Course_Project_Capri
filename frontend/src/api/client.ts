import type {
  ChatResponse,
  Conversation,
  InternshipPosting,
  InternshipSearch,
  Message,
  ReportResponse,
  ReportTool,
  Task,
} from "../types";

export class ApiError extends Error {}

interface RequestOptions {
  method?: "GET" | "POST" | "DELETE";
  body?: unknown;
}

async function request<T>(path: string, { method = "GET", body }: RequestOptions = {}): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, {
      method,
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError("Cannot reach the server. Is the backend running on port 8000?");
  }

  if (!res.ok) {
    let detail = res.statusText;
    try {
      const data: { detail?: unknown } = await res.json();
      if (typeof data.detail === "string") detail = data.detail;
      else if (data.detail !== undefined) detail = JSON.stringify(data.detail);
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(detail);
  }
  return (res.status === 204 ? undefined : await res.json()) as T;
}

export const api = {
  chat: {
    send: (message: string, conversationId: number | null) =>
      request<ChatResponse>("/api/chat", {
        method: "POST",
        body: { message, conversation_id: conversationId },
      }),
    list: () => request<Conversation[]>("/api/chat"),
    messages: (id: number) => request<Message[]>(`/api/chat/${id}/messages`),
    remove: (id: number) => request<void>(`/api/chat/${id}`, { method: "DELETE" }),
  },
  // Tasks are created/changed by chatting with Capri; the UI only reads them.
  tasks: {
    list: () => request<Task[]>("/api/tasks"),
  },
  // Internship searches are created by chatting with Capri; the UI only reads them.
  internships: {
    searches: () => request<InternshipSearch[]>("/api/internships/searches"),
    postings: (id: number, limit = 20) =>
      request<InternshipPosting[]>(`/api/internships/searches/${id}/postings?limit=${limit}`),
  },
  reports: {
    run: (tool: ReportTool, body: Record<string, string>) =>
      request<ReportResponse>(`/api/reports/${tool}`, { method: "POST", body }),
  },
};

export function errorMessage(e: unknown): string {
  return e instanceof Error ? e.message : "Something went wrong";
}
