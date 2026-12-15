import { useEffect, useState } from "react";
import { Eye, EyeOff } from "lucide-react";
import type { ChangeKey, Connection, Provider } from "../../backend";
import { PROVIDERS, useModels } from "../../state/models";
import Req from "../../components/Req";
import BackgroundField from "./BackgroundField";

/** Add a key of `provider`, or change one: its label, its key (left empty it stays) and, for OpenAI, the
 * address of an OpenAI-compatible service. A sign-in has only its label and background runs to change. */
export default function KeyDialog({ provider, editing, onClose }: { provider: Provider; editing?: Connection; onClose: () => void }) {
  const add = useModels((m) => m.add);
  const change = useModels((m) => m.change);
  const [label, setLabel] = useState(editing?.label ?? "");
  const [key, setKey] = useState("");
  const [baseUrl, setBaseUrl] = useState(editing?.baseUrl ?? "");
  const [background, setBackground] = useState(editing?.background ?? false);
  const [shown, setShown] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const name = PROVIDERS.find((p) => p.id === provider)?.name ?? provider;
  const signedIn = editing?.type === "oauth";
  const ok = label.trim() !== "" && (editing ? true : key.trim() !== "") && !busy;

  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);

  async function submit() {
    setBusy(true); setFailure(null);
    try {
      if (editing) {
        const body: ChangeKey = {};
        if (label.trim() !== editing.label) body.label = label.trim();
        if (signedIn && background !== (editing.background ?? false)) body.background = background;
        if (!signedIn && key.trim()) body.key = key.trim();
        if (!signedIn && provider === "openai" && baseUrl.trim() !== (editing.baseUrl ?? "")) body.baseUrl = baseUrl.trim() || null;
        if (Object.keys(body).length) await change(editing.id, body);
      } else {
        await add({ provider, label: label.trim(), key: key.trim(), ...(provider === "openai" && baseUrl.trim() ? { baseUrl: baseUrl.trim() } : {}) });
      }
      onClose();
    } catch (e) { setFailure((e as Error).message); setBusy(false); }
  }

  return (
    <div className="overlay" onClick={onClose}>
      <form className="dialog wide-ish" onClick={(e) => e.stopPropagation()} onSubmit={(e) => { e.preventDefault(); if (ok) void submit(); }}>
        <h3>{editing ? `Edit “${editing.label}”` : `Add a key for ${name}`}</h3>
        <div className="field">
          <label>Label <Req /></label>
          <input className="input" autoFocus value={label} placeholder="Work" onChange={(e) => setLabel(e.target.value)} />
          <span className="hint">What you pick it by. Unique among your {name} keys.</span>
        </div>
        {signedIn && <BackgroundField checked={background} onChange={setBackground} />}
        {!signedIn && (
          <div className="field">
            <label>Key {!editing && <Req />}</label>
            <div className="key-input">
              <input className={`input mono${editing ? " stored" : ""}`} type={shown ? "text" : "password"} autoComplete="off" spellCheck={false}
                value={key} placeholder={editing ? "Leave empty to keep the key" : "Paste the key"} title={editing ? "Leave empty to keep the key" : undefined}
                onChange={(e) => setKey(e.target.value)} />
              <button type="button" className="btn ghost icon" title={shown ? "Hide key" : "Show key"} onClick={() => setShown(!shown)}>
                {shown ? <EyeOff size={14} /> : <Eye size={14} />}
              </button>
            </div>
          </div>
        )}
        {!signedIn && provider === "openai" && (
          <div className="field">
            <label>Base URL</label>
            <input className="input mono" value={baseUrl} placeholder="https://api.openai.com/v1" onChange={(e) => setBaseUrl(e.target.value)} />
            <span className="hint">Only for an OpenAI-compatible service such as Groq, OpenRouter or Ollama. Leave empty for OpenAI itself.</span>
          </div>
        )}
        {failure && <div className="mp-error">{failure}</div>}
        <div className="dialog-actions">
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn primary" disabled={!ok}>{editing ? "Save" : "Add key"}</button>
        </div>
      </form>
    </div>
  );
}
