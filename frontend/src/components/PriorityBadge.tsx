import type { Priority } from "../types";

export const PRIORITY_COLOUR: Record<Priority, string> = {
  high: "border-cp-pink text-cp-pink",
  medium: "border-cp-cyan-soft text-cp-cyan-soft",
  low: "border-cp-cyan-soft text-cp-cyan-soft",
};

/** Only tasks the user called urgent or important get a label. */
export function PriorityBadge({ priority }: { priority: Priority }) {
  if (priority !== "high") return null;
  return (
    <span className={`border px-2 text-xs uppercase tracking-wider ${PRIORITY_COLOUR[priority]}`}>
      {priority}
    </span>
  );
}
