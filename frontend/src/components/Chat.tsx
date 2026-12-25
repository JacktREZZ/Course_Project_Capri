import { useCallback, useEffect, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import { api, errorMessage } from "../api/client";
import logo from "../assets/logo.png";
import type { Conversation, Role } from "../types";
import { Markdown } from "./Markdown";

interface UiMessage {
  key: number;
  role: Role | "error";
  content: string;
  pending?: boolean;
  failed?: boolean; // a user message the server did not process (nothing was saved)
  errorFor?: number; // on an error: the key of the user message that failed
}

interface Editing {
  message: UiMessage;
  draft: string; // what was in the input box before, put back afterwards
}

export default function Chat() {
  const [convos, setConvos] = useState<Conversation[]>([]);
  const [activeId, setActiveId] = useState<number | null>(null);
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [editing, setEditing] = useState<Editing | null>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const nextKey = useRef(0);
  const newKey = () => nextKey.current++;

  const refreshConvos = useCallback(async () => {
    try {
      setConvos(await api.chat.list());
    } catch {
      /* the error is shown when the user actually sends something */
    }
  }, []);

  useEffect(() => {
    void refreshConvos();
  }, [refreshConvos]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  function startEdit(message: UiMessage) {
    setEditing({ message, draft: editing ? editing.draft : input });
    setInput(message.content);
    inputRef.current?.focus();
  }

  function stopEdit() {
    if (!editing) return;
    setInput(editing.draft);
    setEditing(null);
  }

  async function openConvo(id: number) {
    stopEdit();
    setActiveId(id);
    try {
      const rows = await api.chat.messages(id);
      setMessages(rows.map((m) => ({ key: newKey(), role: m.role, content: m.content })));
    } catch (e) {
      setMessages([{ key: newKey(), role: "error", content: errorMessage(e) }]);
    }
  }

  function newChat() {
    stopEdit();
    setActiveId(null);
    setMessages([]);
  }

  async function removeConvo(id: number) {
    await api.chat.remove(id);
    if (id === activeId) newChat();
    void refreshConvos();
  }

  function submit() {
    const text = input.trim();
    if (!text || sending) return;
    setInput(editing?.draft ?? "");
    setEditing(null);
    void send(text, editing?.message);
  }

  /** `original` is the message being edited or resent. If it failed, the new one takes its place;
   *  if Capri already answered it, it stays, because she may have acted on it (saved a task...). */
  async function send(text: string, original?: UiMessage) {
    if (sending) return;
    const replaced = original?.failed ? original.key : null;
    const userKey = newKey();
    const pendingKey = newKey();
    setSending(true);
    setMessages((prev) => [
      ...prev.filter((m) => replaced === null || (m.key !== replaced && m.errorFor !== replaced)),
      { key: userKey, role: "user", content: text },
      { key: pendingKey, role: "assistant", content: "…", pending: true },
    ]);
    try {
      const res = await api.chat.send(text, activeId);
      setActiveId(res.conversation_id);
      setMessages((prev) =>
        prev.map((m) => (m.key === pendingKey ? { ...m, content: res.reply, pending: false } : m)),
      );
      void refreshConvos();
    } catch (e) {
      setMessages((prev) => [
        ...prev
          .filter((m) => m.key !== pendingKey)
          .map((m) => (m.key === userKey ? { ...m, failed: true } : m)),
        { key: newKey(), role: "error", content: errorMessage(e), errorFor: userKey },
      ]);
    } finally {
      setSending(false);
    }
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submit();
    } else if (e.key === "Escape") {
      stopEdit();
    }
  }

  return (
    <>
      <aside className="hidden w-72 shrink-0 flex-col gap-2 overflow-y-auto border-r border-cp-blood/50 bg-black/30 p-4 md:flex">
        <div className="mb-1 flex items-baseline justify-between">
          <span className="hud-label">Messages</span>
          <span className="font-hud text-[10px] tracking-[0.2em] text-cp-mint">{convos.length}</span>
        </div>
        <button className="btn-primary mb-2" onClick={newChat}>
          + New chat
        </button>
        {convos.map((c) => (
          <div
            key={c.id}
            onClick={() => void openConvo(c.id)}
            className={`convo-row ${c.id === activeId ? "convo-row-active" : ""}`}
          >
            <span className="truncate">{c.title}</span>
            <button
              title="Delete"
              className="cursor-pointer px-1 text-cp-cyan-soft/50 hover:text-cp-yellow"
              onClick={(e) => {
                e.stopPropagation();
                void removeConvo(c.id);
              }}
            >
              ×
            </button>
          </div>
        ))}
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <div className="flex flex-1 flex-col gap-4 overflow-y-auto p-6">
          {messages.length === 0 && (
            <div className="m-auto max-w-sm text-center">
              <h2 className="mb-1 font-hud text-2xl font-bold uppercase tracking-[0.18em] text-cp-yellow">
                How can I help?
              </h2>
            </div>
          )}
          {messages.map((m) => {
            if (m.role === "user")
              return (
                <div key={m.key} className="flex max-w-[78%] flex-col items-end gap-1 self-end">
                  <div className={`bubble-out ${editing?.message.key === m.key ? "border-dashed" : ""}`}>{m.content}</div>
                  <div className="flex gap-3">
                    <button className="btn-link" onClick={() => startEdit(m)} disabled={sending}>
                      Edit
                    </button>
                    <button
                      className="btn-link"
                      onClick={() => {
                        stopEdit();
                        void send(m.content, m);
                      }}
                      disabled={sending}
                    >
                      Resend
                    </button>
                  </div>
                </div>
              );
            if (m.role === "error")
              return (
                <div key={m.key} className="self-center border border-cp-pink px-3 py-2 text-sm text-cp-pink">
                  {m.content}
                </div>
              );
            return (
              <div key={m.key} className="flex max-w-[86%] items-end gap-2 self-start">
                <img src={logo} alt="Capri" className="h-9 w-9 shrink-0 object-contain" />
                <div className={`bubble-in ${m.pending ? "animate-pulse" : ""}`}>
                  <Markdown>{m.content}</Markdown>
                </div>
              </div>
            );
          })}
          <div ref={bottomRef} />
        </div>

        <div className="border-t border-cp-blood/50 bg-black/40 px-6 py-3">
          <div className="mb-2 flex items-baseline gap-3">
            <span className="hud-label">{editing ? "Edit message" : "Send reply"}</span>
            {editing && (
              <button className="btn-link" onClick={stopEdit}>
                Cancel
              </button>
            )}
          </div>
          <div className="flex gap-2">
            <textarea
              ref={inputRef}
              className="field h-11 max-h-40 flex-1 resize-none border-cp-cyan-dim/60 text-cp-cyan"
              placeholder="Ask anything… (Enter to send, Shift+Enter for a new line)"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={onKeyDown}
            />
            <button className="btn-primary" onClick={submit} disabled={sending || !input.trim()}>
              Send
            </button>
          </div>
        </div>
      </div>
    </>
  );
}
