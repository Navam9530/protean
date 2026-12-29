import { useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, Plug, Plus, Trash2, X } from "lucide-react";
import { askMcpEnv, askMcpHeader, uploadItem } from "../backend";
import { skippedNote } from "../api";
import { useStore } from "../state/store";
import { ID_RULE, useIdField } from "../state/useIdField";
import { findAgent } from "../state/tree";
import { folderId, NO_FOLDER_ID } from "../state/family";
import { mark, ofField, ofItem, worst } from "../state/issues";
import { RUNTIME_INFO } from "../backend";
import { useDraft } from "../state/useDraft";
import type { McpEntry, McpScope } from "../types/family";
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
const FIELDS = ["id", "transport", "command", "args", "scope", "url", "port", "path", "clientHeaders", "serverEnv", "disabledTools", "toolAliases", "cwd", "oauth", "headersHelper"];

const SCOPES: { id: McpScope; name: string }[] = [{ id: "instance", name: "Instance" }, { id: "chat", name: "Chat" }, { id: "all", name: "All chats" }];
const FIXED_PORT = "A fixed port can run only one copy. Clear the port to choose.";
const PORT_TIP = "Leave it empty and Protean picks a free port, then starts the server with --port <number> after its arguments. If your server takes it under another name, add the environment variable port with that name as its value, such as my_port. With a port set, Protean adds nothing, and one copy serves all chats.";

/** One MCP server. Its form is in three parts: how Protean runs the server (harness-managed only),
 * how a client connects to it, and which of its tools the agent may use. `issues` are the backend's
 * complaints about this server: it opens (and turns red) when one stops a save, and each field they
 * name is marked. */
function McpCard({ draft, agentId, mcp, others, startOpen, issues, onChange, onRemove }: {
  draft: string; agentId: string; mcp: McpEntry; others: string[]; startOpen: boolean; issues: Issue[]; onChange: (m: McpEntry) => void; onRemove: () => void;
}) {
  const focus = useStore((s) => s.focus);
  const [open, setOpen] = useState(startOpen);
  const [uploaded, setUploaded] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const card = useRef<HTMLDivElement>(null);
  useEffect(() => { // a click on an issue in the save dialog
    if (focus?.kind === "mcp" && focus.agentId === agentId && focus.itemId === mcp.id) { setOpen(true); card.current?.scrollIntoView({ block: "nearest" }); }
  }, [focus?.n]); // eslint-disable-line react-hooks/exhaustive-deps
  const at = (field: string, name?: string) => ofField(issues, field, name);
  const idField = useIdField(mcp.id, (id) => others.includes(id), (id) => onChange({ ...mcp, id }), { clean: (text) => text.toLowerCase().replace(/[^a-z0-9-]/g, "-") });
  /** Upload the folder first, then name it in the server (autosave writes family.json). The folder's
   * name is the folder's name in the family: choosing the same name replaces it, and servers may share one. */
  async function pick(files: File[]) {
    if (!files.length) return;
    const cwd = folderId(files);
    setProblem(null);
    if (!cwd) return setProblem(NO_FOLDER_ID);
    setBusy(true);
    try {
      await useStore.getState().ensureDraft(); // the folder goes into the draft, which is made on the first change
      const out = await uploadItem(draft, agentId, "mcps", cwd, files);
      setUploaded(`${out.files} files uploaded. ${skippedNote(out.skipped)}`.trim());
      const now = findAgent(useStore.getState().draft!.agents, agentId)?.mcps ?? [];
      useStore.getState().setIssues(out.issues); // the folder is there now
      useStore.getState().updateAgent(agentId, { mcps: now.map((m) => (m.id === mcp.id ? { ...m, cwd } : m)) });
    } catch (e) { setProblem((e as Error).message); }
    setBusy(false);
  }
  const external = mcp.managedBy === "external";
  const stdio = !external && mcp.transport === "stdio";
  // fields this kind of server has no control for: an issue about one is listed at the top of the card
  const hidden = external ? ["transport", "command", "args", "scope", "port", "path", "serverEnv", "cwd"]
    : ["url", ...(stdio ? ["port", "path", "clientHeaders", "oauth", "headersHelper"] : [])];

  const setManaged = (m: "harness" | "external") => {
    if (m === mcp.managedBy) return; // switching rewrites the server: not for the one that is on
    if (m === "external") {
      onChange({ id: mcp.id, key: mcp.key, clientHeaderOrigin: mcp.clientHeaderOrigin, managedBy: "external", timeout: mcp.timeout, url: mcp.url ?? "", clientHeaders: mcp.clientHeaders ?? [], clientHeaderValues: mcp.clientHeaderValues ?? {}, clientHeaderStored: mcp.clientHeaderStored, disabledTools: mcp.disabledTools, toolAliases: mcp.toolAliases });
    } else {
      const next: McpEntry = { ...mcp, managedBy: "harness", transport: editor.newHarnessMcp.transport, command: mcp.command ?? editor.newHarnessMcp.command, clientHeaders: mcp.clientHeaders ?? [], clientHeaderValues: mcp.clientHeaderValues ?? {}, serverEnv: [], serverEnvValues: {}, serverEnvStored: [], serverEnvOrigin: {} };
      delete next.url; // a server Protean runs has a port and a path instead
      onChange(next);
    }
  };
  const setTransport = (t: "http" | "stdio") => {
    if (t === mcp.transport) return;
    const next: McpEntry = { ...mcp, transport: t };
    if (t === "stdio") { delete next.port; delete next.path; delete next.clientHeaders; delete next.clientHeaderValues; delete next.clientHeaderStored; delete next.clientHeaderOrigin; }
    else { next.clientHeaders = next.clientHeaders ?? []; next.clientHeaderValues = next.clientHeaderValues ?? {}; }
    onChange(next);
  };
  const aliases = Object.entries(mcp.toolAliases ?? {});
  const setAliases = (rows: [string, string][]) => onChange({ ...mcp, toolAliases: rows.length ? Object.fromEntries(rows) : undefined });
  const args = mcp.args ?? [];
  const setArgs = (next: string[]) => onChange({ ...mcp, args: next });
  const editor = useStore((s) => s.editor)!;
  const fixed = mcp.port !== undefined;
  const scope = mcp.scope ?? (fixed ? "all" : editor.mcpScope);
  /** A fixed port can run only one copy, so a narrower scope goes when a port is set. */
  const setPort = (text: string) => {
    const port = text ? Math.trunc(Number(text)) : undefined;
    onChange({ ...mcp, port, scope: port !== undefined && mcp.scope !== "all" ? undefined : mcp.scope });
  };
  const timeout = useDraft(mcp.timeout, (text) => onChange({ ...mcp, timeout: text ? Math.trunc(Number(text)) : undefined }));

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
          <Issues list={issues.filter((i) => !i.field || !FIELDS.includes(i.field) || hidden.includes(i.field))} />

          <div className="sect first">General</div>
          <div className={`field ${mark(at("id"))}`}>
            <label>ID <Req /></label>
            <input className={`input mono ${idField.wrong ? "error" : mark(at("id"))}`} {...idField.props} />
            {idField.wrong && <p className="hint" style={{ color: "var(--danger)" }}>{ID_RULE}</p>}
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
                  <InfoTip text="How Protean talks to the server it starts. HTTP: the server listens on a port of this machine. stdio: Protean talks to it through its standard input and output." />
                </label>
                <div className="seg">
                  <button className={stdio ? "" : "on"} onClick={() => setTransport("http")}>HTTP</button>
                  <button className={stdio ? "on" : ""} onClick={() => setTransport("stdio")}>stdio</button>
                </div>
                <Issues list={at("transport")} />
              </div>
              <div className={`field ${mark(at("scope"))}`}>
                <label>Scope
                  <InfoTip text="Who shares one running copy of the server. Instance: each agent instance has its own. Chat: the agents of one chat share one. All chats: every chat of the family shares one." />
                </label>
                <div className="seg">
                  {SCOPES.map((s) => (
                    <button key={s.id} className={scope === s.id ? "on" : ""} disabled={fixed && s.id !== "all"} title={fixed && s.id !== "all" ? FIXED_PORT : undefined}
                      onClick={() => onChange({ ...mcp, scope: s.id })}>{s.name}</button>
                  ))}
                </div>
                <Issues list={at("scope")} />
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
                <KeyValueEditor names={mcp.serverEnv ?? []} values={mcp.serverEnvValues ?? {}} stored={mcp.serverEnvStored} origin={mcp.serverEnvOrigin} ask={(key) => askMcpEnv(draft, agentId, mcp.id, key)} namePlaceholder="JIRA_TOKEN" valuePlaceholder="value" issues={at("serverEnv")}
                  onChange={(serverEnv, serverEnvValues, serverEnvStored, serverEnvOrigin) => onChange({ ...mcp, serverEnv, serverEnvValues, serverEnvStored, serverEnvOrigin })} />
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
              {external ? (
                <div className={`field ${mark(at("url"))}`}>
                  <label>URL <Req />
                    <InfoTip text="Where the server listens, for example https://example.com/mcp." />
                  </label>
                  <input className={`input mono ${mark(at("url"))}`} placeholder="https://example.com/mcp" value={mcp.url ?? ""} onChange={(e) => onChange({ ...mcp, url: e.target.value })} />
                  <Issues list={at("url")} />
                </div>
              ) : (
                <div className="row">
                  <div className={`field ${mark(at("port"))}`}>
                    <label>Port <InfoTip text={PORT_TIP} /></label>
                    <input className={`input mono ${mark(at("port"))}`} type="number" min={1} max={65535} placeholder="picked by Protean" value={mcp.port ?? ""} onChange={(e) => setPort(e.target.value)} />
                    <Issues list={at("port")} />
                  </div>
                  <div className={`field ${mark(at("path"))}`}>
                    <label>Path <InfoTip text="The path of the server's MCP endpoint." /></label>
                    <input className={`input mono ${mark(at("path"))}`} placeholder={editor.mcpPath} value={mcp.path ?? ""} onChange={(e) => onChange({ ...mcp, path: e.target.value || undefined })} />
                    <Issues list={at("path")} />
                  </div>
                </div>
              )}
              <div className={`field ${mark(at("clientHeaders"))}`}>
                <label>Client headers
                  <InfoTip text="Headers Protean sends with every request, such as an API key. The names go into family.json. The values stay on this device, in your keys folder, and are never published." />
                </label>
                <KeyValueEditor names={mcp.clientHeaders ?? []} values={mcp.clientHeaderValues ?? {}} stored={mcp.clientHeaderStored} origin={mcp.clientHeaderOrigin} ask={(key) => askMcpHeader(draft, agentId, mcp.id, key)} namePlaceholder="Authorization" valuePlaceholder="Bearer …" issues={at("clientHeaders")}
                  onChange={(clientHeaders, clientHeaderValues, clientHeaderStored, clientHeaderOrigin) => onChange({ ...mcp, clientHeaders, clientHeaderValues, clientHeaderStored, clientHeaderOrigin })} />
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
          <div className={`field ${mark(at("timeout"))}`} style={{ marginBottom: 0 }}>
            <label>Tool call timeout (seconds)
              <InfoTip text={`How long this device waits for one of this server's tools to answer. ${RUNTIME_INFO}`} />
            </label>
            <input className={`input${timeout.value ? "" : " stored"}`} type="number" min={1} placeholder={String(editor.runtime.mcpTimeoutSeconds)} {...timeout} />
            <Issues list={at("timeout")} />
          </div>
        </div>
      )}
    </div>
  );
}

export default function McpEditor({ draft, agentId, value, issues, onChange }: { draft: string; agentId: string; value: McpEntry[]; issues: Issue[]; onChange: (v: McpEntry[]) => void }) {
  const template = useStore((s) => s.editor)!.newMcp;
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
        const mine = [...ofItem(issues, "mcp", m.id), ...ofItem(issues, "settings", m.id)];
        return (
          <McpCard key={m.key ?? i} draft={draft} agentId={agentId} mcp={m} others={value.filter((_, j) => j !== i).map((o) => o.id)} issues={mine} startOpen={i === added || worst(mine) === "error"}
            onChange={(n) => onChange(value.map((x, j) => (j === i ? n : x)))} onRemove={() => onChange(value.filter((_, j) => j !== i))} />
        );
      })}
      <button className="btn" onClick={() => { setAdded(value.length); onChange([...value, { ...template, key: crypto.randomUUID(), id: `${template.id}-${value.length + 1}`, clientHeaders: [...template.clientHeaders] }]); }}>
        <Plus size={14} /> Add MCP server
      </button>
    </>
  );
}
