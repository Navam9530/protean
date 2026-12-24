import { useEffect, useState } from "react";
import { Eye, EyeOff, Plus, X } from "lucide-react";
import Issues from "../components/Issues";
import { useStore } from "../state/store";
import type { Origin } from "../types/family";
import { mark } from "../state/issues";
import type { Issue } from "../types/issue";

/** What a stored value says in its box; the box is narrow, so the same text is the hover too. */
export const STORED = "Stored. Type to replace";

/** A name's box. One with a stored value the editor has not seen is renamed when it is left, not at
 * every key: the backend moves the value once, from the old name to the new. */
function NameInput({ name, deferred, taken, placeholder, onRename }: {
  name: string; deferred: boolean; taken: (n: string) => boolean; placeholder: string; onRename: (n: string) => void;
}) {
  const [text, setText] = useState(name);
  useEffect(() => setText(name), [name]);
  return (
    <input className="input mono" placeholder={placeholder} value={deferred ? text : name}
      onChange={(e) => (deferred ? setText(e.target.value) : onRename(e.target.value))}
      onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); }}
      onBlur={() => {
        if (!deferred || text === name) return;
        if (!text.trim() || taken(text)) setText(name);
        else onRename(text);
      }} />
  );
}

/** Names and their values, one row each. The names go into family.json; the values stay on this
 * device (the keys folder). `values` holds only the values this editor knows: typed, or asked for.
 * A name in `stored` has a value the backend keeps and this editor has not seen: it shows as stored,
 * typing replaces it, and renaming the name takes it along (`origin` tells the autosave which name
 * became which). `ask` fetches one value, when its eye is clicked: it is only shown, and forgotten
 * when hidden. Looking is not an edit, so it never joins `values`. A name with no value at all is flagged:
 * saving needs every value. `issues` are the backend's complaints about this list: a row they name is
 * flagged, and they are listed below. */
export default function KeyValueEditor({ names, values, stored = [], origin = {}, ask, onChange, namePlaceholder, valuePlaceholder, issues = [] }: {
  names: string[]; values: Record<string, string>; stored?: string[]; origin?: Origin; ask?: (name: string) => Promise<string | null>;
  onChange: (names: string[], values: Record<string, string>, stored: string[], origin: Origin) => void;
  namePlaceholder: string; valuePlaceholder: string; issues?: Issue[];
}) {
  const [shown, setShown] = useState<Set<number>>(new Set());
  const [revealed, setRevealed] = useState<Record<string, string>>({}); // stored values on show, by name
  const [problem, setProblem] = useState<string | null>(null);
  /** A value the backend keeps and this editor has not seen. */
  const unseen = (name: string) => stored.includes(name) && !(name in values);
  const hideAll = () => { setShown(new Set()); setRevealed({}); };

  const rename = (i: number, name: string) => {
    const old = names[i];
    if (old in revealed) hideAll(); // it was shown under the old name
    const next = { ...values };
    const held = next[old];
    delete next[old];
    if (held !== undefined) next[name] = held;
    else if (unseen(old)) delete next[name]; // the stored value moves to the new name
    else next[name] = ""; // nothing to take along: whatever is kept under the new name is not this row's
    const kept = stored.filter((n) => n !== old && n !== name);
    const was = { ...origin };
    const id = was[old] ?? (old || crypto.randomUUID());
    delete was[old];
    was[name] = id;
    onChange(names.map((n, j) => (j === i ? name : n)), next, stored.includes(old) ? [...kept, name] : kept, was);
  };
  const remove = (i: number) => {
    const { [names[i]]: _gone, ...rest } = values;
    const { [names[i]]: _was, ...was } = origin;
    onChange(names.filter((_, j) => j !== i), unseen(names[i]) ? { ...rest, [names[i]]: "" } : rest, stored, was);
    hideAll();
  };
  async function toggle(i: number) {
    const name = names[i];
    if (shown.has(i)) {
      setShown((s) => { const n = new Set(s); n.delete(i); return n; });
      setRevealed(({ [name]: _gone, ...rest }) => rest);
      return;
    }
    if (ask && unseen(name)) { // a stored value is fetched before it is shown
      try {
        await useStore.getState().flush(); // the backend must have the names and ids as they are here
        const got = await ask(name);
        if (got !== null) setRevealed((r) => ({ ...r, [name]: got }));
        setProblem(null);
      } catch (e) { setProblem((e as Error).message); return; }
    }
    setShown((s) => new Set(s).add(i));
  }

  return (
    <div className="kv">
      {names.map((name, i) => {
        const value = values[name] ?? revealed[name] ?? "";
        const keeps = unseen(name);
        const missing = Boolean(name) && !(name in values ? value : keeps);
        return (
          <div className="kv-row" key={i}>
            <NameInput name={name} deferred={keeps} taken={(n) => names.includes(n)} placeholder={namePlaceholder} onRename={(n) => rename(i, n)} />
            <input className={`input mono ${mark(issues.filter((x) => x.name === name)) || (missing ? "todo" : "")}${keeps && !(name in revealed) ? " stored" : ""}`} type={shown.has(i) ? "text" : "password"} autoComplete="off" spellCheck={false}
              placeholder={keeps ? STORED : valuePlaceholder} title={keeps ? STORED : undefined} value={value} onChange={(e) => onChange(names, { ...values, [name]: e.target.value }, stored, origin)} />
            <button type="button" className="btn ghost icon" title={shown.has(i) ? "Hide value" : "Show value"} onClick={() => void toggle(i)}>
              {shown.has(i) ? <EyeOff size={13} /> : <Eye size={13} />}
            </button>
            <button type="button" className="btn ghost icon" title="Remove" onClick={() => remove(i)}><X size={13} /></button>
          </div>
        );
      })}
      <Issues list={issues} />
      {problem && <p className="issue error">{problem}</p>}
      {issues.length === 0 && names.some((n) => n && !(n in values ? values[n] : stored.includes(n))) && <p className="kv-missing">A value is missing. Every name needs one before the family can be saved; remove the names you don’t need.</p>}
      <div><button type="button" className="btn ghost" disabled={names.includes("")} onClick={() => onChange([...names, ""], values, stored, origin)}><Plus size={13} /> Add</button></div>
    </div>
  );
}
