import { useState } from "react";
import type { Task } from "../types";
import { PRIORITY_COLOUR, PriorityBadge } from "./PriorityBadge";

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const MAX_PER_DAY = 2; // events spelled out in one cell; the rest become "+N more"

/** "2026-12-24" in local time: the same form as the date part of Task.due_at. */
function dayKey(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** The whole weeks (Monday first) that cover the month of `first`. */
function monthDays(first: Date): Date[] {
  const [year, month] = [first.getFullYear(), first.getMonth()];
  const lead = (first.getDay() + 6) % 7;
  const length = new Date(year, month + 1, 0).getDate();
  const cells = Math.ceil((lead + length) / 7) * 7;
  return Array.from({ length: cells }, (_, i) => new Date(year, month, 1 - lead + i));
}

/** Tasks with a date, grouped by day and in time order. */
function groupByDay(tasks: Task[]): Map<string, Task[]> {
  const days = new Map<string, Task[]>();
  const dated = tasks.flatMap((t) => (t.due_at ? [{ task: t, due: t.due_at }] : []));
  dated.sort((a, b) => a.due.localeCompare(b.due));
  for (const { task, due } of dated) {
    const key = due.slice(0, 10);
    days.set(key, [...(days.get(key) ?? []), task]);
  }
  return days;
}

const clock = (iso: string | null) => iso?.slice(11, 16) ?? "";

function reminderText(iso: string): string {
  return new Date(iso).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

export default function Calendar({ tasks }: { tasks: Task[] }) {
  const today = new Date();
  const [month, setMonth] = useState(() => new Date(today.getFullYear(), today.getMonth(), 1));
  const [selected, setSelected] = useState(() => today);
  const byDay = groupByDay(tasks);
  const events = byDay.get(dayKey(selected)) ?? [];

  const moveMonth = (by: number) => setMonth(new Date(month.getFullYear(), month.getMonth() + by, 1));

  function select(day: Date) {
    setSelected(day);
    setMonth(new Date(day.getFullYear(), day.getMonth(), 1));
  }

  return (
    <div className="card">
      <div className="mb-3 flex items-center gap-2">
        <h2 className="mr-auto font-hud text-lg font-semibold uppercase tracking-wider text-cp-yellow">
          {month.toLocaleDateString("en-GB", { month: "long", year: "numeric" })}
        </h2>
        <button className="btn-ghost" aria-label="Previous month" onClick={() => moveMonth(-1)}>
          &lt;
        </button>
        <button className="btn-ghost" onClick={() => select(new Date())}>
          Today
        </button>
        <button className="btn-ghost" aria-label="Next month" onClick={() => moveMonth(1)}>
          &gt;
        </button>
      </div>

      <div className="grid grid-cols-7 gap-1">
        {WEEKDAYS.map((d) => (
          <div key={d} className="text-center font-hud text-xs font-semibold uppercase tracking-wider text-cp-pink">
            {d}
          </div>
        ))}
        {monthDays(month).map((day) => {
          const key = dayKey(day);
          const items = byDay.get(key) ?? [];
          const isToday = key === dayKey(today);
          const isSelected = key === dayKey(selected);
          return (
            <button
              key={key}
              onClick={() => select(day)}
              aria-pressed={isSelected}
              aria-label={`${day.toLocaleDateString("en-GB", { day: "numeric", month: "long" })}, ${items.length} event(s)`}
              className={`flex h-20 min-w-0 cursor-pointer flex-col gap-0.5 border p-1 text-left hover:bg-cp-cyan/10 ${
                isSelected ? "border-cp-cyan bg-cp-cyan/10" : "border-cp-blood/40"
              } ${day.getMonth() === month.getMonth() ? "" : "opacity-40"}`}
            >
              <span
                className={`self-start px-1 text-xs ${isToday ? "bg-cp-yellow font-bold text-black" : "text-cp-cyan-soft/70"}`}
              >
                {day.getDate()}
              </span>
              {items.slice(0, MAX_PER_DAY).map((t) => (
                <span
                  key={t.id}
                  title={`${clock(t.due_at)} ${t.title}`}
                  className={`w-full truncate border-l-2 pl-1 text-[11px] leading-tight ${PRIORITY_COLOUR[t.priority]} ${
                    t.status === "done" ? "line-through opacity-50" : ""
                  }`}
                >
                  {clock(t.due_at)} {t.title}
                </span>
              ))}
              {items.length > MAX_PER_DAY && (
                <span className="text-[11px] leading-tight text-cp-cyan">+{items.length - MAX_PER_DAY} more</span>
              )}
            </button>
          );
        })}
      </div>

      <div className="mt-4">
        <h3 className="hud-label">
          {selected.toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long" })}
        </h3>
        {events.length === 0 && <p className="mt-2 text-sm text-cp-cyan-soft/50">Nothing planned.</p>}
        {events.map((t) => {
          const done = t.status === "done";
          const reminders = t.reminders.filter((r) => !r.sent);
          return (
            <div key={t.id} className="flex items-start gap-3 border-b border-cp-blood/40 py-2 last:border-0">
              <span className="text-cp-cyan">{clock(t.due_at)}</span>
              <div className="min-w-0 flex-1 break-words">
                <div className={done ? "text-cp-cyan-soft/40 line-through" : "text-cp-yellow"}>{t.title}</div>
                {t.description && <div className="text-xs text-cp-cyan-soft/60">{t.description}</div>}
                {reminders.length > 0 && (
                  <div className="text-xs text-cp-cyan-soft/45">
                    Reminders: {reminders.map((r) => reminderText(r.remind_at)).join(" · ")}
                  </div>
                )}
              </div>
              <PriorityBadge priority={t.priority} />
            </div>
          );
        })}
      </div>
    </div>
  );
}
