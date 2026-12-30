/** This device's own settings for one agent: never in family.json, never published. The General
 * tab's "Runtime" section (model, effort, compaction, instance limits, colour), the Tools tab's
 * Bash and tool budget fields, and the Prompt tab's summary prompt. A field left empty follows the
 * backend's default, shown in its place; see src/protean/runtime/agent_info.py. */
import { useEffect, useRef, useState } from "react";
import { RUNTIME_INFO, type Effort } from "../backend";
import { useStore } from "../state/store";
import { useDraft } from "../state/useDraft";
import { mark, ofAgent, ofField } from "../state/issues";
import AutoTextarea from "../components/AutoTextarea";
import InfoTip from "../components/InfoTip";
import Issues from "../components/Issues";
import Req from "../components/Req";
import type { Agent, AgentSettings } from "../types/family";

const tip = (text: string) => `${text} ${RUNTIME_INFO}`;
/** The field's own class, so a default value shows as a placeholder (italic, muted - the same look
 * as a secret that has a value but was not typed in this session). */
const cls = (base: string, isDefault: boolean) => `${base}${isDefault ? " stored" : ""}`;
const number = (text: string) => (text ? Number(text) : undefined);
const whole = (text: string) => (text ? Math.trunc(Number(text)) : undefined);

/** What the three parts below share. */
function useRuntime(agent: Agent) {
  const info = useStore((s) => s.info[agent.id]);
  const defaults = useStore((s) => s.editor?.runtime);
  const issues = useStore((s) => s.issues);
  const setRuntime = useStore((s) => s.setRuntime);
  const mine = ofAgent(issues, agent.id).filter((i) => i.kind === "settings" && !i.itemId);
  return {
    s: agent.runtime ?? {},
    info,
    defaults,
    at: (field: string) => ofField(mine, field),
    set: (patch: AgentSettings) => setRuntime(agent.id, patch),
  };
}

/** The browser's colour picker. It reports every move of the pointer, so only the colour that was
 * settled on (the native `change`) is sent. */
function ColorField({ value, onPick }: { value: string; onPick: (color: string) => void }) {
  const ref = useRef<HTMLInputElement>(null);
  const [color, setColor] = useState(value);
  useEffect(() => setColor(value), [value]);
  useEffect(() => {
    const el = ref.current!;
    const picked = () => onPick(el.value);
    el.addEventListener("change", picked);
    return () => el.removeEventListener("change", picked);
  }, [onPick]);
  return <input ref={ref} className="color-field" type="color" aria-label="Colour" value={color} onChange={(e) => setColor(e.target.value)} />;
}

export function RuntimeGeneral({ agent, isRoot }: { agent: Agent; isRoot: boolean }) {
  const connections = useStore((st) => st.connections);
  const suggestions = useStore((st) => st.suggestions);
  const { s, info, defaults, at, set } = useRuntime(agent);
  const model = useDraft(s.model, (v) => set({ model: v.trim() || undefined }));
  const window_ = useDraft(s.contextWindow, (v) => set({ contextWindow: whole(v) }));
  const compaction = useDraft(s.compactionPct, (v) => set({ compactionPct: number(v) }));
  const active = useDraft(s.maxActiveInstances, (v) => set({ maxActiveInstances: whole(v) }));
  const background = useDraft(s.maxBackgroundInstances, (v) => set({ maxBackgroundInstances: whole(v) }));
  if (!info || !defaults) return null; // a new agent: the autosave's answer is on its way
  const chosen = connections.find((c) => c.id === (s.connectionId ?? info.connectionId));
  const fallback = connections.find((c) => c.default);
  const models = (chosen && suggestions[chosen.provider]) ?? [];
  const listId = `models-${agent.id}`;
  const deleted = !!s.connectionId && !chosen; // the key it used is gone
  const noConnection = deleted || (!s.connectionId && info.connectionId === null);
  const noModel = !s.model && info.model === null;

  return (
    <>
      <div className="sect">Runtime <span>this device only</span></div>
      <div className="row">
        <div className={`field ${noConnection ? "error" : ""}`}>
          <label>Connection {noConnection && <Req />} <InfoTip text={tip("Which key this agent calls its model with.")} /></label>
          <select className={`${cls("select", !s.connectionId)}${noConnection ? " error" : ""}`} value={s.connectionId ?? ""}
            onChange={(e) => set({ connectionId: e.target.value || undefined })}>
            <option value="">{fallback ? `Default (${fallback.label})` : "Default (none set)"}</option>
            {deleted && <option value={s.connectionId}>Deleted connection</option>}
            {connections.map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}
          </select>
          {noConnection && <p className="issue error">{deleted ? "This connection was deleted: choose another." : "No connection: set one here, or set a default in the Models tab."}</p>}
        </div>
        <div className={`field ${noModel ? "error" : ""}`}>
          <label>Model {noModel && <Req />} <InfoTip text={tip("The model's name, as its provider knows it.")} /></label>
          <input className={cls("input mono", !s.model)} list={listId} placeholder={(!s.model && info.model) || "model name"} {...model} />
          <datalist id={listId}>{models.map((id) => <option key={id} value={id} />)}</datalist>
          {info.modelDeprecated && <p className="kv-missing">This model is deprecated: choose another.</p>}
        </div>
      </div>

      {!info.knownModel && (
        <div className={`field ${info.contextWindow === null ? "error" : ""}`}>
          <label>Context window (tokens) {info.contextWindow === null && <Req />}
            <InfoTip text={tip("This model is not in the catalogue, so Protean does not know its window: set it by hand.")} />
          </label>
          <input className="input" type="number" min={1} {...window_} />
          {at("contextWindow").length ? <Issues list={at("contextWindow")} />
            : info.contextWindow === null && <p className="issue error">Set the context window: it is not in the catalogue.</p>}
        </div>
      )}

      <div className="row">
        {info.efforts.length > 0 && (
          <div className="field">
            <label>Thinking effort <InfoTip text={tip("How hard the model thinks before it answers.")} /></label>
            <select className={cls("select", !s.effort)} value={s.effort ?? info.defaultEffort}
              onChange={(e) => set({ effort: e.target.value as Effort })}>
              {info.efforts.map((x) => <option key={x} value={x}>{x}{!s.effort && x === info.defaultEffort ? " (default)" : ""}</option>)}
            </select>
          </div>
        )}
        <div className={`field ${mark(at("compactionPct"))}`}>
          <label>Compaction (%) <InfoTip text={tip("The agent's context is summarised once it reaches this share of the model's window.")} /></label>
          <input className={cls("input", s.compactionPct === undefined)} type="number" min={1} max={100} placeholder={String(defaults.compactionPct)} {...compaction} />
          <span className="hint">{info.compactionTokens ? `≈ ${info.compactionTokens.toLocaleString("en")} tokens` : "unknown until a context window is set"}</span>
          <Issues list={at("compactionPct")} />
        </div>
        {info.efforts.length === 0 && <div />}
      </div>

      {!isRoot && (
        <div className="row">
          <div className={`field ${mark(at("maxActiveInstances"))}`}>
            <label>Max active <InfoTip text={tip("How many of this agent's own instances may be active at once (released ones do not count).")} /></label>
            <input className={cls("input", s.maxActiveInstances === undefined)} type="number" min={1} placeholder={String(defaults.maxActiveInstances)} {...active} />
            <Issues list={at("maxActiveInstances")} />
          </div>
          <div className={`field ${mark(at("maxBackgroundInstances"))}`}>
            <label>Max background <InfoTip text={tip("Of this agent's active instances, how many may run in the background at once.")} /></label>
            <input className={cls("input", s.maxBackgroundInstances === undefined)} type="number" min={0} placeholder={String(defaults.maxBackgroundInstances)} {...background} />
            <Issues list={at("maxBackgroundInstances")} />
          </div>
        </div>
      )}

      {!isRoot && (
        <div className="field">
          <label>Colour <InfoTip text={tip("The agent's planet in the universe, and its dot on the family's card.")} /></label>
          <ColorField value={s.color ?? info.color} onPick={(color) => set({ color })} />
        </div>
      )}
    </>
  );
}

/** Under the Prompt tab: this agent's own override of the compaction summary. */
export function SummaryPrompt({ agent }: { agent: Agent }) {
  const { s, defaults, set } = useRuntime(agent);
  const text = useDraft(s.summarizationPrompt, (v) => set({ summarizationPrompt: v.trim() ? v : undefined }));
  if (!defaults) return null;
  return (
    <div className="field">
      <label>Summary prompt <InfoTip text={tip("What this agent is told when its context is compacted. Leave it empty to use Protean's own.")} /></label>
      <AutoTextarea className={cls("textarea mono prompt", !s.summarizationPrompt)} placeholder={defaults.summarizationPrompt} {...text} />
      {s.summarizationPrompt && (
        <button type="button" className="link" onClick={() => set({ summarizationPrompt: undefined })}>Reset to Protean's own</button>
      )}
    </div>
  );
}

export function RuntimeTools({ agent }: { agent: Agent }) {
  const { s, info, defaults, at, set } = useRuntime(agent);
  const timeout = useDraft(s.bashTimeoutSeconds, (v) => set({ bashTimeoutSeconds: whole(v) }));
  const budget = useDraft(s.toolBudgetPct, (v) => set({ toolBudgetPct: number(v) }));
  if (!info || !defaults) return null;
  const on = info.bashLocked ? true : s.bash ?? defaults.bash;
  const toolBudget = (
    <div className={`field ${mark(at("toolBudgetPct"))}`}>
      <label>Tool budget (%) <InfoTip text={tip("The share of the model's context window that all this agent's tool definitions may take: the sub-agent tools, Bash and every MCP server's. Save counts them.")} /></label>
      <input className={cls("input", s.toolBudgetPct === undefined)} type="number" min={1} max={100} placeholder={String(defaults.toolBudgetPct)} {...budget} />
      <span className="hint">{info.toolBudgetTokens ? `≈ ${info.toolBudgetTokens.toLocaleString("en")} tokens` : "unknown until a context window is set"}</span>
      <Issues list={at("toolBudgetPct")} />
    </div>
  );
  return (
    <>
      <div className="sect first">Runtime <span>this device only</span></div>
      <div className="row">
        <div className="field">
          <span className="label">Bash tool <InfoTip text={tip("Gives this agent a shell: with it, it acts with your own permissions on this device, like a person at a terminal.")} /></span>
          <button type="button" role="switch" aria-checked={on} aria-label="Bash tool" className="toggle"
            disabled={!!info.bashLocked} onClick={() => set({ bash: !on })} />
          {info.bashLocked && <span className="hint">{info.bashLocked}</span>}
        </div>
        {on ? (
          <div className={`field ${mark(at("bashTimeoutSeconds"))}`}>
            <label>Bash timeout (seconds) <InfoTip text={tip("How long a command gets to finish before it is stopped. Time limits do not apply to background commands. They have no expiry.")} /></label>
            <input className={cls("input", s.bashTimeoutSeconds === undefined)} type="number" min={1} placeholder={String(defaults.bashTimeoutSeconds)} {...timeout} />
            <Issues list={at("bashTimeoutSeconds")} />
          </div>
        ) : toolBudget}
      </div>
      {on && <div className="row">{toolBudget}<div /></div>}
    </>
  );
}
