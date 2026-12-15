import { useRef, useState } from "react";
import { Eye, EyeOff, Plus, X } from "lucide-react";
import Issues from "../components/Issues";
import { mark } from "../state/issues";
import type { Issue } from "../types/issue";

/** What a stored value says in its box; the box is narrow, so the same text is the hover too. */
export const STORED = "Stored. Type to replace";

/** Names and their values, one row each. The names go into family.json; the values stay on this
 * device (the keys folder). `values` holds only the values this editor knows: typed, or asked for.
 * A name in `stored` has a value the backend keeps and this editor has not seen: it shows as stored,
 * and typing replaces it. `ask` fetches the values of the whole entry, when the eye is clicked and
 * when a name is focused (a rename must take the value along); what it returns joins `values`, and
 * what was typed meanwhile wins. A name with no value at all is flagged: saving needs every value.
 * `issues` are the backend's complaints about this list: a row they name is flagged, and they are
 * listed below. */
export default function KeyValueEditor({ names, values, stored = [], ask, onChange, namePlaceholder, valuePlaceholder, issues = [] }: {
  names: string[]; values: Record<string, string>; stored?: string[]; ask?: () => Promise<Record<string, string>>;
  onChange: (names: string[], values: Record<string, string>) => void;
  namePlaceholder: string; valuePlaceholder: string; issues?: Issue[];
}) {
  const [shown, setShown] = useState<Set<number>>(new Set());
  const [problem, setProblem] = useState<string | null>(null);
  const latest = useRef({ names, values, onChange });
  latest.current = { names, values, onChange }; // what an answer that comes later is applied to
  const loading = useRef<Promise<boolean> | null>(null);
  /** A value the backend keeps and this editor has not seen. */
  const unseen = (name: string) => stored.includes(name) && !(name in values);

  /** Fetch the stored values into `values`; false when that did not work. */
  function load(): Promise<boolean> {
    if (!ask || !names.some(unseen)) return Promise.resolve(true);
    loading.current ??= ask()
      .then((got) => { const now = latest.current; now.onChange(now.names, { ...got, ...now.values }); setProblem(null); return true; },
        (e: Error) => { setProblem(e.message); return false; })
      .finally(() => { loading.current = null; });
    return loading.current;
  }
  const rename = (i: number, name: string) => {
    const old = names[i];
    const { [old]: value, ...rest } = values;
    // A stored value that was never fetched stays behind: the old name is marked cleared, so it is not taken for the stored one if it comes back.
    onChange(names.map((n, j) => (j === i ? name : n)), { ...rest, ...(unseen(old) ? { [old]: "" } : {}), [name]: value ?? "" });
  };
  const remove = (i: number) => {
    const { [names[i]]: _gone, ...rest } = values;
    onChange(names.filter((_, j) => j !== i), unseen(names[i]) ? { ...rest, [names[i]]: "" } : rest);
    setShown(new Set());
  };
  async function toggle(i: number) {
    if (shown.has(i)) { setShown((s) => { const n = new Set(s); n.delete(i); return n; }); return; }
    if (unseen(names[i]) && !(await load())) return; // a stored value is fetched before it is shown
    setShown((s) => new Set(s).add(i));
  }

  return (
    <div className="kv">
      {names.map((name, i) => {
        const value = values[name] ?? "";
        const keeps = unseen(name);
        const missing = Boolean(name) && !(name in values ? value : keeps);
        return (
          <div className="kv-row" key={i}>
            <input className="input mono" placeholder={namePlaceholder} value={name} onFocus={() => void load()} onChange={(e) => rename(i, e.target.value)} />
            <input className={`input mono ${mark(issues.filter((x) => x.name === name)) || (missing ? "todo" : "")}${keeps ? " stored" : ""}`} type={shown.has(i) ? "text" : "password"} autoComplete="off" spellCheck={false}
              placeholder={keeps ? STORED : valuePlaceholder} title={keeps ? STORED : undefined} value={value} onChange={(e) => onChange(names, { ...values, [name]: e.target.value })} />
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
      <div><button type="button" className="btn ghost" disabled={names.includes("")} onClick={() => onChange([...names, ""], values)}><Plus size={13} /> Add</button></div>
    </div>
  );
}
