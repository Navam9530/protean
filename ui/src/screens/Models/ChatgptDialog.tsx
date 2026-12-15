import { useEffect, useState } from "react";
import { chatgptSignIn, pasteChatgpt, type Connection, type SignInAddress } from "../../backend";
import { useModels } from "../../state/models";
import SignInDialog from "../../components/SignInDialog";
import BackgroundField from "./BackgroundField";

/** What the person says before the browser opens: what to call the sign-in, and whether runs in the
 * background may use the plan. */
function Form({ onSubmit, onClose }: { onSubmit: (label: string, background: boolean) => void; onClose: () => void }) {
  const [label, setLabel] = useState("");
  const [background, setBackground] = useState(false);
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  return (
    <div className="overlay" onClick={onClose}>
      <form className="dialog wide-ish" onClick={(e) => e.stopPropagation()} onSubmit={(e) => { e.preventDefault(); onSubmit(label.trim(), background); }}>
        <h3>Continue with ChatGPT</h3>
        <p>Use your ChatGPT plan for OpenAI models. You sign in on ChatGPT’s own page, and Protean keeps the result on this device.</p>
        <p className="hint" style={{ marginTop: -12 }}>
          It needs a ChatGPT plan that OpenAI allows for this (<a href="https://help.openai.com/en/articles/20001542" target="_blank" rel="noopener noreferrer">which plans</a>). Without one, add an OpenAI API key instead.
        </p>
        <div className="field">
          <label>Label</label>
          <input className="input" autoFocus value={label} placeholder="ChatGPT (your email)" onChange={(e) => setLabel(e.target.value)} />
          <span className="hint">What you pick it by. Leave empty to use the account’s email. Unique among your OpenAI keys.</span>
        </div>
        <BackgroundField checked={background} onChange={setBackground} />
        <div className="dialog-actions">
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn primary">Continue</button>
        </div>
      </form>
    </div>
  );
}

/** Continue with ChatGPT (OpenAI's wording for the button that starts a sign-in): the form, then the
 * sign-in itself. Signing in `again` a connection keeps its label and its choice about background runs
 * (the edit dialog changes those), so it goes straight to the browser. What the sign-in saved is put in
 * the list as soon as it is done. */
export default function ChatgptDialog({ again, onClose }: { again?: Connection; onClose: () => void }) {
  const put = useModels((m) => m.put);
  const [chosen, setChosen] = useState<{ label: string; background: boolean } | null>(again ? { label: "", background: again.background ?? false } : null);
  if (!chosen) return <Form onSubmit={(label, background) => setChosen({ label, background })} onClose={onClose} />;
  return (
    <SignInDialog<SignInAddress, Connection>
      title={again ? `Sign in again as “${again.label}”` : "Continue with ChatGPT"}
      contacting="Getting ready…"
      by="ChatGPT"
      start={(onEvent, signal) =>
        chatgptSignIn({ background: chosen.background, ...(again ? { connectionId: again.id } : chosen.label ? { label: chosen.label } : {}) }, onEvent, signal)
          .then((made) => { put(made); return made; })}
      paste={pasteChatgpt}
      intro={() => <>Open ChatGPT’s sign-in page, choose your account and allow Protean to use your plan.{again?.email ? <> Sign in as <b>{again.email}</b>.</> : null}</>}
      success={(made) => `Signed in${made.email ? ` as ${made.email}` : ""}.`}
      onClose={() => onClose()}
    />
  );
}
