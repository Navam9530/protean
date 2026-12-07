import { useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, FolderUp, Plus, X, Zap } from "lucide-react";
import { useStore } from "../state/store";
import { uploadHook } from "../backend";
import { skippedNote } from "../api";
import { slugify } from "../state/family";
import { mark, ofField, ofHooks, ofItem, worst } from "../state/issues";
import Issues from "../components/Issues";
import Req from "../components/Req";
import ResizeHandle from "../components/ResizeHandle";
import RevealButton from "../components/RevealButton";
import type { Hook } from "../types/family";
import type { Issue } from "../types/issue";
import KeyValueEditor from "./KeyValueEditor";

/** The agent events a hook can listen to, in the order a run goes through them. */
export const EVENTS = [
  "chatStart", "chatEnd", "turnStart", "turnEnd", "textStart", "textEnd",
  "mediaStart", "mediaEnd", "preToolUse", "postToolUse", "preCompact", "postCompact",
];

const ID = /^[a-z0-9][a-z0-9-]*$/;
const FIELDS = ["id", "event", "action", "cwd", "env"]; // an issue about anything else is about the hook as a whole

/** A folder picker button. The folder's name becomes the folder's name in the family. */
function FolderButton({ label, busy, onPick }: { label: string; busy: boolean; onPick: (files: File[]) => void }) {
  return (
    <label className={`btn ${busy ? "disabled" : ""}`} onClick={(e) => e.stopPropagation()}>
      <FolderUp size={14} /> {busy ? "Uploading…" : label}
      <input type="file" hidden disabled={busy}
        // @ts-expect-error webkitdirectory is not in the DOM typings
        webkitdirectory="" onChange={(e) => { onPick(Array.from(e.target.files ?? [])); e.target.value = ""; }} />
    </label>
  );
}

/** One hook. `issues` are the backend's complaints about it: it opens (and turns red) when one stops a
 * save, and each field they name is marked. */
function HookRow({ hook, others, issues, busy, startOpen, draft, onChange, onFolder, onRemove }: {
  hook: Hook; others: string[]; issues: Issue[]; busy: boolean; startOpen: boolean; draft: string;
  onChange: (h: Hook) => void; onFolder: (files: File[]) => void; onRemove: () => void;
}) {
  const focus = useStore((s) => s.focus);
  const [open, setOpen] = useState(startOpen);
  const [idText, setIdText] = useState(hook.id); // what is typed; only a valid, unused id reaches the draft
  const [idErr, setIdErr] = useState(false);
  const row = useRef<HTMLDivElement>(null);
  useEffect(() => { setIdText(hook.id); setIdErr(false); }, [hook.id]); // another hook took this row's place
  useEffect(() => { // a click on an issue in the save dialog
    if (focus?.kind === "hook" && focus.itemId === hook.id) { setOpen(true); row.current?.scrollIntoView({ block: "nearest" }); }
  }, [focus?.n]); // eslint-disable-line react-hooks/exhaustive-deps
  const at = (field: string, name?: string) => ofField(issues, field, name);
  const count = hook.env?.length ?? 0;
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
        {hook.cwd && <RevealButton size={13} name={draft} kind="hooks" itemId={hook.cwd} />}
        <button className="btn ghost icon" style={{ width: 24, height: 24 }} title="Remove hook" onClick={(e) => { e.stopPropagation(); onRemove(); }}><X size={13} /></button>
      </div>
      {open && (
        <div className="mcp-body">
          <Issues list={issues.filter((i) => !i.field || !FIELDS.includes(i.field))} />
          <div className="row">
            <div className={`field ${idErr ? "error" : mark(at("id"))}`}>
              <label>ID <Req /></label>
              <input className={`input mono ${idErr ? "error" : mark(at("id"))}`} value={idText}
                onChange={(e) => setId(e.target.value.toLowerCase())}
                onBlur={() => { if (idErr) { setIdText(hook.id); setIdErr(false); } }} />
              <Issues list={at("id")} />
            </div>
            <div className={`field ${mark(at("event"))}`}>
              <label>Event <Req /></label>
              <select className={`select ${mark(at("event"))}`} value={hook.event} onChange={(e) => onChange({ ...hook, event: e.target.value })}>
                {EVENTS.map((e) => <option key={e}>{e}</option>)}
              </select>
              <Issues list={at("event")} />
            </div>
          </div>
          {idErr && <p className="hint" style={{ color: "var(--danger)", marginTop: -8 }}>IDs must be unique, lowercase letters, digits or dashes.</p>}
          <div className={`field ${mark(at("action"))}`}>
            <label>Command <Req /></label>
            <textarea className={`textarea mono ${mark(at("action")) || (hook.action.trim() ? "" : "todo")}`} style={{ minHeight: 56 }} spellCheck={false}
              placeholder="python3 run.py" value={hook.action} onChange={(e) => onChange({ ...hook, action: e.target.value })} />
            <span className="hint">Run with <code>sh -c</code>. The event arrives as JSON on stdin. Name the interpreter (<code>python3 run.py</code>, not <code>./run.py</code>): files uploaded here have no executable bit.</span>
            <Issues list={at("action")} />
          </div>
          <div className={`field ${mark(at("cwd"))}`}>
            <label>Folder</label>
            {hook.cwd ? (
              <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                <code>hooks/{hook.cwd}/</code>
                <FolderButton label="Replace folder" busy={busy} onPick={onFolder} />
                <button className="btn ghost" onClick={() => onChange({ ...hook, cwd: undefined })}>Remove folder</button>
              </div>
            ) : (
              <div><FolderButton label="Add a folder" busy={busy} onPick={onFolder} /></div>
            )}
            <span className="hint">Optional. The command runs in this folder, and its files are published with the family. Without one it runs in the family folder. Choosing a folder with the same name as an existing one replaces it.</span>
            <Issues list={at("cwd")} />
          </div>
          <div className={`field ${mark(at("env"))}`} style={{ marginBottom: 0 }}>
            <label>Environment variables</label>
            <KeyValueEditor names={hook.env ?? []} values={hook.envValues ?? {}} namePlaceholder="API_KEY" valuePlaceholder="value" issues={at("env")}
              onChange={(env, envValues) => onChange({ ...hook, env: env.length ? env : undefined, envValues })} />
            <span className="hint">What the command needs. The names go into family.json. The values stay on this device, in your keys folder, and are never published.</span>
          </div>
        </div>
      )}
    </div>
  );
}

/** The family’s hooks: when an event happens, run a command, in a folder of the family if it has one. */
export default function HooksPanel({ onClose }: { onClose: () => void }) {
  const { draft, updateHooks, ensureDraft, refreshIssues } = useStore();
  const issues = useStore((s) => s.issues);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | null>(null); // the row that is uploading
  const [added, setAdded] = useState<number | null>(null); // a hook just added opens so it can be set up; the rest start collapsed, unless one has an error
  if (!draft) return null;
  const hooks = draft.hooks;
  const mine = ofHooks(issues);

  /** Upload the folder first, then name it in the hook (autosave writes family.json). The folder's
   * name is the folder's name in the family: choosing the same name replaces it. */
  async function pick(files: File[], at: number) {
    if (!files.length || !draft) return;
    const cwd = slugify(files[0].webkitRelativePath.split("/")[0]);
    setError(null); setNote(null);
    if (!cwd) return setError("The folder name must contain letters or digits.");
    setBusy(at);
    try {
      await ensureDraft(); // the folder goes into the draft, which is made on the first change
      const out = await uploadHook(draft.name, cwd, files);
      const now = useStore.getState().draft?.hooks ?? [];
      updateHooks(now.map((h, j) => (j === at ? { ...h, cwd } : h)));
      setNote(skippedNote(out.skipped) || null);
      void refreshIssues(); // the folder is there now
    } catch (e) { setError((e as Error).message); }
    setBusy(null);
  }

  function add() {
    const taken = new Set(hooks.map((h) => h.id));
    let n = hooks.length + 1;
    while (taken.has(`hook-${n}`)) n++;
    setAdded(hooks.length);
    updateHooks([...hooks, { id: `hook-${n}`, event: "turnEnd", action: "" }]);
  }

  return (
    <aside className="panel">
      <ResizeHandle menu="panel" edge="left" label="Resize the panel" />
      <div className="tabs">
        <button className="tab on">Hooks{hooks.length > 0 && <span className="count">{hooks.length}</span>}{worst(mine) && <span className={`dot ${worst(mine)}`} />}</button>
        <button className="btn ghost icon tabs-close" title="Close" aria-label="Close" onClick={onClose}><X size={16} /></button>
      </div>
      <div className="panel-body">
        <p className="hint" style={{ marginTop: 0 }}>When an event happens in any agent, Protean runs the hook’s command with the event as JSON. Hooks of one event run in the order listed.</p>
        {hooks.length === 0 && <p className="hint">No hooks yet.</p>}
        {hooks.map((h, i) => {
          const own = ofItem(issues, "hook", h.id);
          return (
            <HookRow key={i} hook={h} draft={draft.name} busy={busy === i} issues={own} startOpen={i === added || worst(own) === "error"}
              others={hooks.filter((_, j) => j !== i).map((o) => o.id)}
              onChange={(n) => updateHooks(hooks.map((x, j) => (j === i ? n : x)))}
              onFolder={(files) => void pick(files, i)}
              onRemove={() => updateHooks(hooks.filter((_, j) => j !== i))} />
          );
        })}
        <button className="btn" style={{ marginTop: 12 }} onClick={add}><Plus size={14} /> Add a hook</button>
        <p className="hint">Removing a hook only unlists it: its folder stays until you save. Add a .gitignore to a folder to leave out what shouldn’t be published.</p>
        {note && <p className="hint">{note}</p>}
        {error && <div className="mp-error">{error}</div>}
      </div>
    </aside>
  );
}
