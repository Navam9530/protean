import { memo, type CSSProperties } from "react";
import { Handle, Position, type NodeProps } from "@xyflow/react";
import { Import, Plus } from "lucide-react";
import { useStore } from "../state/store";
import { useMarketplace } from "../state/marketplace";
import { ofAgent, sentence, worst } from "../state/issues";
import { guessColor, useConfiguration } from "../state/configuration";
import type { Agent } from "../types/family";

export type AgentNodeData = { agent: Agent; isRoot: boolean };

const plural = (n: number, w: string) => `${n} ${w}${n === 1 ? "" : "s"}`;

function AgentNode({ data, id }: NodeProps) {
  const { agent, isRoot } = data as unknown as AgentNodeData;
  const selected = useStore((s) => s.selectedId === id);
  const level = useStore((s) => worst(ofAgent(s.issues, id))); // a string, so the box redraws only when it changes
  const problems = useStore((s) => ofAgent(s.issues, id).slice(0, 3).map((i) => sentence(i.message)).join("\n"));
  const { select, addChild } = useStore();
  const openMarketplace = useMarketplace((m) => m.open);
  const draftName = useStore((s) => s.draft?.name);
  const color = useConfiguration((s) => (draftName && s.byFamily[draftName]?.[agent.id]?.color.value) || guessColor(agent.id));
  return (
    <div className={`agent ${selected ? "selected" : ""} ${isRoot ? "is-root" : ""} ${level ? `has-${level}` : ""}`} style={{ "--c": color } as CSSProperties} title={problems || undefined} onClick={() => select(id)}>
      {!isRoot && <Handle type="target" position={Position.Left} />}
      <div className="top">
        <span className="name">{agent.name || agent.id}</span>
        {isRoot && <span className="root-tag">root</span>}
      </div>
      <div className="stats">
        <span>{plural(agent.mcps.length, "MCP")}</span>
        <i />
        <span>{plural(agent.skills.length, "skill")}</span>
        <i />
        <span>{plural(agent["sub-agents"].length, "sub-agent")}</span>
      </div>
      <div className="addzone nodrag nopan" onClick={(e) => e.stopPropagation()}>
        <button className="add-btn" title="Add sub-agent" onClick={() => addChild(id)}><Plus size={15} /></button>
        <button className="add-btn" title="Import a family under this agent" onClick={() => openMarketplace({ kind: "agent", parentId: id })}>
          <Import size={13} />
        </button>
      </div>
      <Handle type="source" position={Position.Right} />
    </div>
  );
}
export default memo(AgentNode);
