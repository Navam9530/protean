import { useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, Plug, Plus, Trash2, X } from "lucide-react";
import { askMcpValues, uploadItem } from "../backend";
import { skippedNote } from "../api";
import { useStore } from "../state/store";
import { findAgent } from "../state/tree";
import { slugify } from "../state/family";
import { unseenMcp, withMcpValues } from "../state/values";
import { mark, ofField, ofItem, worst } from "../state/issues";
import { RUNTIME_INFO } from "../backend";
import { useAgentConfig } from "../state/configuration";
import { useDraft } from "../state/useDraft";
import type { McpEntry } from "../types/family";
import type { Issue } from "../types/issue";
import FolderButton from "../components/FolderButton";
import InfoTip from "../components/InfoTip";
import Issues from "../components/Issues";
import Req from "../components/Req";
import RevealButton from "../components/RevealButton";
import KeyValueEditor from "./KeyValueEditor";
import SignIn, { SignInSettings } from "./SignIn";
import TagInput from "./TagInput";
import ToolList from "./ToolList";

/** The fields the form shows one by one; an issue about anything else is about the server as a whole. */
const FIELDS = ["id", "transport", "command", "args", "url", "clientHeaders", "serverEnv", "disabledTools", "toolAliases", "cwd", "oauth", "headersHelper"];

/** One MCP server. Its form is in three parts: how Protean runs the server (harness-managed only),
 * how a client connects to it, and which of its tools the agent may use. `issues` are the backend's
 * complaints about this server: it opens (and turns red) when one stops a save, and each field they
 * name is marked. */
function McpCard({ draft, agentId, mcp, startOpen, issues, onChange, onRemove }: {
  draft: string; agentId: string; mcp: McpEntry; startOpen: boolean; issues: Issue[]; onChange: (m: McpEntry) => void; onRemove: () => void;
}) {
  const focus = useStore((s) => s.focus);
  const scope = useStore((s) => s.materialized) ? "draft" : "family"; // a saved family has no draft folder until it is edited
  const [open, setOpen] = useState(startOpen);
  const [uploaded, setUploaded] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const card = useRef<HTMLDivElement>(null);
  useEffect(() => { // a click on an issue in the save dialog
    if (focus?.kind === "mcp" && focus.agentId === agentId && focus.itemId === mcp.id) { setOpen(true); card.current?.scrollIntoView({ block: "nearest" }); }
  }, [focus?.n]); // eslint-disable-line react-hooks/exhaustive-deps
  const at = (field: string, name?: string) => ofField(issues, field, name);
  const latest = useRef({ mcp, onChange });
  latest.current = { mcp, onChange };
  /** The values are kept under the server's id: fetch the ones not seen yet, so that they follow a new id. */
  function adopt() {
    if (!unseenMcp(mcp)) return;
    askMcpValues(scope, draft, agentId, mcp.id).then((got) => latest.current.onChange(withMcpValues(latest.current.mcp, got)), () => undefined);
  }
  /** What the editors of the two lists ask for: the stored values of this server. */
  const ask = () => askMcpValues(scope, draft, agentId, mcp.id);

  /** Upload the folder first, then name it in the server (autosave writes family.json). The folder's
   * name is the folder's name in the family: choosing the same name replaces it, and servers may share one. */
  async function pick(files: File[]) {
    if (!files.length) return;
    const cwd = slugify(files[0].webkitRelativePath.split("/")[0]);
    setProblem(null);
    if (!cwd) return setProblem("The folder name must contain letters or digits.");
    setBusy(true);
    try {
      await useStore.getState().ensureDraft(); // the folder goes into the draft, which is made on the first change
      const out = await uploadItem(draft, agentId, "mcps", cwd, files);
      setUploaded(`${out.files} files uploaded. ${skippedNote(out.skipped)}`.trim());
      const now = findAgent(useStore.getState().draft!.agents, agentId)?.mcps ?? [];
      useStore.getState().updateAgent(agentId, { mcps: now.map((m) => (m.id === mcp.id ? { ...m, cwd } : m)) });
      void useStore.getState().refreshIssues(); // the folder is there now
    } catch (e) { setProblem((e as Error).message); }
    setBusy(false);
  }
  const external = mcp.managedBy === "external";
  const stdio = !external && mcp.transport === "stdio";

  const setManaged = (m: "harness" | "external") => {
    if (m === "external") {
      onChange({ id: mcp.id, managedBy: "external", url: mcp.url ?? "", clientHeaders: mcp.clientHeaders ?? [], clientHeaderValues: mcp.clientHeaderValues ?? {}, clientHeaderStored: mcp.clientHeaderStored, disabledTools: mcp.disabledTools, toolAliases: mcp.toolAliases });
    } else {
      onChange({ ...mcp, managedBy: "harness", transport: "http", command: mcp.command ?? "", url: mcp.url ?? "", clientHeaders: mcp.clientHeaders ?? [], clientHeaderValues: mcp.clientHeaderValues ?? {}, serverEnv: [], serverEnvValues: {}, serverEnvStored: [] });
    }
  };
  const setTransport = (t: "http" | "stdio") => {
    const next: McpEntry = { ...mcp, transport: t };
    if (t === "stdio") { delete next.url; delete next.clientHeaders; delete next.clientHeaderValues; delete next.clientHeaderStored; }
    else { next.url = next.url ?? ""; next.clientHeaders = next.clientHeaders ?? []; next.clientHeaderValues = next.clientHeaderValues ?? {}; }
    onChange(next);
  };
  const aliases = Object.entries(mcp.toolAliases ?? {});
  const setAliases = (rows: [string, string][]) => onChange({ ...mcp, toolAliases: rows.length ? Object.fromEntries(rows) : undefined });
  const args = mcp.args ?? [];
  const setArgs = (next: string[]) => onChange({ ...mcp, args: next });
  const { eff, update } = useAgentConfig(draft, agentId);
  const timeout = useDraft(eff?.mcpTimeouts[mcp.id], (text) => {
    const mcpTimeouts = { ...eff?.mcpTimeouts };
    if (text) mcpTimeouts[mcp.id] = Number(text);
    else delete mcpTimeouts[mcp.id];
    return update({ mcpTimeouts });
  });

  return (
    <div className={`mcp ${mark(issues)}`} ref={card}>
      <div className="mcp-head" onClick={() => setOpen(!open)}>
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        <Plug size={14} color="var(--accent)" />
        <span className="nm">{mcp.id || "untitled"}</span>
        <span className="tag">{external ? "external" : `harness · ${mcp.transport}`}</span>
        {!external && mcp.cwd && <RevealButton size={13} name={draft} kind="mcps" agentId={agentId} itemId={mcp.cwd} />}
        <button className="btn ghost icon" style={{ width: 24, height: 24 }} onClick={(e) => { e.stopPropagation(); onRemove(); }}><Trash2 size={13} /></button>
      </div>
      {open && (
        <div className="mcp-body">
          <Issues list={issues.filter((i) => !i.field || !FIELDS.includes(i.field))} />

          <div className="sect first">General</div>
          <div className={`field ${mark(at("id"))}`}>
            <label>ID <Req /></label>
            <input className={`input mono ${mark(at("id"))}`} value={mcp.id} onFocus={adopt} onChange={(e) => onChange({ ...mcp, id: e.target.value.toLowerCase().replace(/[^a-z0-9-]/g, "-") })} />
            <Issues list={at("id")} />
          </div>
          <div className="field">
            <label>Managed by <Req />
              <InfoTip text="Harness: Protean starts and stops this server with the command you give. External: you run the server yourself and Protean only connects to it." />
            </label>
            <div className="seg">
              <button className={external ? "" : "on"} onClick={() => setManaged("harness")}>Harness</button>
              <button className={external ? "on" : ""} onClick={() => setManaged("external")}>External</button>
            </div>
          </div>

          {!external && (
            <>
              <div className="sect">Server</div>
              <div className={`field ${mark(at("transport"))}`}>
                <label>Transport <Req />
                  <InfoTip text="How Protean talks to the server it starts. HTTP: the server listens on a URL. stdio: Protean talks to it through its standard input and output." />
                </label>
                <div className="seg">
                  <button className={stdio ? "" : "on"} onClick={() => setTransport("http")}>HTTP</button>
                  <button className={stdio ? "on" : ""} onClick={() => setTransport("stdio")}>stdio</button>
                </div>
                <Issues list={at("transport")} />
              </div>
              <div className={`field ${mark(at("command"))}`}>
                <label>Command <Req />
                  <InfoTip text="The program that starts the server, such as npx, uvx, node or python3. It runs in the folder below if you add one, otherwise in the family folder." />
                </label>
                <input className={`input mono ${mark(at("command")) || ((mcp.command ?? "").trim() ? "" : "todo")}`} placeholder="node" value={mcp.command ?? ""}
                  onChange={(e) => onChange({ ...mcp, command: e.target.value })} />
                <Issues list={at("command")} />
              </div>
              <div className={`field ${mark(at("args"))}`}>
                <label>Arguments
                  <InfoTip text="One per row. No shell is involved, so spaces and quotes are not special." />
                </label>
                {args.map((a, i) => (
                  <div className="alias-row" key={i}>
                    <input className="input mono" placeholder={i === 0 ? "server.js" : "--flag"} value={a} onChange={(e) => setArgs(args.map((x, j) => (j === i ? e.target.value : x)))} />
                    <button className="btn ghost icon" style={{ width: 24, height: 24, flex: "none" }} title="Remove" onClick={() => setArgs(args.filter((_, j) => j !== i))}><X size={13} /></button>
                  </div>
                ))}
                <div><button className="btn ghost" onClick={() => setArgs([...args, ""])}><Plus size={13} /> Add argument</button></div>
                <Issues list={at("args")} />
              </div>
              <div className={`field ${mark(at("serverEnv"))}`}>
                <label>Environment variables
                  <InfoTip text="Set in the server's environment. The names go into family.json. The values stay on this device, in your keys folder, and are never published." />
                </label>
                <KeyValueEditor names={mcp.serverEnv ?? []} values={mcp.serverEnvValues ?? {}} stored={mcp.serverEnvStored} ask={() => ask().then((v) => v.serverEnv)} namePlaceholder="JIRA_TOKEN" valuePlaceholder="value" issues={at("serverEnv")}
                  onChange={(serverEnv, serverEnvValues) => onChange({ ...mcp, serverEnv, serverEnvValues })} />
              </div>
              <div className={`field ${mark(at("cwd"))}`}>
                <label>Folder
                  <InfoTip text="Optional, for a server you wrote yourself: the command runs in this folder, and its files are published with the family. A published server needs only its command. Choosing a folder with the same name as an existing one replaces it." />
                </label>
                {mcp.cwd ? (
                  <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                    <code>mcps/{agentId}/{mcp.cwd}/</code>
                    <FolderButton label="Replace folder" busy={busy} onPick={(f) => void pick(f)} />
                    <button className="btn ghost" onClick={() => onChange({ ...mcp, cwd: undefined })}>Remove folder</button>
                  </div>
                ) : (
                  <div><FolderButton label="Add a folder" busy={busy} onPick={(f) => void pick(f)} /></div>
                )}
                {uploaded && <span className="hint">{uploaded}</span>}
                <Issues list={at("cwd")} />
                {problem && <div className="mp-error">{problem}</div>}
              </div>
            </>
          )}

          {!stdio && (
            <>
              <div className="sect">Connection</div>
              <div className={`field ${mark(at("url"))}`}>
                <label>URL <Req />
                  <InfoTip text="Where the server listens, for example https://example.com/mcp." />
                </label>
                <input className={`input mono ${mark(at("url"))}`} placeholder="https://example.com/mcp" value={mcp.url ?? ""} onChange={(e) => onChange({ ...mcp, url: e.target.value })} />
                <Issues list={at("url")} />
              </div>
              <div className={`field ${mark(at("clientHeaders"))}`}>
                <label>Client headers
                  <InfoTip text="Headers Protean sends with every request, such as an API key. The names go into family.json. The values stay on this device, in your keys folder, and are never published." />
                </label>
                <KeyValueEditor names={mcp.clientHeaders ?? []} values={mcp.clientHeaderValues ?? {}} stored={mcp.clientHeaderStored} ask={() => ask().then((v) => v.clientHeaders)} namePlaceholder="Authorization" valuePlaceholder="Bearer …" issues={at("clientHeaders")}
                  onChange={(clientHeaders, clientHeaderValues) => onChange({ ...mcp, clientHeaders, clientHeaderValues })} />
              </div>

              <div className="sect">Authentication</div>
              <SignIn draft={draft} agentId={agentId} mcp={mcp} issues={issues} />
              <div className={`field ${mark(at("headersHelper"))}`}>
                <label>Headers command
                  <InfoTip text={'Optional. A command that prints the headers to send as one JSON object, such as {"Authorization": "Bearer …"}. It runs each time Protean connects, in the family folder, and a header it prints replaces a client header of the same name. For short-lived tokens.'} />
                </label>
                <input className={`input mono ${mark(at("headersHelper"))}`} placeholder="get-token --as-header" value={mcp.headersHelper ?? ""}
                  onChange={(e) => onChange({ ...mcp, headersHelper: e.target.value || undefined })} />
                <Issues list={at("headersHelper")} />
              </div>
              <SignInSettings draft={draft} agentId={agentId} mcp={mcp} onChange={onChange} />
            </>
          )}

          <div className="sect">Tools</div>
          <ToolList draft={draft} agentId={agentId} mcp={mcp} onChange={onChange} />
          <div className={`field ${mark(at("disabledTools"))}`} style={{ marginTop: 14 }}>
            <label>Disabled tools
              <InfoTip text="Tools the agent may not use, even though the server lists them. Reveal tools above lists them with a button for each." />
            </label>
            <TagInput value={mcp.disabledTools ?? []} onChange={(v) => onChange({ ...mcp, disabledTools: v.length ? v : undefined })} placeholder="delete_file, ..." />
            <Issues list={at("disabledTools")} />
          </div>
          <div className={`field ${mark(at("toolAliases"))}`}>
            <label>Tool aliases
              <InfoTip text="Rename a tool for the agent: the tool's name on the server on the left, the name the agent sees on the right." />
            </label>
            {aliases.map(([k, v], i) => (
              <div className="alias-row" key={i}>
                <input className="input mono" placeholder="tool" value={k} onChange={(e) => setAliases(aliases.map((r, j) => (j === i ? [e.target.value, r[1]] : r)))} />
                <span style={{ color: "var(--faint)" }}>→</span>
                <input className="input mono" placeholder="alias" value={v} onChange={(e) => setAliases(aliases.map((r, j) => (j === i ? [r[0], e.target.value] : r)))} />
                <button className="btn ghost icon" style={{ width: 24, height: 24, flex: "none" }} onClick={() => setAliases(aliases.filter((_, j) => j !== i))}><X size={13} /></button>
              </div>
            ))}
            <div><button className="btn ghost" onClick={() => setAliases([...aliases, ["", ""]])}><Plus size={13} /> Add alias</button></div>
            <Issues list={at("toolAliases")} />
          </div>

          <div className="sect">Runtime <span>this device only</span></div>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>Tool call timeout (seconds)
              <InfoTip text={`How long this device waits for one of this server's tools to answer. ${RUNTIME_INFO}`} />
            </label>
            <input className={`input${timeout.value ? "" : " stored"}`} type="number" min={1} placeholder="120" {...timeout} />
          </div>
        </div>
      )}
    </div>
  );
}

export default function McpEditor({ draft, agentId, value, issues, onChange }: { draft: string; agentId: string; value: McpEntry[]; issues: Issue[]; onChange: (v: McpEntry[]) => void }) {
  const [added, setAdded] = useState<number | null>(null); // a server just added opens so it can be set up; the rest start collapsed, unless one has an error
  return (
    <>
      <div className="field" style={{ marginBottom: 8 }}>
        <label>MCP servers
          <InfoTip text="Tool servers this agent can use. Protean never stores a server's tool list; it asks the server each time." />
        </label>
      </div>
      {value.length === 0 && <p className="hint" style={{ marginTop: 0 }}>No MCP servers yet.</p>}
      {value.map((m, i) => {
        const mine = ofItem(issues, "mcp", m.id);
        return (
          <McpCard key={i} draft={draft} agentId={agentId} mcp={m} issues={mine} startOpen={i === added || worst(mine) === "error"}
            onChange={(n) => onChange(value.map((x, j) => (j === i ? n : x)))} onRemove={() => onChange(value.filter((_, j) => j !== i))} />
        );
      })}
      <button className="btn" onClick={() => { setAdded(value.length); onChange([...value, { id: `mcp-${value.length + 1}`, managedBy: "external", url: "", clientHeaders: [] }]); }}>
        <Plus size={14} /> Add MCP server
      </button>
    </>
  );
}
