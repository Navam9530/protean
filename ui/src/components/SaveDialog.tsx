import { useEffect, useState } from "react";
import { AlertTriangle, X } from "lucide-react";
import { stream } from "../api";
import type { Bump } from "../backend";
import { sentence, where } from "../state/issues";
import { useStore } from "../state/store";
import type { Issue } from "../types/issue";
import { StageList, useRun } from "./Progress";

interface Saved { name: string; familyVersion: string; bumped: boolean; changed: boolean }

/** Saves the draft as a family, showing the backend's checks as they run. */
/** `onClose` says whether it saved, and, when a problem was clicked, which one (the screen then goes to it). */
export default function SaveDialog({ name, editing, onClose }: { name: string; editing: boolean; onClose: (saved: boolean, issue?: Issue) => void }) {
  const flush = useStore((s) => s.flush);
  const draft = useStore((s) => s.draft);
  const showIssues = useStore((s) => s.showIssues);
  const { run, go } = useRun();
  const [bump, setBump] = useState<Bump>("patch");
  const [started, setStarted] = useState(!editing); // a first save has nothing to choose
  const [result, setResult] = useState<Saved | null>(null);

  useEffect(() => {
    if (!started) return;
    void (async () => {
      const sent = await flush(); // the stream checks what is on disk
      if (!sent) return void go(() => Promise.reject(new Error("Your latest changes could not be saved, so nothing was checked.")));
      const saved = await go((on) => stream<Saved>(`/drafts/${name}/save`, { bump }, on));
      if (saved) setResult(saved);
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [started]);

  const finished = result !== null || (!run.running && run.error !== null);
  /** Close the dialog; what a save found stays marked (until the next edit), and `issue` is where to go. */
  const close = (saved: boolean, issue?: Issue) => { if (!saved) showIssues(run.issues); onClose(saved, issue); };
  return (
    <div className="overlay">
      <div className="dialog wide-ish" role="dialog">
        <h3>{result ? "Saved" : "Save family"}</h3>
        {!started ? (
          <>
            <p>This family was saved before. If you changed anything, its version goes up.</p>
            <div className="seg" style={{ marginBottom: 20 }}>
              {(["patch", "minor", "major"] as const).map((b) => (
                <button key={b} className={bump === b ? "on" : ""} onClick={() => setBump(b)}>{b}</button>
              ))}
            </div>
            <div className="dialog-actions">
              <button className="btn" onClick={() => onClose(false)}>Cancel</button>
              <button className="btn primary" onClick={() => setStarted(true)}>Save</button>
            </div>
          </>
        ) : (
          <>
            <StageList run={run} />
            {run.issues.length > 0 && (
              <ul className="save-issues">
                {run.issues.map((i, k) => (
                  <li key={k} className={i.severity}>
                    <button title="Show where" onClick={() => close(false, i)}>
                      {i.severity === "error" ? <X size={13} /> : <AlertTriangle size={13} />}
                      <span><span className="where">{where(i, draft)}</span><br /><span className="what">{sentence(i.message)}</span></span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {result && (
              <p className="save-result">
                {!result.changed ? `Nothing changed, so version ${result.familyVersion} stays as it is.`
                  : `Saved as version ${result.familyVersion}.`}
              </p>
            )}
            {run.error && <p className="hint">{run.issues.length > 0 ? "Click a problem to go to it. Your draft is untouched." : "Your draft is untouched. Fix the problem and save again."}</p>}
            <div className="dialog-actions">
              <button className="btn primary" disabled={!finished} onClick={() => close(result !== null)}>
                {result ? "Done" : "Close"}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
