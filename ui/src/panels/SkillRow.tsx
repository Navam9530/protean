import { useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, Sparkles, X } from "lucide-react";
import InfoTip from "../components/InfoTip";
import Issues from "../components/Issues";
import RevealButton from "../components/RevealButton";
import { askSkillValues } from "../backend";
import { mark, ofField, worst } from "../state/issues";
import { useStore } from "../state/store";
import type { Skill } from "../types/family";
import type { Issue } from "../types/issue";
import KeyValueEditor from "./KeyValueEditor";

/** One skill of an agent: its folder, and the environment variables its scripts need. `issues` are
 * the backend's complaints about this skill: it opens (and turns red) when one stops a save. */
export default function SkillRow({ draft, agentId, skill, issues, onChange, onRemove }: {
  draft: string; agentId: string; skill: Skill; issues: Issue[]; onChange: (s: Skill) => void; onRemove: () => void;
}) {
  const focus = useStore((s) => s.focus);
  const scope = useStore((s) => s.materialized) ? "draft" : "family"; // a saved family has no draft folder until it is edited
  const [open, setOpen] = useState(worst(issues) === "error");
  const row = useRef<HTMLDivElement>(null);
  useEffect(() => { // a click on an issue in the save dialog
    if (focus?.kind === "skill" && focus.agentId === agentId && focus.itemId === skill.id) { setOpen(true); row.current?.scrollIntoView({ block: "nearest" }); }
  }, [focus?.n]); // eslint-disable-line react-hooks/exhaustive-deps
  const count = skill.env?.length ?? 0;
  const env = ofField(issues, "env");
  return (
    <div className={`mcp ${mark(issues)}`} ref={row}>
      <div className="mcp-head" onClick={() => setOpen(!open)}>
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        <Sparkles size={14} color="var(--accent)" />
        <span className="nm">{skill.id}</span>
        {count > 0 && <span className="tag">{count} variable{count === 1 ? "" : "s"}</span>}
        <RevealButton size={13} name={draft} kind="skills" agentId={agentId} itemId={skill.id} />
        <button className="btn ghost icon" style={{ width: 24, height: 24 }} title="Remove skill" onClick={(e) => { e.stopPropagation(); onRemove(); }}><X size={13} /></button>
      </div>
      {open && (
        <div className="mcp-body">
          <Issues list={issues.filter((i) => i.field !== "env")} />
          <div className={`field ${mark(env)}`} style={{ marginBottom: 0 }}>
            <label>Environment variables
              <InfoTip text="What this skill's scripts need. The names go into family.json. The values stay on this device, in your keys folder, and are never published." />
            </label>
            <KeyValueEditor names={skill.env ?? []} values={skill.envValues ?? {}} stored={skill.envStored} ask={() => askSkillValues(scope, draft, agentId, skill.id)} namePlaceholder="GITHUB_TOKEN" valuePlaceholder="value" issues={env}
              onChange={(env, envValues) => onChange({ ...skill, env: env.length ? env : undefined, envValues })} />
          </div>
        </div>
      )}
    </div>
  );
}
