import { useState, type CSSProperties } from "react";
import { Eye, EyeOff, Pencil, RefreshCw } from "lucide-react";
import InfoTip from "../components/InfoTip";
import { useStore } from "../state/store";
import { listingOf, useTools } from "../state/tools";
import type { ToolOut } from "../backend";
import type { McpEntry } from "../types/family";

const ALIAS = /^[A-Za-z0-9_-]{1,64}$/;

/** What a tool takes, shown when its name is hovered. It is fixed to the window, not placed in the list,
 * which scrolls and would cut it off. A required parameter is starred, or with `optional` the others are
 * said to be optional. */
export function Hint({ tool, at, optional = false }: { tool: ToolOut; at: DOMRect; optional?: boolean }) {
  const width = 300;
  const left = Math.max(8, Math.min(at.left, window.innerWidth - width - 8));
  const below = at.bottom + 4;
  const place: CSSProperties = window.innerHeight - below < 220 && at.top > 220
    ? { left, bottom: window.innerHeight - at.top + 4, width }
    : { left, top: below, width };
  return (
    <div className="tool-tip" style={place}>
      {tool.description && <p>{tool.description}</p>}
      {tool.params.length === 0
        ? <p className="none">Takes no parameters.</p>
        : tool.params.map((p) => (
          <div className="param" key={p.name}>
            <code>{p.name}</code>{!optional && p.required && <b title="required"> *</b>}{p.type && <span className="ty"> {p.type}</span>}
            {optional && !p.required && <span className="ty"> optional</span>}
            {p.description && <div className="pd">{p.description}</div>}
          </div>
        ))}
    </div>
  );
}

/** The tools of one MCP server: Reveal connects to it and lists them. Each can be disabled (the agent
 * may not use it) or renamed (the agent sees another name). Both are kept in the server's entry
 * (`disabledTools`, `toolAliases`); the list itself is not. */
export default function ToolList({ draft, agentId, mcp, onChange }: {
  draft: string; agentId: string; mcp: McpEntry; onChange: (m: McpEntry) => void;
}) {
  const lists = useTools((s) => s.lists);
  const reveal = useTools((s) => s.reveal);
  const listing = listingOf(lists, draft, agentId, mcp.id);
  const [editing, setEditing] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [waiting, setWaiting] = useState(false);
  const [hover, setHover] = useState<{ tool: ToolOut; at: DOMRect } | null>(null);

  const disabled = mcp.disabledTools ?? [];
  const aliases = mcp.toolAliases ?? {};
  const known = listing?.state === "ready" ? listing.tools : [];
  const byName = new Map(known.map((t) => [t.name, t]));
  const names = known.map((t) => t.name);
  const shownAs = (n: string) => aliases[n] ?? n;

  const toggle = (n: string) => {
    const next = disabled.includes(n) ? disabled.filter((d) => d !== n) : [...disabled, n];
    onChange({ ...mcp, disabledTools: next.length ? next : undefined });
  };
  const open = (n: string) => { setEditing(n); setText(aliases[n] ?? ""); setProblem(null); };
  const save = (n: string) => {
    const alias = text.trim();
    if (alias && alias !== n) {
      const taken = names.some((o) => o !== n && !disabled.includes(o) && shownAs(o) === alias);
      if (!ALIAS.test(alias)) return setProblem("Letters, digits, _ and - only, up to 64.");
      if (taken) return setProblem(`Another tool is already called “${alias}”.`);
    }
    const next = { ...aliases };
    if (alias && alias !== n) next[n] = alias; else delete next[n];
    onChange({ ...mcp, toolAliases: Object.keys(next).length ? next : undefined });
    setEditing(null);
  };

  async function connect() {
    setWaiting(true);
    const s = useStore.getState();
    // The server is asked about the draft as it is on disk: the edits go first.
    if (s.materialized && !(await s.flush())) { setWaiting(false); return; }
    await reveal(draft, agentId, mcp.id);
    setWaiting(false);
  }
  const loading = waiting || listing?.state === "loading";

  return (
    <>
      <div className="field" style={{ marginBottom: 0 }}>
        <label>Tools
          <InfoTip text="Reveal connects to the server (and starts it, if Protean runs it) and lists its tools. Hover a name to see what it takes. Disable a tool so the agent may not use it, or rename it to give the agent another name. The list is not saved; the disabled tools and the new names are, in the two fields below." />
        </label>
        <div className="tools-bar">
          <button className="btn" disabled={loading} onClick={() => void connect()}>
            {listing?.state === "ready" ? <RefreshCw size={13} /> : <Eye size={13} />} {loading ? "Connecting…" : listing?.state === "ready" ? "Refresh" : "Reveal tools"}
          </button>
          {listing?.state === "ready" && <span className="hint">{known.length} tool{known.length === 1 ? "" : "s"}{listing.server ? ` · ${listing.server}` : ""}</span>}
        </div>
        {listing?.state === "error" && <div className="mp-error">{listing.message}</div>}
        {names.length === 0 && listing?.state === "ready" && <p className="hint">The server lists no tools.</p>}
        {names.length > 0 && (
          <div className="tools">
            {names.map((n) => {
              const tool = byName.get(n);
              const off = disabled.includes(n);
              return (
                <div className={`tool ${off ? "off" : ""}`} key={n}>
                  <div className="tool-row">
                    {editing === n ? (
                      <input className="input mono" autoFocus placeholder={n} value={text} onChange={(e) => { setText(e.target.value); setProblem(null); }}
                        onBlur={() => save(n)} onKeyDown={(e) => { if (e.key === "Enter") save(n); if (e.key === "Escape") setEditing(null); }} />
                    ) : (
                      <span className="tool-name" onMouseEnter={(e) => tool && setHover({ tool, at: e.currentTarget.getBoundingClientRect() })} onMouseLeave={() => setHover(null)}>
                        <code>{shownAs(n)}</code>
                        {aliases[n] && <span className="was"> ← {n}</span>}
                      </span>
                    )}
                    <button className="btn ghost icon" title={off ? "Enable: the agent may use it" : "Disable: the agent may not use it"} onMouseDown={(e) => e.preventDefault()} onClick={() => toggle(n)}>
                      {off ? <EyeOff size={13} /> : <Eye size={13} />}
                    </button>
                    <button className="btn ghost icon" title="Rename for the agent" onMouseDown={(e) => e.preventDefault()} onClick={() => (editing === n ? save(n) : open(n))}><Pencil size={13} /></button>
                  </div>
                  {editing === n && problem && <div className="mp-error">{problem}</div>}
                </div>
              );
            })}
          </div>
        )}
        {hover && <Hint tool={hover.tool} at={hover.at} />}
      </div>
    </>
  );
}
