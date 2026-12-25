import { useCallback, useEffect, useState } from "react";
import { api, errorMessage } from "../api/client";
import type { InternshipPosting, InternshipSearch } from "../types";

const REFRESH_MS = 15_000; // pick up searches/findings made while the tab is open

interface Entry {
  search: InternshipSearch;
  postings: InternshipPosting[];
}

function when(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "-";
}

/** Links come from third-party job boards: only ever render real http(s) URLs. */
function safeUrl(url: string): string | null {
  return /^https?:\/\//i.test(url) ? url : null;
}

export default function Internships() {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);

  const load = useCallback(async () => {
    try {
      const searches = await api.internships.searches();
      const postings = await Promise.all(searches.map((s) => api.internships.postings(s.id)));
      setEntries(searches.map((search, i) => ({ search, postings: postings[i] })));
      setError("");
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setLoaded(true);
    }
  }, []);

  useEffect(() => {
    void load();
    const id = setInterval(() => void load(), REFRESH_MS);
    return () => clearInterval(id);
  }, [load]);

  return (
    <div className="mx-auto w-full max-w-3xl scroll-hidden space-y-4 overflow-y-auto p-6">
      <p className="text-sm text-cp-cyan-soft/70">
        Read-only view. Tell Capri which field you want an internship or job in and she starts watching
        for new openings and notifies you. Regular jobs come from Jooble.
      </p>
      {error && <p className="text-sm text-cp-pink">{error}</p>}
      {loaded && entries.length === 0 && !error && (
        <div className="card text-sm text-cp-cyan-soft/50">
          No internship searches yet. Try telling Capri: &ldquo;I&rsquo;m looking for an internship&rdquo;.
        </div>
      )}

      {entries.map(({ search, postings }) => (
        <div key={search.id} className="card">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="font-hud text-lg uppercase tracking-wider text-cp-yellow">{search.field}</h2>
            <span className="text-xs text-cp-cyan-soft/60">
              {search.found_count} found
              {search.location ? ` · ${search.location}` : " · anywhere"}
            </span>
          </div>
          <div className="mt-1 flex flex-wrap gap-1.5">
            {search.keywords.map((k) => (
              <span key={k} className="border border-cp-blood/60 px-1.5 text-xs text-cp-cyan-soft/70">
                {k}
              </span>
            ))}
          </div>
          <div className="mt-1 text-xs text-cp-cyan-soft/50">
            {search.last_checked_at
              ? `Last checked ${when(search.last_checked_at)} · next ${when(search.next_check_at)}`
              : "First check pending…"}
          </div>
          {search.last_error && (
            <div className="mt-1 text-xs text-cp-pink">Last problem: {search.last_error}</div>
          )}

          <div className="mt-3">
            {postings.length === 0 && (
              <p className="text-sm text-cp-cyan-soft/50">Nothing found yet. I&rsquo;ll notify you when something opens.</p>
            )}
            {postings.map((p) => {
              const href = safeUrl(p.url);
              return (
                <div key={p.id} className="border-b border-cp-blood/40 py-2 last:border-0">
                  <div className="flex items-start justify-between gap-3">
                    {href ? (
                      <a
                        href={href}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="text-cp-cyan underline-offset-2 hover:underline"
                      >
                        {p.title}
                      </a>
                    ) : (
                      <span className="text-cp-cyan">{p.title}</span>
                    )}
                    {p.announced && (
                      <span className="border border-cp-mint px-1.5 text-xs uppercase text-cp-mint">new</span>
                    )}
                  </div>
                  <div className="text-xs text-cp-cyan-soft/60">
                    {[p.company, p.location, p.source].filter(Boolean).join(" · ")} · found {when(p.first_seen_at)}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      ))}
    </div>
  );
}
