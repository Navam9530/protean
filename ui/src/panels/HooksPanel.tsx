import { useState } from "react";
import { AlertTriangle, ChevronDown, ChevronRight, FolderUp, Plus, X, Zap } from "lucide-react";
import { useStore } from "../state/store";
import { uploadAction } from "../backend";
import { slugify } from "../state/family";
import RevealButton from "../components/RevealButton";
import type { Hook } from "../types/family";
import KeyValueEditor from "./KeyValueEditor";

/** The agent events a hook can listen to, in the order a run goes through them. */
export const EVENTS = [
  "chatStart", "chatEnd", "turnStart", "turnEnd", "textStart", "textEnd",
  "mediaStart", "mediaEnd", "preToolUse", "postToolUse", "preCompact", "postCompact",
];

/** Actions that run for more than one event: the same advice the backend gives when saving. */
function shared(hooks: Hook[]) {
  const events: Record<string, string[]> = {};
  for (const h of hooks) (events[h.action] ??= []).push(h.event);
  return Object.entries(events).filter(([, e]) => e.length > 1);
}

/** A folder picker button. The folder's name is the action's id. */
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

function HookRow({ hook, twin, busy, onChange, onFolder, onRemove, draft }: {
  hook: Hook; twin: boolean; busy: boolean; draft: string;
  onChange: (h: Hook) => void; onFolder: (files: File[]) => void; onRemove: () => void;
}) {
  const [open, setOpen] = useState(false);
  const count = hook.env?.length ?? 0;
  return (
    <div className="mcp">
      <div className="mcp-head" onClick={() => setOpen(!open)}>
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        <Zap size={14} color="var(--accent)" />
        <span className="nm">{hook.event}</span>
        <span className="tag">{hook.action}</span>
        {count > 0 && <span className="tag">{count} variable{count === 1 ? "" : "s"}</span>}
        <RevealButton size={13} name={draft} kind="actions" itemId={hook.action} />
        <button className="btn ghost icon" style={{ width: 24, height: 24 }} title="Remove hook" onClick={(e) => { e.stopPropagation(); onRemove(); }}><X size={13} /></button>
      </div>
      {open && (
        <div className="mcp-body">
          <div className="field">
            <label>Event</label>
            <select className="select" value={hook.event} onChange={(e) => onChange({ ...hook, event: e.target.value })}>
              {EVENTS.map((e) => <option key={e}>{e}</option>)}
            </select>
          </div>
          <div className="field">
            <label>Action folder</label>
            <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
              <code>actions/{hook.action}/</code>
              <FolderButton label="Replace folder" busy={busy} onPick={onFolder} />
            </div>
          </div>
          {twin && <div className="mp-error"><AlertTriangle size={14} /> This event and action are listed twice. Remove one before saving.</div>}
          <div className="field" style={{ marginBottom: 0 }}>
            <label>Environment variables</label>
            <KeyValueEditor names={hook.env ?? []} values={hook.envValues ?? {}} namePlaceholder="API_KEY" valuePlaceholder="value"
              onChange={(env, envValues) => onChange({ ...hook, env: env.length ? env : undefined, envValues })} />
            <span className="hint">What the action’s script needs. The names go into family.json. The values stay on this device, in your keys folder, and are never published.</span>
          </div>
        </div>
      )}
    </div>
  );
}

/** A hook that has no folder yet. It exists only here: family.json lists it once a folder is chosen. */
function NewHook({ event, busy, onEvent, onFolder, onCancel }: {
  event: string; busy: boolean; onEvent: (e: string) => void; onFolder: (files: File[]) => void; onCancel: () => void;
}) {
  return (
    <div className="mcp">
      <div className="mcp-body" style={{ borderTop: 0, paddingTop: 12 }}>
        <div className="field">
          <label>Event</label>
          <select className="select" value={event} onChange={(e) => onEvent(e.target.value)}>
            {EVENTS.map((e) => <option key={e}>{e}</option>)}
          </select>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          <FolderButton label="Choose action folder" busy={busy} onPick={onFolder} />
          <button className="btn ghost" disabled={busy} onClick={onCancel}>Cancel</button>
        </div>
      </div>
    </div>
  );
}

/** The family’s hooks: when an event happens, run the script in an action folder. */
export default function HooksPanel({ onClose }: { onClose: () => void }) {
  const { draft, updateHooks, ensureDraft } = useStore();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | "new" | null>(null); // the row that is uploading
  const [newEvent, setNewEvent] = useState<string | null>(null); // set while a hook without a folder is being added
  if (!draft) return null;
  const hooks = draft.hooks;
  const same = (a: Hook, b: Hook) => a.event === b.event && a.action === b.action;

  /** Upload the folder first, then list the hook in family.json (autosave writes it). `at` is the
   * hook whose folder is replaced; without it a new hook is added for `newEvent`. */
  async function pick(files: File[], at?: number) {
    if (!files.length || !draft) return;
    const id = slugify(files[0].webkitRelativePath.split("/")[0]);
    setError(null);
    if (!id) return setError("The folder name must contain letters or digits.");
    setBusy(at ?? "new");
    try {
      await ensureDraft(); // the folder goes into the draft, which is made on the first change
      await uploadAction(draft.name, id, files);
      if (at === undefined) { updateHooks([...hooks, { event: newEvent ?? "turnEnd", action: id }]); setNewEvent(null); }
      else updateHooks(hooks.map((h, j) => (j === at ? { ...h, action: id } : h)));
    } catch (e) { setError((e as Error).message); }
    setBusy(null);
  }

  return (
    <aside className="panel">
      <div className="tabs">
        <button className="tab on">Hooks{hooks.length > 0 && <span className="count">{hooks.length}</span>}</button>
        <button className="btn ghost icon tabs-close" title="Close" aria-label="Close" onClick={onClose}><X size={16} /></button>
      </div>
      <div className="panel-body">
        <p className="hint" style={{ marginTop: 0 }}>When an event happens in any agent, Protean runs the action’s script with the event as JSON. Hooks of one event run in the order listed.</p>
        {hooks.length === 0 && newEvent === null && <p className="hint">No hooks yet.</p>}
        {hooks.map((h, i) => (
          <HookRow key={i} hook={h} draft={draft.name} busy={busy === i}
            twin={hooks.some((o, j) => j !== i && same(o, h))}
            onChange={(n) => updateHooks(hooks.map((x, j) => (j === i ? n : x)))}
            onFolder={(files) => void pick(files, i)}
            onRemove={() => updateHooks(hooks.filter((_, j) => j !== i))} />
        ))}
        {newEvent !== null && (
          <NewHook event={newEvent} busy={busy === "new"} onEvent={setNewEvent} onFolder={(files) => void pick(files)} onCancel={() => setNewEvent(null)} />
        )}
        {shared(hooks).map(([action, events]) => (
          <div key={action} className="stage-warnings">
            <AlertTriangle size={12} /> Action “{action}” runs for {events.length} events ({events.join(", ")}). Keep one event’s logic in each action folder: split it into separate folders.
          </div>
        ))}
        {newEvent === null && <button className="btn" style={{ marginTop: 12 }} onClick={() => setNewEvent("turnEnd")}><Plus size={14} /> Add a hook</button>}
        <p className="hint">Any files. The folder’s name becomes the action’s id; choosing a folder with the same name replaces it. Removing a hook only unlists it: its folder stays until you save.</p>
        {error && <div className="mp-error">{error}</div>}
      </div>
    </aside>
  );
}
