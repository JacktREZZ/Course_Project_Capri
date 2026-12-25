import { useState } from "react";
import logo from "./assets/logo.png";
import Chat from "./components/Chat";
import Internships from "./components/Internships";
import Reports from "./components/Reports";
import Tasks from "./components/Tasks";

type Tab = "chat" | "tasks" | "internships" | "reports";
const TABS: { id: Tab; label: string }[] = [
  { id: "chat", label: "Chat" },
  { id: "tasks", label: "Tasks" },
  { id: "internships", label: "Internship & Job" },
  { id: "reports", label: "Reports" },
];

export default function App() {
  const [tab, setTab] = useState<Tab>("chat");

  return (
    <div className="flex h-full flex-col">
      <header className="flex items-center gap-8 border-b border-cp-blood/60 bg-black/50 px-5 py-2.5">
        <div className="flex items-center gap-2.5">
          <img src={logo} alt="" className="h-10 w-10 object-contain" />
          <h1 className="font-hud text-xl font-bold uppercase tracking-[0.22em] text-cp-yellow">
            Capri
          </h1>
        </div>
        <nav className="flex items-end gap-5">
          {TABS.map((t) => (
            <button
              key={t.id}
              onClick={() => setTab(t.id)}
              className={`cursor-pointer border-b-2 pb-1 font-hud text-sm font-semibold uppercase tracking-[0.22em] ${
                tab === t.id
                  ? "border-cp-cyan text-cp-cyan"
                  : "border-transparent text-cp-pink/80 hover:text-cp-pink"
              }`}
            >
              {t.label}
            </button>
          ))}
        </nav>
        <span className="ml-auto font-hud text-xs font-semibold uppercase tracking-[0.28em] text-cp-mint">
          Online
        </span>
      </header>
      <main className="flex min-h-0 flex-1">
        {tab === "chat" && <Chat />}
        {tab === "tasks" && <Tasks />}
        {tab === "internships" && <Internships />}
        {tab === "reports" && <Reports />}
      </main>
    </div>
  );
}
