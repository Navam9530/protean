import { useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, Plus, X, Zap } from "lucide-react";
import { useStore } from "../state/store";
import { findAgent } from "../state/tree";
import { askHookValues, uploadItem } from "../backend";
import { skippedNote } from "../api";
import { slugify } from "../state/family";
import { unseenHook, withHookValues } from "../state/values";
import { mark, ofField, ofItem, worst } from "../state/issues";
import FolderButton from "../components/FolderButton";
import InfoTip from "../components/InfoTip";
import Issues from "../components/Issues";
import Req from "../components/Req";
import RevealButton from "../components/RevealButton";
import type { Hook } from "../types/family";
import type { Issue } from "../types/issue";
import KeyValueEditor from "./KeyValueEditor";

/** The agent events a hook can listen to, in the order a run goes through them. */
export const EVENTS = [
  "agentStart", "agentEnd", "turnStart", "turnEnd", "textStart", "textEnd",
  "mediaStart", "mediaEnd", "preToolUse", "postToolUse", "preCompact", "postCompact",
];

const ID = /^[a-z0-9][a-z0-9-]*$/;
const FIELDS = ["id", "event", "action", "cwd", "env"]; // an issue about anything else is about the hook as a whole

/** One hook. `issues` are the backend's complaints about it: it opens (and turns red) when one stops a
 * save, and each field they name is marked. */
function HookRow({ hook, others, issues, busy, startOpen, draft, agentId, onChange, onFolder, onRemove }: {
  hook: Hook; others: string[]; issues: Issue[]; busy: boolean; startOpen: boolean; draft: string; agentId: string;
  onChange: (h: Hook) => void; onFolder: (files: File[]) => void; onRemove: () => void;
}) {
  const focus = useStore((s) => s.focus);
  const scope = useStore((s) => s.materialized) ? "draft" : "family"; // a saved family has no draft folder until it is edited
  const [open, setOpen] = useState(startOpen);
  const [idText, setIdText] = useState(hook.id); // what is typed; only a valid, unused id reaches the draft
  const [idErr, setIdErr] = useState(false);
  const row = useRef<HTMLDivElement>(null);
  useEffect(() => { setIdText(hook.id); setIdErr(false); }, [hook.id]); // another hook took this row's place
  useEffect(() => { // a click on an issue in the save dialog
    if (focus?.kind === "hook" && focus.agentId === agentId && focus.itemId === hook.id) { setOpen(true); row.current?.scrollIntoView({ block: "nearest" }); }
  }, [focus?.n]); // eslint-disable-line react-hooks/exhaustive-deps
  const at = (field: string, name?: string) => ofField(issues, field, name);
  const count = hook.env?.length ?? 0;
  const latest = useRef({ hook, onChange });
  latest.current = { hook, onChange };
  /** The values are kept under the hook's id: fetch the ones not seen yet, so that they follow a new id. */
  function adopt() {
    if (!unseenHook(hook)) return;
    askHookValues(scope, draft, agentId, hook.id).then((got) => latest.current.onChange(withHookValues(latest.current.hook, got)), () => undefined);
  }
  const setId = (v: string) => {
    setIdText(v);
    const ok = ID.test(v) && !others.includes(v);
    setIdErr(!ok);
    if (ok) onChange({ ...hook, id: v });
  };
  return (
    <div className={`mcp ${mark(issues)}`} ref={row}>
      <div className="mcp-head" onClick={() => setOpen(!open)}>
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        <Zap size={14} color="var(--accent)" />
        <span className="nm">{hook.id}</span>
        <span className="tag">{hook.event}</span>
        {count > 0 && <span className="tag">{count} variable{count === 1 ? "" : "s"}</span>}
        {hook.cwd && <RevealButton size={13} name={draft} kind="hooks" agentId={agentId} itemId={hook.cwd} />}
        <button className="btn ghost icon" style={{ width: 24, height: 24 }} title="Remove hook" onClick={(e) => { e.stopPropagation(); onRemove(); }}><X size={13} /></button>
      </div>
      {open && (
        <div className="mcp-body">
          <Issues list={issues.filter((i) => !i.field || !FIELDS.includes(i.field))} />
          <div className="sect first">Trigger</div>
          <div className="row">
            <div className={`field ${idErr ? "error" : mark(at("id"))}`}>
              <label>ID <Req />
                <InfoTip text="A short name for this hook: lowercase letters, digits and dashes, unique among this agent's hooks." />
              </label>
              <input className={`input mono ${idErr ? "error" : mark(at("id"))}`} value={idText}
                onFocus={adopt} onChange={(e) => setId(e.target.value.toLowerCase())}
                onBlur={() => { if (idErr) { setIdText(hook.id); setIdErr(false); } }} />
              <Issues list={at("id")} />
            </div>
            <div className={`field ${mark(at("event"))}`}>
              <label>Event <Req />
                <InfoTip text="The moment in the agent's run that fires the hook. They are listed in the order a run goes through them." />
              </label>
              <select className={`select ${mark(at("event"))}`} value={hook.event} onChange={(e) => onChange({ ...hook, event: e.target.value })}>
                {EVENTS.map((e) => <option key={e}>{e}</option>)}
              </select>
              <Issues list={at("event")} />
            </div>
          </div>
          {idErr && <p className="hint" style={{ color: "var(--danger)", marginTop: -8 }}>IDs must be unique, lowercase letters, digits or dashes.</p>}
          <div className="sect">Action</div>
          <div className={`field ${mark(at("action"))}`}>
            <label>Command <Req />
              <InfoTip text="Run with sh -c. The event arrives as JSON on stdin. Name the interpreter (python3 run.py, not ./run.py): files uploaded here have no executable bit." />
            </label>
            <textarea className={`textarea mono ${mark(at("action")) || (hook.action.trim() ? "" : "todo")}`} style={{ minHeight: 56 }} spellCheck={false}
              placeholder="python3 run.py" value={hook.action} onChange={(e) => onChange({ ...hook, action: e.target.value })} />
            <Issues list={at("action")} />
          </div>
          <div className={`field ${mark(at("cwd"))}`}>
            <label>Folder
              <InfoTip text="Optional. The command runs in this folder, and its files are published with the family. Without one it runs in the family folder. Choosing a folder with the same name as an existing one replaces it. Add a .gitignore to leave out what shouldn't be published." />
            </label>
            {hook.cwd ? (
              <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                <code>hooks/{agentId}/{hook.cwd}/</code>
                <FolderButton label="Replace folder" busy={busy} onPick={onFolder} />
                <button className="btn ghost" onClick={() => onChange({ ...hook, cwd: undefined })}>Remove folder</button>
              </div>
            ) : (
              <div><FolderButton label="Add a folder" busy={busy} onPick={onFolder} /></div>
            )}
            <Issues list={at("cwd")} />
          </div>
          <div className={`field ${mark(at("env"))}`} style={{ marginBottom: 0 }}>
            <label>Environment variables
              <InfoTip text="What the command needs. The names go into family.json. The values stay on this device, in your keys folder, and are never published." />
            </label>
            <KeyValueEditor names={hook.env ?? []} values={hook.envValues ?? {}} stored={hook.envStored} ask={() => askHookValues(scope, draft, agentId, hook.id)} namePlaceholder="API_KEY" valuePlaceholder="value" issues={at("env")}
              onChange={(env, envValues) => onChange({ ...hook, env: env.length ? env : undefined, envValues })} />
          </div>
        </div>
      )}
    </div>
  );
}

/** The hooks of one agent: when an event happens to it, run a command, in a folder of the family if it has one. */
export default function HooksEditor({ draft, agentId, value, issues, onChange }: { draft: string; agentId: string; value: Hook[]; issues: Issue[]; onChange: (v: Hook[]) => void }) {
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | null>(null); // the row that is uploading
  const [added, setAdded] = useState<number | null>(null); // a hook just added opens so it can be set up; the rest start collapsed, unless one has an error

  /** Upload the folder first, then name it in the hook (autosave writes family.json). The folder's
   * name is the folder's name in the family: choosing the same name replaces it. */
  async function pick(files: File[], at: number) {
    if (!files.length) return;
    const cwd = slugify(files[0].webkitRelativePath.split("/")[0]);
    setError(null); setNote(null);
    if (!cwd) return setError("The folder name must contain letters or digits.");
    setBusy(at);
    try {
      await useStore.getState().ensureDraft(); // the folder goes into the draft, which is made on the first change
      const out = await uploadItem(draft, agentId, "hooks", cwd, files);
      const now = findAgent(useStore.getState().draft!.agents, agentId)?.hooks ?? [];
      onChange(now.map((h, j) => (j === at ? { ...h, cwd } : h)));
      setNote(skippedNote(out.skipped) || null);
      void useStore.getState().refreshIssues(); // the folder is there now
    } catch (e) { setError((e as Error).message); }
    setBusy(null);
  }

  function add() {
    const taken = new Set(value.map((h) => h.id));
    let n = value.length + 1;
    while (taken.has(`hook-${n}`)) n++;
    setAdded(value.length);
    onChange([...value, { id: `hook-${n}`, event: "turnEnd", action: "" }]);
  }

  return (
    <>
      <div className="field" style={{ marginBottom: 8 }}>
        <label>Hooks
          <InfoTip text="When an event happens to this agent, Protean runs the hook's command with the event as JSON. Hooks of one event run in the order listed. Removing a hook only unlists it: its folder stays until you save." />
        </label>
      </div>
      {value.length === 0 && <p className="hint" style={{ marginTop: 0 }}>No hooks yet.</p>}
      {value.map((h, i) => {
        const own = ofItem(issues, "hook", h.id);
        return (
          <HookRow key={i} hook={h} draft={draft} agentId={agentId} busy={busy === i} issues={own} startOpen={i === added || worst(own) === "error"}
            others={value.filter((_, j) => j !== i).map((o) => o.id)}
            onChange={(n) => onChange(value.map((x, j) => (j === i ? n : x)))}
            onFolder={(files) => void pick(files, i)}
            onRemove={() => onChange(value.filter((_, j) => j !== i))} />
        );
      })}
      <button className="btn" style={{ marginTop: 12 }} onClick={add}><Plus size={14} /> Add a hook</button>
      {note && <p className="hint">{note}</p>}
      {error && <div className="mp-error">{error}</div>}
    </>
  );
}
