import { useState } from "react";

/** Eye buttons: what is on show, by `key`. A value the backend keeps is asked for when its eye is
 * clicked (`ask`), held only here, and forgotten when it is hidden. Looking is not an edit. */
export function useReveal() {
  const [shown, setShown] = useState<Set<string>>(new Set());
  const [values, setValues] = useState<Record<string, string>>({});
  const [problem, setProblem] = useState<string | null>(null);

  async function toggle(key: string, ask?: () => Promise<string | null>) {
    if (shown.has(key)) {
      setShown((s) => { const n = new Set(s); n.delete(key); return n; });
      setValues(({ [key]: _gone, ...rest }) => rest);
      return;
    }
    if (ask) {
      try {
        const got = await ask();
        if (got !== null) setValues((v) => ({ ...v, [key]: got }));
        setProblem(null);
      } catch (e) { setProblem((e as Error).message); return; }
    }
    setShown((s) => new Set(s).add(key));
  }
  const hideAll = () => { setShown(new Set()); setValues({}); };
  return { shown, values, problem, toggle, hideAll };
}
