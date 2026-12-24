import { useState } from "react";
import { AlertTriangle, Check, Loader2, X } from "lucide-react";
import { ApiError, type OnEvent } from "../api";
import type { Agent } from "../types/family";
import type { Issue } from "../types/issue";
import { findAgent } from "../state/tree";

export interface Stage { id: string; state: "running" | "done" | "warning" | "error"; note?: string }
export type AgentState = "running" | "ok" | "warning" | "error";
/** One MCP server or hook command while it is started or read: `detail` is what is being started, then what was seen. */
export interface Ready { kind: "mcp" | "hook"; agentId: string; id: string; state: AgentState; message?: string; detail?: string }
export interface Run {
  stages: Stage[]; warnings: { stage?: string; text: string }[]; // stage: the step that raised it
  error: string | null; running: boolean;
  ready: Ready[]; // the servers and hook commands of the readiness stage, in the order they first reported
  issues: Issue[]; // where each problem of the error is, when the backend says
  tree: Agent | null; // the family's agents, once family.json has been read
  agents: Record<string, AgentState>; // per agent, while the agents are checked
  log: { text: string; kind: "" | "warn" | "err" }[];
}

const LABELS: Record<string, string> = {
  download: "Downloading from GitHub",
  extract: "Unpacking files",
  schema: "Checking family.json",
  agents: "Checking agents",
  keys: "Checking values",
  configuration: "Checking runtime settings",
  readiness: "Starting servers and checking commands",
  tools: "Measuring tool definitions",
  workspace: "Checking disk space",
  promote: "Saving the family",
  check: "Checking the family",
  repo: "Finding the repository",
  upload: "Uploading files",
  commit: "Committing the new version",
  tag: "Tagging the version",
  topics: "Setting topics",
};

const FRESH: Run = { stages: [], warnings: [], error: null, running: false, ready: [], issues: [], tree: null, agents: {}, log: [] };

/** Progress of a streamed operation. `go` runs it and feeds the events into `run`. */
export function useRun() {
  const [run, setRun] = useState<Run>(FRESH);
  const onEvent: OnEvent = (event, data) => {
    setRun((r) => {
      const log = (text: string, kind: "" | "warn" | "err" = "") => [...r.log, { text, kind }];
      if (event === "stage") {
        const stage = { id: data.id, state: data.state, note: data.note } as Stage;
        const known = r.stages.some((s) => s.id === stage.id);
        const text = `${LABELS[stage.id] ?? stage.id}: ${stage.state}${stage.note ? ` (${stage.note})` : ""}`;
        return {
          ...r, log: log(text, stage.state === "error" ? "err" : stage.state === "warning" ? "warn" : ""),
          stages: known ? r.stages.map((x) => (x.id === stage.id ? stage : x)) : [...r.stages, stage],
        };
      }
      if (event === "progress" && data.total) { // an upload: show the count on its stage
        const note = `${data.done} of ${data.total} files`;
        return { ...r, stages: r.stages.map((x) => (x.id === data.id ? { ...x, note } : x)) };
      }
      if (event === "warning") { // a step sends its warnings while it runs
        const stage = [...r.stages].reverse().find((s) => s.state === "running")?.id;
        return { ...r, warnings: [...r.warnings, { stage, text: data.message }], log: log(data.message, "warn") };
      }
      if (event === "tree") return { ...r, tree: data.agents as Agent };
      if (event === "agent") {
        const state = data.state === "warning" ? "warning" : data.state;
        return { ...r, agents: { ...r.agents, [data.id]: state }, log: data.message ? log(`${data.id}: ${data.message}`, "err") : r.log };
      }
      if (event === "ready") {
        const item = data as Ready;
        const same = (x: Ready) => x.kind === item.kind && x.agentId === item.agentId && x.id === item.id;
        const known = r.ready.some(same);
        const text = item.message ? `${item.id}: ${item.message.split("\n")[0]}` : "";
        return {
          ...r, ready: known ? r.ready.map((x) => (same(x) ? item : x)) : [...r.ready, item],
          log: item.state === "error" && text ? log(text, "err") : r.log,
        };
      }
      return r;
    });
  };
  async function go<T>(operation: (on: OnEvent) => Promise<T>): Promise<T | null> {
    setRun({ ...FRESH, running: true });
    try {
      const result = await operation(onEvent);
      setRun((r) => ({ ...r, running: false }));
      return result;
    } catch (e) {
      setRun((r) => ({ ...r, running: false, error: (e as Error).message, issues: e instanceof ApiError ? e.issues : [], log: [...r.log, { text: (e as Error).message, kind: "err" }] }));
      return null;
    }
  }
  return { run, go, reset: () => setRun(FRESH) };
}

const icon = (state: AgentState | Stage["state"]) =>
  state === "running" ? <Loader2 size={13} className="spin" /> : state === "error" ? <X size={13} /> : state === "warning" ? <AlertTriangle size={13} /> : <Check size={13} />;

/** The servers and hook commands being checked, one row each: who, then what is being started or what was seen. */
function ReadyRows({ run }: { run: Run }) {
  return (
    <ul className="ready">
      {run.ready.map((r) => {
        const owner = (run.tree && r.agentId ? findAgent(run.tree, r.agentId)?.name : null) || r.agentId || "";
        return (
          <li key={`${r.kind}:${r.agentId ?? ""}:${r.id}`} className={r.state}>
            {icon(r.state)}
            <span className="who">{owner} › {r.kind === "hook" ? `hook ${r.id}` : r.id}</span>
            {r.detail && <em title={r.detail}>{r.detail}</em>}
          </li>
        );
      })}
    </ul>
  );
}

function Warnings({ of }: { of: Run["warnings"] }) {
  if (of.length === 0) return null;
  return <ul className="stage-warnings">{of.map((w, i) => <li key={i}>{w.text}</li>)}</ul>;
}

export function StageList({ run }: { run: Run }) {
  if (run.stages.length === 0 && !run.error && !run.running) return null;
  return (
    <div className="stages">
      <ul>
        {run.stages.map((s) => (
          <li key={s.id} className={`${s.state} ${s.id === "readiness" && run.ready.length > 0 ? "has-rows" : ""}`}>
            {icon(s.state)}
            <span>{LABELS[s.id] ?? s.id}</span>
            {s.note && <em>{s.note}</em>}
            {s.id === "readiness" && run.ready.length > 0 && <ReadyRows run={run} />}
            <Warnings of={run.warnings.filter((w) => w.stage === s.id)} />
          </li>
        ))}
      </ul>
      <Warnings of={run.warnings.filter((w) => !w.stage)} />
      {run.error && <div className="mp-error"><AlertTriangle size={14} /> {run.error}</div>}
    </div>
  );
}
