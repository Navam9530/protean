import { useEffect, useState } from "react";
import { Trash2, X, FolderUp } from "lucide-react";
import { useStore } from "../state/store";
import { findAgent, walk } from "../state/tree";
import { askHookValues, askMcpValues, uploadItem } from "../backend";
import { skippedNote } from "../api";
import { slugify } from "../state/family";
import { skillFolderChanged } from "../state/promptSync";
import { unseenHook, unseenMcp, withHookValues, withMcpValues } from "../state/values";
import { mark, ofAgent, ofField, ofItem, worst } from "../state/issues";
import type { Issue } from "../types/issue";
import ConfirmDialog from "../components/ConfirmDialog";
import InfoTip from "../components/InfoTip";
import Issues from "../components/Issues";
import Req from "../components/Req";
import ResizeHandle from "../components/ResizeHandle";
import HooksEditor from "./HooksEditor";
import McpEditor from "./McpEditor";
import SkillRow from "./SkillRow";
import { RuntimeGeneral, RuntimeTools, SummaryPrompt } from "./AgentRuntime";
import { renameKeepingSettings } from "../state/configuration";
import AutoTextarea from "../components/AutoTextarea";

type Tab = "general" | "prompt" | "tools" | "skills" | "hooks";
type ToolsTab = "mcps" | "sub-agents";

/** The tab an issue is shown in. */
const tabOf = (i: Issue): Tab =>
  i.kind === "skill" ? "skills" : i.kind === "hook" ? "hooks" : i.kind === "mcp" || i.field === "sub-agents" || i.field === "toolBudgetPct" ? "tools" : i.field === "prompt" ? "prompt" : "general";

export default function AgentPanel() {
  const { draft, selectedId, select, updateAgent, renameAgentId, deleteAgent, ensureDraft, refreshIssues } = useStore();
  const issues = useStore((s) => s.issues);
  const focus = useStore((s) => s.focus);
  const materialized = useStore((s) => s.materialized); // a saved family has no draft folder until it is edited
  const [skillError, setSkillError] = useState<string | null>(null);
  const [skillNote, setSkillNote] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const agent = draft && selectedId ? findAgent(draft.agents, selectedId) : null;
  const mine = agent ? ofAgent(issues, agent.id) : [];
  // Open on the first tab that has an error (else advice), so a click on a red box lands on the problem.
  const [tab, setTab] = useState<Tab>(() => { const first = mine.find((i) => i.severity === "error") ?? mine[0]; return first ? tabOf(first) : "general"; });
  const [toolsTab, setToolsTab] = useState<ToolsTab>("mcps");
  const [promptTab, setPromptTab] = useState<"main" | "summary">("main");
  const [idText, setIdText] = useState(agent?.id ?? "");
  const [idErr, setIdErr] = useState(false);
  const [confirm, setConfirm] = useState(false);
  useEffect(() => { // a click on a problem in the save dialog
    if (!focus || focus.agentId !== selectedId) return;
    setTab(tabOf(focus));
    if (focus.kind === "mcp") setToolsTab("mcps");
    if (focus.field === "prompt") setPromptTab("main");
    if (focus.field === "sub-agents") setToolsTab("sub-agents");
  }, [focus?.n]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!agent || !draft) return null;
  const isRoot = draft.agents.id === agent.id;
  const set = (p: Parameters<typeof updateAgent>[1]) => updateAgent(agent.id, p);
  // Skill, MCP server and hook folders are stored under the agent's id, so the id is fixed once it has any.
  const idLocked = agent.skills.length > 0 || agent.mcps.some((m) => m.managedBy === "harness" && m.cwd) || agent.hooks.some((h) => h.cwd);
  /** The values of an agent's servers and hooks are kept under its id: fetch the ones not seen yet, so that they follow a new id. */
  async function adoptStored() {
    if (idLocked || !draft) return;
    const where = materialized ? "draft" : "family";
    try {
      const mcps = await Promise.all(agent!.mcps.map(async (m) => (unseenMcp(m) ? withMcpValues(m, await askMcpValues(where, draft.name, agent!.id, m.id)) : m)));
      const hooks = await Promise.all(agent!.hooks.map(async (h) => (unseenHook(h) ? withHookValues(h, await askHookValues(where, draft.name, agent!.id, h.id)) : h)));
      if (mcps.some((m, i) => m !== agent!.mcps[i]) || hooks.some((h, i) => h !== agent!.hooks[i])) set({ mcps, hooks });
    } catch { /* the values stay on the backend: a new id would leave them behind, and the missing ones are flagged */ }
  }
  const at = (field: string) => ofField(mine.filter((i) => i.kind === "agent"), field);
  const levelOf = (t: Tab) => worst(mine.filter((i) => tabOf(i) === t));
  const childLevel = (id: string) => worst(ofAgent(issues, id));

  /** Upload first, then list the id in family.json (autosave writes it). */
  async function addSkill(files: File[]) {
    if (!files.length || !draft) return;
    const id = slugify(files[0].webkitRelativePath.split("/")[0]);
    setSkillError(null); setSkillNote(null);
    if (!id) return setSkillError("The folder name must contain letters or digits.");
    setUploading(true);
    try {
      await ensureDraft(); // the folder goes into the draft, which is made on the first change
      const out = await uploadItem(draft.name, agent!.id, "skills", id, files);
      setSkillNote(skippedNote(out.skipped) || null);
      if (!agent!.skills.some((s) => s.id === id)) set({ skills: [...agent!.skills, { id }] });
      else { void refreshIssues(); skillFolderChanged(agent!.id); } // the same folder again: its issues, and its front matter, may have changed
    } catch (e) { setSkillError((e as Error).message); }
    setUploading(false);
  }
  /** Only unlist it: the folder stays in the draft until it is saved, so undo can bring it back. */
  const dropSkill = (id: string) => set({ skills: agent!.skills.filter((x) => x.id !== id) });

  const tabs: [Tab, string, number?][] = [
    ["general", "General"],
    ["prompt", "Prompt"],
    ["tools", "Tools"],
    ["skills", "Skills", agent.skills.length],
    ["hooks", "Hooks", agent.hooks.length],
  ];

  return (
    <aside className="panel">
      <ResizeHandle menu="panel" edge="left" label="Resize the panel" />
      <div className="tabs">
        {tabs.map(([k, label, n]) => {
          const level = levelOf(k);
          return (
            <button key={k} className={`tab ${tab === k ? "on" : ""}`} onClick={() => setTab(k)}>
              {label}{n ? <span className="count">{n}</span> : null}{level && <span className={`dot ${level}`} />}
            </button>
          );
        })}
        <button className="btn ghost icon tabs-close" title="Close" aria-label="Close" onClick={() => select(null)}><X size={16} /></button>
      </div>

      <div className="panel-body">
        {tab === "general" && (
          <>
            <div className="sect first">Identity</div>
            <div className="row">
              <div className={`field ${mark(at("name"))}`}>
                <label>Name <Req />
                  <InfoTip text="What the canvas shows, and what a parent agent calls this one by." />
                </label>
                <input className={`input ${mark(at("name"))}`} value={agent.name} onChange={(e) => set({ name: e.target.value })} />
                <Issues list={at("name")} />
              </div>
              <div className={`field ${mark(at("id"))}`}>
                <label>ID <Req />
                  <InfoTip text="This agent's short name in files and folders: prompts/<id>.md, and its skills, MCP and hook folders. Lowercase letters, digits and dashes. It can't change once the agent has skills or folders." />
                </label>
                <input
                  className={`input mono ${idErr ? "error" : mark(at("id"))}`}
                  value={idText}
                  disabled={idLocked}
                  title={idLocked ? "Remove this agent’s skills and folders to change its id" : undefined}
                  onFocus={() => void adoptStored()}
                  // the agent is renamed when the field is left (or on Enter), not at every key
                  onChange={(e) => {
                    const v = e.target.value.toLowerCase();
                    setIdText(v);
                    setIdErr(!/^[a-z0-9][a-z0-9-]*$/.test(v) || (v !== agent.id && !!findAgent(draft.agents, v)));
                  }}
                  onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); }}
                  onBlur={() => {
                    if (idErr) { setIdText(agent.id); setIdErr(false); }
                    else if (idText !== agent.id) void renameKeepingSettings(draft.name, agent.id, idText, () => renameAgentId(agent.id, idText));
                  }}
                />
                <Issues list={at("id")} />
              </div>
            </div>
            {idErr && <p className="hint" style={{ color: "var(--danger)", marginTop: -8 }}>IDs must be unique, lowercase letters, digits or dashes.</p>}
            <Issues list={at("sub-agents")} />
            <div className={`field ${mark(at("description"))}`}>
              <label>Description <Req />
                <InfoTip text={isRoot ? "This text is shown on the family’s card on the home screen." : "A parent agent reads this to decide when to call this one."} />
              </label>
              <AutoTextarea className={`textarea desc ${mark(at("description"))}`} value={agent.description} placeholder="What does this agent do? Parents read this to decide when to call it."
                onChange={(e) => set({ description: e.target.value })} />
              <Issues list={at("description")} />
            </div>
            <RuntimeGeneral draftName={draft.name} agentId={agent.id} isRoot={isRoot} />
          </>
        )}

        {tab === "prompt" && (
          <>
            <div className="seg-center">
              <div className="seg">
                <button className={promptTab === "main" ? "on" : ""} onClick={() => setPromptTab("main")}>
                  Main prompt{worst(at("prompt")) && <span className={`dot ${worst(at("prompt"))}`} />}
                </button>
                <button className={promptTab === "summary" ? "on" : ""} onClick={() => setPromptTab("summary")}>Summary prompt</button>
              </div>
            </div>
            {promptTab === "summary" && <SummaryPrompt draftName={draft.name} agentId={agent.id} />}
            {promptTab === "main" && (
            <div className={`field ${mark(at("prompt"))}`}>
              <label>Main prompt
                <InfoTip text={`The agent's instructions. It is saved as prompts/${agent.id}.md in the family. Protean also writes the <sub_agents>, <agent_tools> and <skills> blocks here, listing what this agent can call and use, and writes a block again when its sub-agents or skills change. You can edit them; writing a block again replaces your edits to it.`} />
              </label>
              <AutoTextarea className={`textarea mono prompt ${mark(at("prompt"))}`} placeholder="You are…" value={agent.prompt ?? ""} onChange={(e) => set({ prompt: e.target.value })} />
              <Issues list={at("prompt")} />
            </div>
            )}
          </>
        )}

        {tab === "tools" && (
          <>
            <RuntimeTools draftName={draft.name} agentId={agent.id} />
            <div className="sect">Tools &amp; agents</div>
            <div className="seg-center">
            <div className="seg">
              <button className={toolsTab === "mcps" ? "on" : ""} onClick={() => setToolsTab("mcps")}>
                MCPs{agent.mcps.length > 0 && ` (${agent.mcps.length})`}
                {worst(mine.filter((i) => i.kind === "mcp")) && <span className={`dot ${worst(mine.filter((i) => i.kind === "mcp"))}`} />}
              </button>
              <button className={toolsTab === "sub-agents" ? "on" : ""} onClick={() => setToolsTab("sub-agents")}>
                Sub-Agents{agent["sub-agents"].length > 0 && ` (${agent["sub-agents"].length})`}
                {worst(agent["sub-agents"].flatMap((c) => ofAgent(issues, c.id))) && <span className={`dot ${worst(agent["sub-agents"].flatMap((c) => ofAgent(issues, c.id)))}`} />}
              </button>
            </div>
            </div>
            {toolsTab === "mcps" && <McpEditor draft={draft.name} agentId={agent.id} value={agent.mcps} issues={mine} onChange={(mcps) => set({ mcps })} />}
            {toolsTab === "sub-agents" && (
              <div className="field">
                <label>Sub-agents
                  <InfoTip text="Agents this one can call as tools; each is described to it by its description. Add one with the + button on the canvas." />
                </label>
                {agent["sub-agents"].length === 0 && <span className="hint">None yet.</span>}
                {agent["sub-agents"].map((c) => (
                  <button key={c.id} className={`child-link ${mark(ofAgent(issues, c.id))}`} title={childLevel(c.id) ? "This agent has something to fix" : undefined} onClick={() => select(c.id)}>
                    {c.name || c.id}
                  </button>
                ))}
              </div>
            )}
          </>
        )}

        {tab === "skills" && (
          <>
            <div className="field" style={{ marginBottom: 8 }}>
              <label>Skills
                <InfoTip text="Folders of instructions and scripts this agent can use. A skill folder must contain SKILL.md; its name becomes the skill's id, and uploading the same name again replaces it. Removing a skill only unlists it: the folder stays until you save." />
              </label>
            </div>
            {agent.skills.length === 0 && <p className="hint" style={{ marginTop: 0 }}>No skills attached.</p>}
            {agent.skills.map((s) => (
              <SkillRow key={s.id} draft={draft.name} agentId={agent.id} skill={s} issues={ofItem(mine, "skill", s.id)} onRemove={() => dropSkill(s.id)}
                onChange={(n) => set({ skills: agent.skills.map((x) => (x.id === s.id ? n : x)) })} />
            ))}
            <label className={`btn ${uploading ? "disabled" : ""}`}>
              <FolderUp size={14} /> {uploading ? "Uploading…" : "Add a skill folder"}
              <input type="file" hidden disabled={uploading}
                // @ts-expect-error webkitdirectory is not in the DOM typings
                webkitdirectory="" onChange={(e) => { void addSkill(Array.from(e.target.files ?? [])); e.target.value = ""; }} />
            </label>
            {skillNote && <p className="hint">{skillNote}</p>}
            {skillError && <div className="mp-error">{skillError}</div>}
          </>
        )}

        {tab === "hooks" && (
          <HooksEditor draft={draft.name} agentId={agent.id} value={agent.hooks} issues={mine} onChange={(hooks) => set({ hooks })} />
        )}
      </div>

      {!isRoot && (
        <div className="panel-foot">
          <button className="btn danger" onClick={() => setConfirm(true)}><Trash2 size={14} /> Delete agent</button>
        </div>
      )}
      {confirm && (
        <ConfirmDialog title={`Delete “${agent.name || agent.id}”?`} confirmLabel="Delete agent"
          onCancel={() => setConfirm(false)} onConfirm={() => deleteAgent(agent.id)}>
          {(() => { let n = 0; walk(agent, () => n++); return n > 1 ? `This also deletes its ${n - 1} sub-agent${n > 2 ? "s" : ""}. ` : ""; })()}
          This can’t be undone.
        </ConfirmDialog>
      )}
    </aside>
  );
}
