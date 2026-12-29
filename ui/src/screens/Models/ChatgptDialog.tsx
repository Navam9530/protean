import { useState } from "react";
import { chatgptSignIn, pasteChatgpt, type Connection, type SignInAddress } from "../../backend";
import { useModels } from "../../state/models";
import SignInDialog from "../../components/SignInDialog";
import { useEscape } from "../../state/useEscape";

/** What the person says before the browser opens: what to call the sign-in. */
function Form({ onSubmit, onClose }: { onSubmit: (label: string) => void; onClose: () => void }) {
  const [label, setLabel] = useState("");
  useEscape(onClose);
  return (
    <div className="overlay" onClick={onClose}>
      <form className="dialog wide-ish" onClick={(e) => e.stopPropagation()} onSubmit={(e) => { e.preventDefault(); onSubmit(label.trim()); }}>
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
        <div className="dialog-actions">
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn primary">Continue</button>
        </div>
      </form>
    </div>
  );
}

/** Continue with ChatGPT (OpenAI's wording for the button that starts a sign-in): the form, then the
 * sign-in itself. Signing in `again` a connection keeps its label, so it goes straight to the browser.
 * What the sign-in saved is put in the list as soon as it is done. */
export default function ChatgptDialog({ again, onClose }: { again?: Connection; onClose: () => void }) {
  const put = useModels((m) => m.put);
  const [label, setLabel] = useState<string | null>(again ? "" : null); // null until the form is filled in
  if (label === null) return <Form onSubmit={setLabel} onClose={onClose} />;
  return (
    <SignInDialog<SignInAddress, Connection>
      title={again ? `Sign in again as “${again.label}”` : "Continue with ChatGPT"}
      contacting="Getting ready…"
      by="ChatGPT"
      start={(onEvent, signal) =>
        chatgptSignIn(again ? { connectionId: again.id } : label ? { label } : {}, onEvent, signal)
          .then((made) => { put(made); return made; })}
      paste={pasteChatgpt}
      intro={() => <>Open ChatGPT’s sign-in page, choose your account and allow Protean to use your plan.{again?.email ? <> Sign in as <b>{again.email}</b>.</> : null}</>}
      success={(made) => `Signed in${made.email ? ` as ${made.email}` : ""}.`}
      onClose={() => onClose()}
    />
  );
}
