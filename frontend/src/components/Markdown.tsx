import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

// react-markdown renders to React elements (no raw HTML), so model output can't inject scripts.
export function Markdown({ children }: { children: string }) {
  return (
    <div className="md">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{children}</ReactMarkdown>
    </div>
  );
}
