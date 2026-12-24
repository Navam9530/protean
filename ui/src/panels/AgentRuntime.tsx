/** This device's own settings for one agent: never in family.json, never published. The General
 * tab's "Runtime" section (model, effort, compaction, instance limits, colour), the Tools tab's
 * Bash and tool-count fields, and the Prompt tab's summary prompt; see src/protean/configuration
 * for what each means and defaults to. */
import { useEffect, useRef, useState } from "react";
import { RUNTIME_INFO, type Effort } from "../backend";
import { useModels } from "../state/models";
import { useAgentConfig, useConfiguration } from "../state/configuration";
import { useDraft } from "../state/useDraft";
import AutoTextarea from "../components/AutoTextarea";
import InfoTip from "../components/InfoTip";
import Req from "../components/Req";

const EFFORTS: Effort[] = ["low", "medium", "high", "xhigh", "max"];
const tip = (text: string) => `${text} ${RUNTIME_INFO}`;
/** The field's own class, so a default value shows as a placeholder (italic, muted - the same look
 * stored.css already gives a secret that has a value but was not typed in this session). */
const cls = (base: string, isDefault: boolean) => `${base}${isDefault ? " stored" : ""}`;
const own = <T,>(r: { value: T; source: string }) => (r.source === "stored" ? r.value : undefined);
const number = (text: string) => (text ? Number(text) : undefined);

type Props = { draftName: string; agentId: string };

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

export function RuntimeGeneral({ draftName, agentId, isRoot }: Props & { isRoot: boolean }) {
  const connections = useModels((s) => s.connections); // loaded once, in App.tsx
  const loaded = useModels((s) => s.loaded);
  const catalogue = useConfiguration((s) => s.catalogue);
  useEffect(() => { void useConfiguration.getState().loadCatalogue(); }, []);
  const { eff, update } = useAgentConfig(draftName, agentId);
  const model = useDraft(eff && own(eff.model) || "", (v) => update({ model: v.trim() || undefined }));
  const window_ = useDraft(eff && own(eff.contextWindow) || "", (v) => update({ contextWindow: number(v) }));
  const compaction = useDraft(eff && own(eff.compactionPct), (v) => update({ compactionPct: number(v) }));
  const active = useDraft(eff && own(eff.maxActiveInstances), (v) => update({ maxActiveInstances: number(v) }));
  const background = useDraft(eff && own(eff.maxBackgroundInstances), (v) => update({ maxBackgroundInstances: number(v) }));
  if (!eff) return null;
  const chosenConnection = connections.find((c) => c.id === eff.connectionId.value);
  const defaultConnection = connections.find((c) => c.default);
  const models = (chosenConnection && catalogue?.[chosenConnection.provider]) ?? [];
  const listId = `models-${agentId}`;
  const deleted = loaded && !!own(eff.connectionId) && !chosenConnection; // the key it used is gone
  const noConnection = deleted || eff.connectionId.value === null;

  return (
    <>
      <div className="sect">Runtime <span>this device only</span></div>
      <div className="row">
        <div className={`field ${noConnection ? "error" : ""}`}>
          <label>Connection {noConnection && <Req />} <InfoTip text={tip("Which key this agent calls its model with.")} /></label>
          <select className={`${cls("select", eff.connectionId.source === "default")}${noConnection ? " error" : ""}`} value={own(eff.connectionId) ?? ""}
            onChange={(e) => void update({ connectionId: e.target.value || undefined })}>
            <option value="">{defaultConnection ? `Default (${defaultConnection.label})` : "Default (none set)"}</option>
            {deleted && <option value={own(eff.connectionId)!}>Deleted connection</option>}
            {connections.map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}
          </select>
          {noConnection && <p className="issue error">{deleted ? "This connection was deleted: choose another." : "No connection: set one here, or set a default in the Models tab."}</p>}
        </div>
        <div className={`field ${eff.model.value === null ? "error" : ""}`}>
          <label>Model {eff.model.value === null && <Req />} <InfoTip text={tip("The model's name, as its provider knows it.")} /></label>
          <input className={cls("input mono", eff.model.source === "default")} list={listId} placeholder={eff.model.value ?? "model name"} {...model} />
          <datalist id={listId}>{models.map((id) => <option key={id} value={id} />)}</datalist>
          {eff.modelDeprecated && <p className="kv-missing">This model is deprecated: choose another.</p>}
        </div>
      </div>

      {!eff.knownModel && (
        <div className={`field ${eff.contextWindow.value === null ? "error" : ""}`}>
          <label>Context window (tokens) {eff.contextWindow.value === null && <Req />}
            <InfoTip text={tip("This model is not in the catalogue, so Protean does not know its window: set it by hand.")} />
          </label>
          <input className="input" type="number" min={1} {...window_} />
          {eff.contextWindow.value === null && <p className="issue error">Set the context window: it is not in the catalogue.</p>}
        </div>
      )}

      <div className="row">
        {eff.effort && (
          <div className="field">
            <label>Thinking effort <InfoTip text={tip("How hard the model thinks before it answers.")} /></label>
            <select className={cls("select", eff.effort.source === "default")} value={eff.effort.value}
              onChange={(e) => void update({ effort: e.target.value as Effort })}>
              {EFFORTS.map((x) => <option key={x} value={x}>{x}{eff.effort!.source === "default" && x === eff.effort!.value ? " (default)" : ""}</option>)}
            </select>
          </div>
        )}
        <div className="field">
          <label>Compaction (%) <InfoTip text={tip("The agent's context is summarised once it reaches this share of the model's window.")} /></label>
          <input className={cls("input", eff.compactionPct.source === "default")} type="number" min={1} max={100} placeholder={String(eff.compactionPct.value)} {...compaction} />
          <span className="hint">{eff.compactionTokens ? `≈ ${eff.compactionTokens.toLocaleString("en")} tokens` : "unknown until a context window is set"}</span>
        </div>
        {!eff.effort && <div />}
      </div>

      {!isRoot && (
        <div className="row">
          <div className="field">
            <label>Max active <InfoTip text={tip("How many of this agent's own instances may be active at once (released ones do not count).")} /></label>
            <input className={cls("input", eff.maxActiveInstances.source === "default")} type="number" min={1} placeholder={String(eff.maxActiveInstances.value)} {...active} />
          </div>
          <div className="field">
            <label>Max background <InfoTip text={tip("Of this agent's active instances, how many may run in the background at once.")} /></label>
            <input className={cls("input", eff.maxBackgroundInstances.source === "default")} type="number" min={0} placeholder={String(eff.maxBackgroundInstances.value)} {...background} />
          </div>
        </div>
      )}

      {!isRoot && (
        <div className="field">
          <label>Colour <InfoTip text={tip("The agent's planet in the universe, and its dot on the family's card.")} /></label>
          <ColorField value={eff.color.value} onPick={(color) => void update({ color })} />
        </div>
      )}
    </>
  );
}

/** Under the Prompt tab: this agent's own override of the compaction summary. */
export function SummaryPrompt({ draftName, agentId }: Props) {
  const { eff, update } = useAgentConfig(draftName, agentId);
  const text = useDraft(eff && own(eff.summarizationPrompt), (v) => update({ summarizationPrompt: v.trim() ? v : undefined }));
  if (!eff) return null;
  return (
    <div className="field">
      <label>Summary prompt <InfoTip text={tip("What this agent is told when its context is compacted. Leave it empty to use Protean's own.")} /></label>
      <AutoTextarea className={cls("textarea mono prompt", eff.summarizationPrompt.source === "default")} placeholder={eff.summarizationPrompt.value} {...text} />
      {eff.summarizationPrompt.source === "stored" && (
        <button type="button" className="link" onClick={() => void update({ summarizationPrompt: undefined })}>Reset to Protean's own</button>
      )}
    </div>
  );
}

export function RuntimeTools({ draftName, agentId }: Props) {
  const { eff, update } = useAgentConfig(draftName, agentId);
  const timeout = useDraft(eff && own(eff.bashTimeoutSeconds), (v) => update({ bashTimeoutSeconds: number(v) }));
  const budget = useDraft(eff && own(eff.toolBudgetPct), (v) => update({ toolBudgetPct: number(v) }));
  if (!eff) return null;
  const toolBudget = (
    <div className="field">
      <label>Tool budget (%) <InfoTip text={tip("The share of the model's context window that all this agent's tool definitions may take: the sub-agent tools, Bash and every MCP server's. Save counts them.")} /></label>
      <input className={cls("input", eff.toolBudgetPct.source === "default")} type="number" min={1} max={100} placeholder={String(eff.toolBudgetPct.value)} {...budget} />
      <span className="hint">{eff.toolBudgetTokens ? `≈ ${eff.toolBudgetTokens.toLocaleString("en")} tokens` : "unknown until a context window is set"}</span>
    </div>
  );
  return (
    <>
      <div className="sect first">Runtime <span>this device only</span></div>
      <div className="row">
        <div className="field">
          <span className="label">Bash tool <InfoTip text={tip("Gives this agent a shell: with it, it acts with your own permissions on this device, like a person at a terminal.")} /></span>
          <button type="button" role="switch" aria-checked={eff.bash.value} aria-label="Bash tool" className="toggle"
            disabled={!!eff.bashLocked} onClick={() => void update({ bash: !eff.bash.value })} />
          {eff.bashLocked && <span className="hint">{eff.bashLocked}</span>}
        </div>
        {eff.bash.value ? (
          <div className="field">
            <label>Bash timeout (seconds) <InfoTip text={tip("How long a command gets to finish before it is stopped.")} /></label>
            <input className={cls("input", eff.bashTimeoutSeconds.source === "default")} type="number" min={1} placeholder={String(eff.bashTimeoutSeconds.value)} {...timeout} />
          </div>
        ) : toolBudget}
      </div>
      {eff.bash.value && <div className="row">{toolBudget}<div /></div>}
    </>
  );
}
