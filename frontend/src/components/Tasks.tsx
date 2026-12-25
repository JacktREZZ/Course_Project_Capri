import { useCallback, useEffect, useState } from "react";
import { api, errorMessage } from "../api/client";
import type { Reminder, Task, TaskStatus } from "../types";
import Calendar from "./Calendar";
import { PriorityBadge } from "./PriorityBadge";

const REFRESH_MS = 10_000; // pick up tasks Capri created in the chat tab

function formatWhen(iso: string | null): string {
  if (!iso) return "No due date";
  return new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

function upcoming(reminders: Reminder[]): Reminder[] {
  return reminders.filter((r) => !r.sent);
}

export default function Tasks() {
  const [tasks, setTasks] = useState<Task[]>([]);
  const [filter, setFilter] = useState<"" | TaskStatus>("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      setTasks(await api.tasks.list());
      setError("");
    } catch (e) {
      setError(errorMessage(e));
    }
  }, []);

  useEffect(() => {
    void load();
    const id = setInterval(() => void load(), REFRESH_MS);
    return () => clearInterval(id);
  }, [load]);

  // the calendar always shows every task; the filter is only for the list
  const listed = filter ? tasks.filter((t) => t.status === filter) : tasks;

  return (
    <div className="mx-auto w-full max-w-7xl scroll-hidden space-y-4 overflow-y-auto p-6">
      <p className="text-sm text-cp-cyan-soft/70">
        Read-only view. To add, change or finish a task, just tell Capri in the chat.
      </p>
      {error && <p className="text-sm text-cp-pink">{error}</p>}

      <div className="grid items-start gap-4 lg:grid-cols-[2fr_3fr]">
        <div className="card min-w-0">
          <div className="mb-2 flex items-center justify-between">
            <h2 className="hud-label">Your tasks</h2>
            <select
              className="field"
              value={filter}
              onChange={(e) => setFilter(e.target.value as "" | TaskStatus)}
            >
              <option value="">All</option>
              <option value="todo">To do</option>
              <option value="done">Done</option>
            </select>
          </div>
          {listed.length === 0 && (
            <p className="text-sm text-cp-cyan-soft/50">{filter ? "No tasks match this filter." : "No tasks yet. Tell Capri about one in the chat."}</p>
          )}
          {listed.map((t) => {
            const done = t.status === "done";
            const next = upcoming(t.reminders);
            return (
              <div key={t.id} className="flex items-start gap-3 border-b border-cp-blood/40 py-2.5 last:border-0">
                <span className={`mt-0.5 font-hud text-lg ${done ? "text-cp-mint" : "text-cp-cyan-soft/40"}`}>
                  {done ? "✓" : "○"}
                </span>
                <div className="min-w-0 flex-1">
                  <div className={done ? "text-cp-cyan-soft/40 line-through" : "text-cp-yellow"}>{t.title}</div>
                  <div className="text-xs text-cp-cyan-soft/60">{formatWhen(t.due_at)}</div>
                  {next.length > 0 && (
                    <div className="text-xs text-cp-cyan-soft/45">
                      Reminders: {next.map((r) => formatWhen(r.remind_at)).join(" · ")}
                    </div>
                  )}
                </div>
                <PriorityBadge priority={t.priority} />
              </div>
            );
          })}
        </div>
        <Calendar tasks={tasks} />
      </div>
    </div>
  );
}
