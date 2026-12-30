/** Every tool an agent gets, opened from its panel: Protean's own, from the family as it is now, and
 * those of each of its MCP servers, asked of the server (which is started when Protean runs it). */
import { useEffect, useState } from "react";
import { X } from "lucide-react";
import { listAgentTools, type BuiltIns, type ToolOut } from "../backend";
import { useStore } from "../state/store";
import { listingOf, useTools } from "../state/tools";
import { useEscape } from "../state/useEscape";
import { Hint } from "./ToolList";
import type { Agent } from "../types/family";

type Hover = { tool: ToolOut; at: DOMRect; optional?: boolean };

/** The note's `code` words are written as such. */
const marked = (text: string) => text.split("`").map((part, i) => (i % 2 ? <code key={i}>{part}</code> : part));

export default function ToolsDialog({ draft, agent, onClose }: { draft: string; agent: Agent; onClose: () => void }) {
  useEscape(onClose);
  const [own, setOwn] = useState<BuiltIns | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [hover, setHover] = useState<Hover | null>(null);
  const lists = useTools((s) => s.lists);

  useEffect(() => {
    let closed = false;
    void (async () => {
      const s = useStore.getState();
      // The backend answers for the draft as it is on disk: the edits go first.
      if (s.materialized && !(await s.flush())) return setProblem("Your last changes could not be saved, so the tools are not listed.");
      for (const m of agent.mcps) {
        if (listingOf(useTools.getState().lists, draft, agent.id, m.id)?.state !== "ready") void useTools.getState().reveal(draft, agent.id, m.id);
      }
      try {
        const found = await listAgentTools(draft, agent.id);
        if (!closed) setOwn(found);
      } catch (e) {
        if (!closed) setProblem((e as Error).message);
      }
    })();
    return () => { closed = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draft, agent.id]);

  const over = (tool: ToolOut, optional?: boolean) => ({
    onMouseEnter: (e: React.MouseEvent) => setHover({ tool, at: e.currentTarget.getBoundingClientRect(), optional }),
    onMouseLeave: () => setHover(null),
  });

  return (
    <div className="overlay" onClick={onClose}>
      <div className="dialog tools-dialog" role="dialog" aria-label="Tools" onClick={(e) => e.stopPropagation()}>
        <div className="tools-head">
          <h3>Tools of {agent.name || agent.id}</h3>
          <button className="btn ghost icon" title="Close" aria-label="Close" autoFocus onClick={onClose}><X size={16} /></button>
        </div>
        <div className="tools-body" onScroll={() => setHover(null)}>
          <div className="sect">Built in</div>
          {problem && <div className="mp-error">{problem}</div>}
          {!own && !problem && <p className="hint">Loading…</p>}
          {own?.tools.length === 0 && <p className="hint">None: it has no sub-agents, and Bash is off.</p>}
          {own && own.tools.length > 0 && (
            <div className="tools">
              {own.tools.map((t) => (
                <div className="tool" key={t.name}>
                  <div className="tool-row">
                    <span className="tool-name" {...over(t, true)}>
                      <code>{t.name}{t.conditional && "*"}</code>
                      <span className="params">{t.params.map((p) => (p.conditional ? `${p.name}*` : p.name)).join(", ")}</span>
                    </span>
                  </div>
                </div>
              ))}
            </div>
          )}
          {own?.note && <p className="hint">* {marked(own.note)}</p>}

          {agent.mcps.map((m) => {
            const listing = listingOf(lists, draft, agent.id, m.id);
            return (
              <div key={m.id}>
                <div className="sect">MCP · {m.id}</div>
                {listing?.state === "error" && <div className="mp-error">{listing.message}</div>}
                {(!listing || listing.state === "loading") && <p className="hint">Connecting…</p>}
                {listing?.state === "ready" && listing.tools.length === 0 && <p className="hint">The server lists no tools.</p>}
                {listing?.state === "ready" && listing.tools.length > 0 && (
                  <div className="tools">
                    {listing.tools.map((t) => {
                      const off = m.disabledTools?.includes(t.name);
                      const alias = m.toolAliases?.[t.name];
                      return (
                        <div className={`tool ${off ? "off" : ""}`} key={t.name}>
                          <div className="tool-row">
                            <span className="tool-name" {...over(t)}>
                              <code>{alias ?? t.name}</code>
                              {alias && <span className="was"> ← {t.name}</span>}
                              {off && <span className="was"> disabled</span>}
                            </span>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            );
          })}
        </div>
        {hover && <Hint tool={hover.tool} at={hover.at} optional={hover.optional} />}
      </div>
    </div>
  );
}
