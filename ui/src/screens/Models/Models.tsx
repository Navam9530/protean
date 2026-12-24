import { useEffect, useState } from "react";
import { Eye, EyeOff, LogOut, Pencil, Plus, Star, Trash2, X } from "lucide-react";
import { askKey, getConnectionUsage, type ChangeKey, type Connection, type Effort, type Provider, type Usage } from "../../backend";
import { PROVIDERS, useModels } from "../../state/models";
import { useConfiguration } from "../../state/configuration";
import InfoTip from "../../components/InfoTip";
import ConfirmDialog from "../../components/ConfirmDialog";
import KeyDialog from "./KeyDialog";
import ChatgptDialog from "./ChatgptDialog";

const EFFORTS: Effort[] = ["low", "medium", "high", "xhigh", "max"];

const hostOf = (url: string) => { try { return new URL(url).host; } catch { return url; } };

/** What the person is told when OpenAI could not be asked to end a sign-in (it is dropped here all the same). */
const UNCONFIRMED = "OpenAI did not confirm that the sign-in ended. You can disconnect Protean in ChatGPT, under Settings → Security and login → Login connections.";

/** One key or sign-in. The key is asked for when the eye is clicked and forgotten when it is hidden:
 * the list never holds it. A sign-in says whether it still works, can be signed out (the account stays, so
 * signing in again makes no new client) and be done again. */
function Row({ c, onEdit, onAgain, onSignOut, onDelete, onChangeDefault }: {
  c: Connection; onEdit: () => void; onAgain: () => void; onSignOut: () => void; onDelete: () => void;
  onChangeDefault: (patch: ChangeKey) => void;
}) {
  const [key, setKey] = useState<string | null>(null); // the key, while it is shown
  const [problem, setProblem] = useState<string | null>(null);
  const catalogue = useConfiguration((s) => s.catalogue);
  useEffect(() => { void useConfiguration.getState().loadCatalogue(); }, []);
  const models = catalogue?.[c.provider] ?? [];
  async function toggle() {
    if (key !== null) { setKey(null); return; }
    try { setKey(await askKey(c.id)); setProblem(null); } catch (e) { setProblem((e as Error).message); }
  }
  return (
    <div className="conn">
      <div className="conn-main">
        <span className="conn-label">{c.label}</span>
        {c.default && <span className="tag ok" title="The model an agent uses when it has none of its own"><Star size={11} /> Default</span>}
        {c.type === "oauth"
          ? <span className={`tag ${c.signedOut ? "" : c.ended ? "bad" : "ok"}`}>{c.signedOut ? "Signed out" : c.ended ? "Sign-in ended" : "Signed in"}</span>
          : <span className="tag">API key</span>}
        {c.type === "oauth" && c.background && <span className="tag" title="Runs in the background may use this plan">Background runs</span>}
        {c.baseUrl && <span className="tag" title={c.baseUrl}>{hostOf(c.baseUrl)}</span>}
        {c.email && <span className="hint">{c.email}</span>}
      </div>
      <div className="conn-actions">
        {!c.default && (
          <button className="btn ghost" onClick={() => onChangeDefault({ default: true })}>
            Make default
          </button>
        )}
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
      {c.modelDeprecated && <div className="kv-missing">The default model “{c.defaultModel}” is deprecated: choose another.</div>}
      {c.ended && !c.signedOut && <div className="issue error">OpenAI would not renew this sign-in. Sign in again to use it.</div>}
      {key !== null && <code className="conn-key">{key}</code>}
      {problem && <div className="issue error">{problem}</div>}
      {c.default && <DefaultModel key={`${c.defaultModel}/${c.defaultEffort}`} c={c} models={models} onSave={onChangeDefault} />}
    </div>
  );
}

/** The default connection's model and effort: typed freely, sent only when saved. */
function DefaultModel({ c, models, onSave }: { c: Connection; models: string[]; onSave: (patch: ChangeKey) => void }) {
  const [model, setModel] = useState(c.defaultModel ?? "");
  const [effort, setEffort] = useState<Effort | "">(c.defaultEffort ?? "");
  const changed = model.trim() !== (c.defaultModel ?? "") || effort !== (c.defaultEffort ?? "");
  return (
    <form className="conn-key" style={{ display: "flex", gap: 10, alignItems: "flex-end", userSelect: "auto" }}
      onSubmit={(e) => { e.preventDefault(); if (changed && model.trim()) onSave({ defaultModel: model.trim(), defaultEffort: effort || null }); }}>
      <div className="field" style={{ margin: 0, flex: 1 }}>
        <label>Default model <InfoTip text="What an agent uses when it has no model of its own." /></label>
        <input className="input mono" list={`default-models-${c.id}`} value={model} placeholder="model name" onChange={(e) => setModel(e.target.value)} />
        <datalist id={`default-models-${c.id}`}>{models.map((id) => <option key={id} value={id} />)}</datalist>
      </div>
      <div className="field" style={{ margin: 0 }}>
        <label>Default effort</label>
        <select className="select" value={effort} onChange={(e) => setEffort(e.target.value as Effort | "")}>
          <option value="">medium (default)</option>
          {EFFORTS.map((x) => <option key={x} value={x}>{x}</option>)}
        </select>
      </div>
      <button className="btn primary" type="submit" disabled={!changed || !model.trim()}>Save</button>
    </form>
  );
}

/** The keys of the model providers. An agent will pick one of them, and its author types the model name,
 * so the same key serves every model of its provider. */
export default function Models() {
  const { connections, loaded, error, load, remove, signOut, change } = useModels();
  const [dialog, setDialog] = useState<{ provider: Provider; editing?: Connection } | null>(null);
  const [chatgpt, setChatgpt] = useState<{ again?: Connection } | null>(null); // signing in with ChatGPT (again: one that is signed in again)
  const [toDelete, setToDelete] = useState<Connection | null>(null);
  const [usage, setUsage] = useState<Usage | null>(null); // where the connection being deleted is used, once asked
  const [problem, setProblem] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null); // told, not an error: it is done, but OpenAI was not asked successfully
  useEffect(() => { void load(); }, [load]);

  function askDelete(c: Connection) {
    setToDelete(c); setUsage(null);
    void getConnectionUsage(c.id).then(setUsage, () => undefined);
  }
  const usageCount = (u: Usage | null) => Object.values(u?.direct ?? {}).reduce((a, b) => a + b, 0) + Object.values(u?.viaDefault ?? {}).reduce((a, b) => a + b, 0);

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
                : mine.map((c) => (
                    <Row key={c.id} c={c} onEdit={() => setDialog({ provider: p.id, editing: c })} onAgain={() => setChatgpt({ again: c })} onSignOut={() => signedOut(c)} onDelete={() => askDelete(c)}
                      onChangeDefault={(patch) => { setProblem(null); void change(c.id, patch).catch((e: Error) => setProblem(e.message)); }} />
                  ))}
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
          {usage && usageCount(usage) > 0 && (
            <p className="hint" style={{ color: "#e6c58a" }}>
              {Object.keys({ ...usage.direct, ...usage.viaDefault }).length} famil{Object.keys({ ...usage.direct, ...usage.viaDefault }).length === 1 ? "y" : "ies"} use{" "}
              it (including through the default model): {usageCount(usage)} agent{usageCount(usage) === 1 ? "" : "s"} in total.
            </p>
          )}
        </ConfirmDialog>
      )}
    </div>
  );
}
