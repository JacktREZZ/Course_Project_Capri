import { useRef, useState } from "react";
import { api, errorMessage } from "../api/client";
import { downloadPdf } from "../pdf";
import type { ReportTool } from "../types";
import { Markdown } from "./Markdown";

interface ToolConfig {
  label: string;
  placeholder: string;
  options: { value: string; label: string }[];
  buildBody: (text: string, option: string) => Record<string, string>;
}

const TOOLS: Record<ReportTool, ToolConfig> = {
  outline: {
    label: "Outline a report",
    placeholder: 'Report topic, e.g. "Impact of microservices on small teams"',
    options: [
      { value: "academic", label: "Academic" },
      { value: "technical", label: "Technical" },
      { value: "professional", label: "Professional" },
    ],
    buildBody: (text, option) => ({ topic: text, report_type: option }),
  },
  proofread: {
    label: "Proofread & improve tone",
    placeholder: "Paste the text you want fixed…",
    options: [
      { value: "professional", label: "Professional tone" },
      { value: "formal", label: "Formal tone" },
      { value: "friendly", label: "Friendly tone" },
    ],
    buildBody: (text, option) => ({ text, tone: option }),
  },
  summarize: {
    label: "Summarize / extract action items",
    placeholder: "Paste meeting notes or a long text…",
    options: [],
    buildBody: (text) => ({ text }),
  },
};

export default function Reports() {
  const [tool, setTool] = useState<ReportTool>("outline");
  const [option, setOption] = useState(TOOLS.outline.options[0].value);
  const [text, setText] = useState("");
  const [result, setResult] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);
  const [savingPdf, setSavingPdf] = useState(false);
  const reportRef = useRef<HTMLDivElement>(null);

  const config = TOOLS[tool];

  function changeTool(next: ReportTool) {
    setTool(next);
    setOption(TOOLS[next].options[0]?.value ?? "");
  }

  async function run() {
    if (!text.trim()) return;
    setBusy(true);
    setError("");
    try {
      const res = await api.reports.run(tool, config.buildBody(text.trim(), option));
      setResult(res.result);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  async function copy() {
    await navigator.clipboard.writeText(result);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  }

  async function savePdf() {
    if (!reportRef.current) return;
    setSavingPdf(true);
    setError("");
    try {
      await downloadPdf(reportRef.current);
    } catch (e) {
      setError(`Could not create the PDF: ${errorMessage(e)}`);
    } finally {
      setSavingPdf(false);
    }
  }

  return (
    <div className="mx-auto w-full max-w-3xl scroll-hidden space-y-4 overflow-y-auto p-6">
      <div className="card space-y-3">
        <div className="flex flex-wrap gap-2">
          <select className="field" value={tool} onChange={(e) => changeTool(e.target.value as ReportTool)}>
            {(Object.keys(TOOLS) as ReportTool[]).map((k) => (
              <option key={k} value={k}>
                {TOOLS[k].label}
              </option>
            ))}
          </select>
          {config.options.length > 0 && (
            <select className="field" value={option} onChange={(e) => setOption(e.target.value)}>
              {config.options.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          )}
        </div>
        <textarea className="field w-full" rows={8} placeholder={config.placeholder} value={text} onChange={(e) => setText(e.target.value)} />
        <div className="flex gap-2">
          <button className="btn-primary" onClick={() => void run()} disabled={busy || !text.trim()}>
            {busy ? "Working…" : "Run"}
          </button>
          <button className="btn-ghost" onClick={() => void copy()} disabled={!result}>
            {copied ? "Copied!" : "Copy result"}
          </button>
          <button className="btn-ghost" onClick={() => void savePdf()} disabled={!result || savingPdf}>
            {savingPdf ? "Creating…" : "Download PDF"}
          </button>
        </div>
        {error && <p className="text-sm text-cp-pink">{error}</p>}
      </div>

      <div ref={reportRef} className="card min-h-20">
        {result ? <Markdown>{result}</Markdown> : <p className="text-sm text-cp-cyan-soft/50">Result will appear here.</p>}
      </div>
    </div>
  );
}
