import { useEffect, useState } from "react";
import { Eye, EyeOff, LogOut, Pencil, Plus, Trash2, X } from "lucide-react";
import { askKey, type Connection, type Provider } from "../../backend";
import { PROVIDERS, useModels } from "../../state/models";
import ConfirmDialog from "../../components/ConfirmDialog";
import KeyDialog from "./KeyDialog";
import ChatgptDialog from "./ChatgptDialog";

const hostOf = (url: string) => { try { return new URL(url).host; } catch { return url; } };

/** What the person is told when OpenAI could not be asked to end a sign-in (it is dropped here all the same). */
const UNCONFIRMED = "OpenAI did not confirm that the sign-in ended. You can disconnect Protean in ChatGPT, under Settings → Security and login → Login connections.";

/** One key or sign-in. The key is asked for when the eye is clicked and forgotten when it is hidden:
 * the list never holds it. A sign-in says whether it still works, can be signed out (the account stays, so
 * signing in again makes no new client) and be done again. */
function Row({ c, onEdit, onAgain, onSignOut, onDelete }: { c: Connection; onEdit: () => void; onAgain: () => void; onSignOut: () => void; onDelete: () => void }) {
  const [key, setKey] = useState<string | null>(null); // the key, while it is shown
  const [problem, setProblem] = useState<string | null>(null);
  async function toggle() {
    if (key !== null) { setKey(null); return; }
    try { setKey(await askKey(c.id)); setProblem(null); } catch (e) { setProblem((e as Error).message); }
  }
  return (
    <div className="conn">
      <div className="conn-main">
        <span className="conn-label">{c.label}</span>
        {c.type === "oauth"
          ? <span className={`tag ${c.signedOut ? "" : c.ended ? "bad" : "ok"}`}>{c.signedOut ? "Signed out" : c.ended ? "Sign-in ended" : "Signed in"}</span>
          : <span className="tag">API key</span>}
        {c.type === "oauth" && c.background && <span className="tag" title="Runs in the background may use this plan">Background runs</span>}
        {c.baseUrl && <span className="tag" title={c.baseUrl}>{hostOf(c.baseUrl)}</span>}
        {c.email && <span className="hint">{c.email}</span>}
      </div>
      <div className="conn-actions">
        {c.type === "oauth" && <button className={`btn ${c.ended ? "primary" : "ghost"}`} onClick={onAgain}>Sign in again</button>}
        {c.type === "oauth" && !c.ended && <button className="btn ghost icon" title="Sign out" onClick={onSignOut}><LogOut size={14} /></button>}
        {c.type === "apiKey" && (
          <button className="btn ghost icon" title={key !== null ? "Hide key" : "Show key"} onClick={() => void toggle()}>
            {key !== null ? <EyeOff size={14} /> : <Eye size={14} />}
          </button>
        )}
        <button className="btn ghost icon" title="Edit" onClick={onEdit}><Pencil size={14} /></button>
        <button className="btn ghost icon" title="Delete" onClick={onDelete}><Trash2 size={14} /></button>
      </div>
      {c.ended && !c.signedOut && <div className="issue error">OpenAI would not renew this sign-in. Sign in again to use it.</div>}
      {key !== null && <code className="conn-key">{key}</code>}
      {problem && <div className="issue error">{problem}</div>}
    </div>
  );
}

/** The keys of the model providers. An agent will pick one of them, and its author types the model name,
 * so the same key serves every model of its provider. */
export default function Models() {
  const { connections, loaded, error, load, remove, signOut } = useModels();
  const [dialog, setDialog] = useState<{ provider: Provider; editing?: Connection } | null>(null);
  const [chatgpt, setChatgpt] = useState<{ again?: Connection } | null>(null); // signing in with ChatGPT (again: one that is signed in again)
  const [toDelete, setToDelete] = useState<Connection | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null); // told, not an error: it is done, but OpenAI was not asked successfully
  useEffect(() => { void load(); }, [load]);

  function signedOut(c: Connection) {
    setProblem(null); setNotice(null);
    signOut(c.id)
      .then((confirmed) => { if (!confirmed) setNotice(`Signed out of “${c.label}” here. ${UNCONFIRMED}`); })
      .catch((e: Error) => setProblem(e.message));
  }

  return (
    <div className="page">
      <div className="models">
        <div className="page-head">
          <div>
            <h1>Models</h1>
            <p className="sub">The keys and sign-ins of the model providers. They stay on this device. An agent picks one of them, and you type the model’s name.</p>
          </div>
        </div>
        {(error || problem) && <div className="mp-error">{problem ?? error}</div>}
        {notice && (
          <div className="mp-warn">
            <span style={{ flex: 1 }}>{notice}</span>
            <button className="btn ghost icon" title="Dismiss" style={{ width: 22, height: 22 }} onClick={() => setNotice(null)}><X size={12} /></button>
          </div>
        )}
        {loaded && PROVIDERS.map((p) => {
          const mine = connections.filter((c) => c.provider === p.id);
          return (
            <section className="prov" key={p.id}>
              <div className="prov-head">
                <h2>{p.name}</h2>
                <div className="prov-actions">
                  {p.id === "openai" && <button className="btn" onClick={() => setChatgpt({})}>Continue with ChatGPT</button>}
                  <button className="btn" onClick={() => setDialog({ provider: p.id })}><Plus size={14} /> Add key</button>
                </div>
              </div>
              {mine.length === 0
                ? <div className="prov-empty">No keys yet.</div>
                : mine.map((c) => <Row key={c.id} c={c} onEdit={() => setDialog({ provider: p.id, editing: c })} onAgain={() => setChatgpt({ again: c })} onSignOut={() => signedOut(c)} onDelete={() => setToDelete(c)} />)}
            </section>
          );
        })}
      </div>
      {dialog && <KeyDialog provider={dialog.provider} editing={dialog.editing} onClose={() => setDialog(null)} />}
      {chatgpt && <ChatgptDialog again={chatgpt.again} onClose={() => setChatgpt(null)} />}
      {toDelete && (
        <ConfirmDialog title={`Delete “${toDelete.label}”?`} confirmLabel="Delete key" onCancel={() => setToDelete(null)}
          onConfirm={() => {
            const c = toDelete; setToDelete(null); setProblem(null); setNotice(null);
            remove(c.id)
              .then((confirmed) => { if (!confirmed) setNotice(`Removed “${c.label}” here. ${UNCONFIRMED}`); })
              .catch((e: Error) => setProblem(e.message));
          }}>
          {toDelete.type === "oauth"
            ? "This asks OpenAI to end the sign-in, and forgets the account on this device: signing in again adds another Protean to your ChatGPT connected apps. To keep the account, sign out instead. Agents that use it will be told it is gone when they run."
            : "This removes the key from this device. Agents that use it will be told it is gone when they run. It does not revoke the key at the provider."}
        </ConfirmDialog>
      )}
    </div>
  );
}
