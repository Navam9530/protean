import { useEffect, useRef, useState, type ReactNode } from "react";
import { Check, ExternalLink, Loader2 } from "lucide-react";
import { ApiError, type OnEvent } from "../api";
import { pasteSignIn, signIn, type SignedIn, type SignInAddress, type SignInStep } from "../backend";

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

/* The steps of a sign-in are listed in src/protean/runtime/mcp/signin.py (an MCP server) and
 * src/protean/providers/openai_oauth.py (ChatGPT). This dialog is the UI's part of both:
 * opening the stream (step 1 of both), the `url` event arriving (9 and 3), the click that opens
 * the browser (10 and 4), and `done` (17 and 11). Everything between is the backend and the browser. */

interface Props<S extends SignInAddress, T> {
  title: string;
  contacting: string; // what is shown until the sign-in says where to go
  by: string; // who gives the address, for the message when it is not one to open
  /** Opens the stream: its `url` event is given to `onEvent`, and it ends with the result. Aborting `signal` ends the sign-in. */
  start: (onEvent: OnEvent, signal: AbortSignal) => Promise<T>;
  /** For when the browser could not reach Protean: the address it ended at. */
  paste: (url: string) => Promise<unknown>;
  intro: (step: S) => ReactNode; // above the button
  success: (done: T) => ReactNode; // the line when it is done
  onClose: (signedIn: boolean) => void;
}

/** A sign-in with the person's browser. The sign-in is a stream the backend holds open: closing this
 * dialog ends it. The person opens the sign-in page with the button (a browser opens a window only
 * for a click), signs in there, and the browser comes back to Protean by itself. */
export default function SignInDialog<S extends SignInAddress, T>({ title, contacting, by, start, paste, intro, success, onClose }: Props<S, T>) {
  const [step, setStep] = useState<S | null>(null);
  const [done, setDone] = useState<T | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [again, setAgain] = useState(0);
  const [pasted, setPasted] = useState("");
  const [pasteProblem, setPasteProblem] = useState<string | null>(null);
  const latest = useRef(start);
  latest.current = start; // the stream is opened by what the dialog was given last; only "Try again" opens another

  useEffect(() => {
    const control = new AbortController();
    setStep(null); setDone(null); setFailed(null); setPasteProblem(null);
    latest.current((event, data) => { if (event === "url") setStep(data as S); }, control.signal)
      .then(setDone)
      .catch((e: ApiError) => { if (e.code !== "aborted") setFailed(e.message); });
    return () => control.abort(); // closing the dialog ends the sign-in on the backend
  }, [again]);

  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(done !== null); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose, done]);

  async function send() {
    setPasteProblem(null);
    try { await paste(pasted.trim()); setPasted(""); }
    catch (e) { setPasteProblem((e as Error).message); }
  }

  const safe = step ? safeAddress(step.authorizationUrl) : true;
  return (
    <div className="overlay" onClick={() => onClose(done !== null)}>
      <div className="dialog wide" role="dialog" onClick={(e) => e.stopPropagation()}>
        <h3>{title}</h3>
        {failed ? (
          <>
            <div className="mp-error">{failed}</div>
            <div className="dialog-actions">
              <button className="btn" onClick={() => onClose(false)}>Close</button>
              <button className="btn primary" onClick={() => setAgain(again + 1)}>Try again</button>
            </div>
          </>
        ) : done !== null ? (
          <>
            <p style={{ display: "flex", alignItems: "center", gap: 8, color: "var(--ok)" }}><Check size={16} />{success(done)}</p>
            <div className="dialog-actions"><button className="btn primary" autoFocus onClick={() => onClose(true)}>Close</button></div>
          </>
        ) : !step ? (
          <>
            <p style={{ display: "flex", alignItems: "center", gap: 8 }}><Loader2 size={15} className="spin" /> {contacting}</p>
            <div className="dialog-actions"><button className="btn" onClick={() => onClose(false)}>Cancel</button></div>
          </>
        ) : !safe ? (
          <>
            <div className="mp-error">{by} gave a sign-in address that Protean will not open ({hostOf(step.authorizationUrl) || "not a web address"}).</div>
            <div className="dialog-actions"><button className="btn" onClick={() => onClose(false)}>Close</button></div>
          </>
        ) : (
          <>
            <p style={{ marginBottom: 12 }}>{intro(step)}</p>
            <div style={{ marginBottom: 12 }}>
              {/* a browser opens a window only for a click */}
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

/** Signing in to one MCP server. */
export function McpSignInDialog({ name, agentId, mcpId, url, onClose, onSignedIn }: {
  name: string; agentId: string; mcpId: string; url: string; onClose: (signedIn: boolean) => void;
  onSignedIn: (done: SignedIn) => void;
}) {
  return (
    <SignInDialog<SignInStep, SignedIn>
      title={`Sign in to ${mcpId}`}
      contacting={`Contacting ${hostOf(url)}…`}
      by="The server"
      start={(onEvent, signal) => signIn(name, agentId, mcpId, onEvent, signal).then((done) => { onSignedIn(done); return done; })}
      paste={(address) => pasteSignIn(name, agentId, mcpId, address)}
      intro={(step) => (
        <>
          <b>{hostOf(url)}</b> asks you to sign in on <b>{step.server}</b>
          {step.scope ? <>, with these permissions: <code>{step.scope}</code></> : <>, with the permissions the server gives by default</>}.
        </>
      )}
      success={(done) => done.state === "signed-in"
        ? `Signed in. The server lists ${done.tools} tool${done.tools === 1 ? "" : "s"}.`
        : `This server did not ask for a sign-in (${done.tools} tool${done.tools === 1 ? "" : "s"}).`}
      onClose={onClose}
    />
  );
}
