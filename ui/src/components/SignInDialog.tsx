import { useEffect, useState } from "react";
import { Check, ExternalLink, Loader2 } from "lucide-react";
import { ApiError } from "../api";
import { pasteSignIn, signIn, type SignedIn, type SignInScope, type SignInStep } from "../backend";

/** Whether a browser may be sent to the address: https, or plain http on this machine. The backend
 * checks the same; an address that is anything else (javascript:, data:, file:) is never opened. */
export function safeAddress(url: string): boolean {
  try {
    const u = new URL(url);
    return u.protocol === "https:" || (u.protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(u.hostname));
  } catch {
    return false;
  }
}

const hostOf = (url?: string) => { try { return url ? new URL(url).host : ""; } catch { return url ?? ""; } };

/* The steps of a sign-in are listed in src/protean/runtime/signin.py. This dialog is the UI's part:
 * step 1 (opening the stream), step 9 (the `url` event arrives), step 10 (the click that opens the
 * browser), and step 17 (`done`). Everything between is the backend and the browser. */

/** Signing in to one MCP server. The sign-in is a stream the backend holds open: closing this
 * dialog ends it. The person opens the server's own page with the button (a browser opens a window
 * only for a click), signs in there, and the browser comes back to Protean by itself. */
export default function SignInDialog({ scope, name, agentId, mcpId, url, onClose }: {
  scope: SignInScope; name: string; agentId: string; mcpId: string; url: string; onClose: (signedIn: boolean) => void;
}) {
  const [step, setStep] = useState<SignInStep | null>(null);
  const [done, setDone] = useState<SignedIn | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [again, setAgain] = useState(0);
  const [pasted, setPasted] = useState("");
  const [pasteProblem, setPasteProblem] = useState<string | null>(null);

  useEffect(() => {
    const control = new AbortController();
    setStep(null); setDone(null); setFailed(null); setPasteProblem(null);
    // Step 1 (POST .../sign-in); setStep is step 9; .then(setDone) is step 17
    signIn(scope, name, agentId, mcpId, (event, data) => { if (event === "url") setStep(data as SignInStep); }, control.signal)
      .then(setDone)
      .catch((e: ApiError) => { if (e.code !== "aborted") setFailed(e.message); });
    return () => control.abort(); // closing the dialog ends the sign-in on the backend
  }, [scope, name, agentId, mcpId, again]);

  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(done !== null); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose, done]);

  async function send() {
    setPasteProblem(null);
    try { await pasteSignIn(scope, name, agentId, mcpId, pasted.trim()); setPasted(""); }
    catch (e) { setPasteProblem((e as Error).message); }
  }

  const safe = step ? safeAddress(step.authorizationUrl) : true;
  return (
    <div className="overlay" onClick={() => onClose(done !== null)}>
      <div className="dialog wide" role="dialog" onClick={(e) => e.stopPropagation()}>
        <h3>Sign in to {mcpId}</h3>
        {failed ? (
          <>
            <div className="mp-error">{failed}</div>
            <div className="dialog-actions">
              <button className="btn" onClick={() => onClose(false)}>Close</button>
              <button className="btn primary" onClick={() => setAgain(again + 1)}>Try again</button>
            </div>
          </>
        ) : done ? (
          <>
            <p style={{ display: "flex", alignItems: "center", gap: 8, color: "var(--ok)" }}><Check size={16} />
              {done.state === "signed-in" ? `Signed in. The server lists ${done.tools} tool${done.tools === 1 ? "" : "s"}.` : `This server did not ask for a sign-in (${done.tools} tool${done.tools === 1 ? "" : "s"}).`}
            </p>
            <div className="dialog-actions"><button className="btn primary" autoFocus onClick={() => onClose(true)}>Close</button></div>
          </>
        ) : !step ? (
          <>
            <p style={{ display: "flex", alignItems: "center", gap: 8 }}><Loader2 size={15} className="spin" /> Contacting {hostOf(url)}…</p>
            <div className="dialog-actions"><button className="btn" onClick={() => onClose(false)}>Cancel</button></div>
          </>
        ) : !safe ? (
          <>
            <div className="mp-error">The server gave a sign-in address that Protean will not open ({hostOf(step.authorizationUrl) || "not a web address"}).</div>
            <div className="dialog-actions"><button className="btn" onClick={() => onClose(false)}>Close</button></div>
          </>
        ) : (
          <>
            <p style={{ marginBottom: 12 }}>
              <b>{hostOf(url)}</b> asks you to sign in on <b>{step.server}</b>
              {step.scope ? <>, with these permissions: <code>{step.scope}</code></> : <>, with the permissions the server gives by default</>}.
            </p>
            <div style={{ marginBottom: 12 }}>
              {/* Step 10: a browser opens a window only for a click */}
              <button className="btn primary" autoFocus onClick={() => window.open(step.authorizationUrl, "_blank", "noopener,noreferrer")}>
                <ExternalLink size={14} /> Open the sign-in page
              </button>
            </div>
            <p style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 12 }}><Loader2 size={14} className="spin" /> Waiting for you to finish in the browser…</p>
            <details>
              <summary className="hint" style={{ cursor: "pointer" }}>The browser says it cannot connect?</summary>
              <p className="hint" style={{ margin: "8px 0" }}>
                That happens when Protean runs on another machine. Copy the address the browser ended at (it starts with <code>{step.redirectUri.split("?")[0]}</code>) and paste it here.
              </p>
              <div style={{ display: "flex", gap: 8 }}>
                <input className="input mono" placeholder={`${step.redirectUri}?code=…`} value={pasted} onChange={(e) => setPasted(e.target.value)} />
                <button className="btn" disabled={!pasted.trim()} onClick={() => void send()}>Send</button>
              </div>
              {pasteProblem && <p className="issue error">{pasteProblem}</p>}
            </details>
            <div className="dialog-actions" style={{ marginTop: 16 }}><button className="btn" onClick={() => onClose(false)}>Cancel</button></div>
          </>
        )}
      </div>
    </div>
  );
}
