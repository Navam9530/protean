import { useEffect, useRef, useState } from "react";
import { ChevronDown, Eye, EyeOff } from "lucide-react";
import { askMcpValues, signInStatus, signOut, type SignInStatus } from "../backend";
import { useStore } from "../state/store";
import { mark, ofField } from "../state/issues";
import { withMcpValues } from "../state/values";
import { STORED } from "./KeyValueEditor";
import type { McpEntry } from "../types/family";
import type { Issue } from "../types/issue";
import InfoTip from "../components/InfoTip";
import Issues from "../components/Issues";
import { McpSignInDialog } from "../components/SignInDialog";

const WORDS = { "signed-out": "Not signed in", "signed-in": "Signed in", expired: "The sign-in ended" } as const;

/** Whether the entry sends its own Authorization header: such a server does not sign in. */
export const sendsOwnAuthorization = (mcp: McpEntry) => (mcp.clientHeaders ?? []).some((n) => n.toLowerCase() === "authorization");

/** The sign-in of an http MCP server (OAuth): where it stands, Sign in and Sign out. What a sign-in
 * leaves is kept in the keys folder and never comes here: only its state does. */
export default function SignIn({ draft, agentId, mcp, issues }: { draft: string; agentId: string; mcp: McpEntry; issues: Issue[] }) {
  const [status, setStatus] = useState<SignInStatus | null>(null);
  const [dialog, setDialog] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const materialized = useStore((s) => s.materialized);
  const scope = materialized ? "draft" : "family"; // a saved family has no draft folder until it is edited
  const saved = useStore((s) => s.baseUpdatedAt); // the backend reads the entry as it is saved: ask again after each autosave
  const own = sendsOwnAuthorization(mcp);
  const at = ofField(issues, "oauth");

  useEffect(() => {
    if (own || !mcp.url) { setStatus(null); return; }
    let live = true;
    signInStatus(scope, draft, agentId, mcp.id).then((s) => { if (live) setStatus(s); }).catch(() => { if (live) setStatus(null); });
    return () => { live = false; };
  }, [scope, draft, agentId, mcp.id, mcp.url, own, saved]);

  async function start() {
    setProblem(null);
    try { await useStore.getState().ensureDraft(); setDialog(true); } // the backend reads the entry from the draft on disk
    catch (e) { setProblem((e as Error).message); }
  }
  async function finished(signedIn: boolean) {
    setDialog(false);
    try { setStatus(await signInStatus(scope, draft, agentId, mcp.id)); } catch { /* the next autosave asks again */ }
    if (signedIn) void useStore.getState().refreshIssues(); // a failed save's "needs a sign-in" is out of date now
  }
  async function leave() {
    setProblem(null);
    try { await signOut(scope, draft, agentId, mcp.id); setStatus(await signInStatus(scope, draft, agentId, mcp.id)); }
    catch (e) { setProblem((e as Error).message); }
  }

  const state = status?.state ?? "signed-out";
  return (
    <div className={`field ${mark(at)}`}>
      <label>Sign-in
        <InfoTip text="For a server that asks you to sign in. Protean opens the server's own sign-in page in your browser and keeps the result on this device, in your keys folder; it is never published. Most servers need nothing else." />
      </label>
      {own ? (
        <span className="hint">This server sends its own Authorization header, so it does not use a sign-in.</span>
      ) : (
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
          <span className="tag" style={state === "signed-in" ? { color: "var(--ok)" } : state === "expired" ? { color: "var(--danger)" } : undefined}>{WORDS[state]}</span>
          {state === "signed-in" && status?.scope && <code className="hint">{status.scope}</code>}
          <button className="btn" disabled={!mcp.url} onClick={() => void start()}>{state === "signed-in" ? "Sign in again" : "Sign in"}</button>
          {state === "signed-in" && <button className="btn ghost" onClick={() => void leave()}>Sign out</button>}
        </div>
      )}
      <Issues list={at} />
      {problem && <div className="mp-error">{problem}</div>}
      {dialog && <McpSignInDialog scope="draft" name={draft} agentId={agentId} mcpId={mcp.id} url={mcp.url ?? ""} onClose={(ok) => void finished(ok)} />}
    </div>
  );
}

/** The settings of a sign-in that most servers never need: your own app (client ID and secret), the
 * callback port, the scopes, and where the sign-in server's metadata is. They open by themselves
 * when one is set. A server that sends its own Authorization header has none. */
export function SignInSettings({ draft, agentId, mcp, onChange }: { draft: string; agentId: string; mcp: McpEntry; onChange: (m: McpEntry) => void }) {
  const oauth = mcp.oauth ?? {};
  const scope = useStore((s) => s.materialized) ? "draft" : "family"; // a saved family has no draft folder until it is edited
  const [shown, setShown] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const latest = useRef({ mcp, onChange });
  latest.current = { mcp, onChange }; // what the answer is applied to
  /** The secret is stored, and this editor has not seen it. */
  const keeps = Boolean(mcp.oauthClientSecretStored) && mcp.oauthClientSecretValue === undefined;
  async function toggle() {
    if (shown) return setShown(false);
    if (keeps) { // a stored value is fetched before it is shown
      try { const got = await askMcpValues(scope, draft, agentId, mcp.id); latest.current.onChange(withMcpValues(latest.current.mcp, got)); setProblem(null); }
      catch (e) { setProblem((e as Error).message); return; }
    }
    setShown(true);
  }
  const set = (next: NonNullable<McpEntry["oauth"]>) => onChange({ ...mcp, oauth: next });
  const anySet = Boolean(oauth.clientId || oauth.callbackPort || oauth.scopes || oauth.authServerMetadataUrl);
  const [open, setOpen] = useState(anySet);
  if (sendsOwnAuthorization(mcp)) return null;
  return (
    <details className="adv" open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="sect sub"><span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>Advanced sign-in settings <ChevronDown size={12} className="chev" /></span></summary>

      <div className="field">
        <label>Client ID
          <InfoTip text="Only for a server that does not let clients register themselves: the client ID of an app you created in the server's developer settings. It is saved in family.json; it is not secret." />
        </label>
        <input className="input mono" placeholder="abc123" value={oauth.clientId ?? ""} onChange={(e) => set({ ...oauth, clientId: e.target.value || undefined })} />
      </div>
      {oauth.clientId && (
        <div className="field">
          <label>Client secret
            <InfoTip text="The secret of that app, if it has one. It stays on this device, in your keys folder, and is never published." />
          </label>
          <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <input className={`input mono${keeps ? " stored" : ""}`} type={shown ? "text" : "password"} autoComplete="off" spellCheck={false}
              placeholder={keeps ? STORED : "Leave empty if the app has none"} title={keeps ? STORED : undefined} value={mcp.oauthClientSecretValue ?? ""}
              onChange={(e) => onChange({ ...mcp, oauthClientSecretValue: e.target.value })} />
            <button type="button" className="btn ghost icon" style={{ width: 26, height: 26 }} title={shown ? "Hide value" : "Show value"} onClick={() => void toggle()}>
              {shown ? <EyeOff size={13} /> : <Eye size={13} />}
            </button>
          </div>
          {problem && <p className="issue error">{problem}</p>}
        </div>
      )}

      <div className="field">
        <label>Callback port
          <InfoTip text="Only when the server needs one exact redirect address registered in advance: the port in http://localhost:PORT/callback. Leave empty to let Protean choose. It works with or without your own app." />
        </label>
        <input className="input mono" type="number" min={1024} max={65535} placeholder="8080" value={oauth.callbackPort ?? ""}
          onChange={(e) => set({ ...oauth, callbackPort: e.target.value ? Number(e.target.value) : undefined })} />
      </div>

      <div className="field">
        <label>Scopes
          <InfoTip text="The permissions to ask for, separated by spaces. Leave empty to ask for what the server says it needs." />
        </label>
        <input className="input mono" placeholder="read write" value={oauth.scopes ?? ""} onChange={(e) => set({ ...oauth, scopes: e.target.value || undefined })} />
      </div>

      <div className="field">
        <label>Sign-in server metadata
          <InfoTip text="Only when the usual way of finding the sign-in server does not work, or goes through a proxy: the https address of its metadata document. Leave empty for a normal server." />
        </label>
        <input className="input mono" placeholder="https://auth.example.com/.well-known/openid-configuration" value={oauth.authServerMetadataUrl ?? ""}
          onChange={(e) => set({ ...oauth, authServerMetadataUrl: e.target.value || undefined })} />
      </div>
    </details>
  );
}
