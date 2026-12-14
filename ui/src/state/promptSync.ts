/** Keeps the blocks in an agent's prompt (see promptSections.ts) in step with the agent's sub-agents
 * and skills: when one is added or removed, a sub-agent is renamed or described again, or a skill
 * folder is uploaded again, the blocks are written again and a small message says so. The person
 * may edit a block; it is written again only when what it lists changes, and that replaces the
 * edits. Undoing the edit undoes the blocks with it (they are part of the same step). */
import * as backend from "../backend";
import type { Agent, Family } from "../types/family";
import { AGENT_TOOLS, SKILLS, SUB_AGENTS, hasBlock, setBlock, skillsKey, subAgentsBlock } from "./promptSections";
import { onEdit, useStore } from "./store";
import { useToast } from "./toast";
import { findAgent, walk } from "./tree";

/** Which blocks of an agent are out of date: the sub-agents block (and the tools block that goes with it), or the skills block. */
type Stale = { sub?: boolean; skills?: boolean };

const PAUSE_MS = 600; // typing a name or a description: wait for a pause, not every key
let stale = new Map<string, Stale>();
let timer: ReturnType<typeof setTimeout> | undefined;
let queue: Promise<void> = Promise.resolve();

function mark(id: string, what: Stale) {
  stale.set(id, { ...stale.get(id), ...what });
}

function soonIn(ms: number) {
  clearTimeout(timer);
  timer = setTimeout(() => { queue = queue.then(run).catch(() => undefined); }, ms);
}

/** A skill folder was uploaded again under the same id: its front matter may have changed. */
export function skillFolderChanged(agentId: string) {
  mark(agentId, { skills: true });
  soonIn(0);
}

/** What an edit made out of date. */
function edited(before: Family, after: Family, soon: boolean) {
  const was = new Map<string, Agent>();
  walk(before.agents, (a) => was.set(a.id, a));
  let marked = false;
  let urgent = soon;
  walk(after.agents, (a) => {
    const old = was.get(a.id);
    const prompt = a.prompt ?? "";
    // An agent that is new here (added by a merge, or given another id) keeps the blocks it has.
    const sub = old
      ? subAgentsBlock(a) !== subAgentsBlock(old)
      : a["sub-agents"].length > 0 && !(hasBlock(prompt, SUB_AGENTS) && hasBlock(prompt, AGENT_TOOLS));
    const skills = old ? skillsKey(a) !== skillsKey(old) : a.skills.length > 0 && !hasBlock(prompt, SKILLS);
    if (!sub && !skills) return;
    mark(a.id, { ...(sub && { sub }), ...(skills && { skills }) });
    marked = true;
    if (skills) urgent = true; // adding or removing a skill is not typing
  });
  if (marked) soonIn(urgent ? 0 : PAUSE_MS);
}

/** Take the person to an agent's prompt: its panel opens on the Prompt tab, as for a click on a problem. */
function showPrompt(family: string, agentId: string) {
  const s = useStore.getState();
  if (s.draft?.name !== family || !findAgent(s.draft.agents, agentId)) return; // another family is open now, or the agent is gone
  s.select(agentId);
  s.setFocus({ severity: "warning", message: "", kind: "agent", agentId, field: "prompt" }); // after select(), which clears the focus
}

const told = (names: string[]) =>
  names.length === 1 ? `Updated the prompt of “${names[0]}”`
  : names.length <= 3 ? `Updated the prompts of ${names.map((n) => `“${n}”`).join(", ")}`
  : `Updated the prompts of ${names.length} agents`;

async function run() {
  const todo = stale;
  stale = new Map();
  const draft = useStore.getState().draft;
  if (!draft || todo.size === 0) return;

  // What only the backend can say: the tools block, and the skills block of each agent whose skills changed.
  const skills: Record<string, string[]> = {};
  let tools = false;
  walk(draft.agents, (a) => {
    const t = todo.get(a.id);
    if (t?.skills && a.skills.length) skills[a.id] = a.skills.map((s) => s.id);
    if (t?.sub && a["sub-agents"].length && !hasBlock(a.prompt ?? "", AGENT_TOOLS)) tools = true;
  });
  let got: { tools: string; skills: Record<string, string> } = { tools: "", skills: {} };
  if (tools || Object.keys(skills).length) {
    try {
      await useStore.getState().ensureDraft(); // the skills are read from the draft's folder
      got = await backend.getPromptSections(draft.name, skills);
    } catch (e) {
      useToast.getState().show(`Could not update the prompts: ${(e as Error).message}`, "error");
      return;
    }
  }

  // Write into the draft as it is now: the person may have typed while the backend answered.
  const now = useStore.getState().draft;
  if (!now || now.name !== draft.name) return;
  const prompts: Record<string, string> = {};
  const ids: string[] = [];
  const names: string[] = [];
  walk(now.agents, (a) => {
    const t = todo.get(a.id);
    if (!t) return;
    const was = a.prompt ?? "";
    let text = was;
    if (t.sub) {
      text = setBlock(text, SUB_AGENTS, subAgentsBlock(a));
      // The tools block appears with the first sub-agent and goes with the last; in between it is the person's.
      if (!a["sub-agents"].length) text = setBlock(text, AGENT_TOOLS, "");
      else if (!hasBlock(text, AGENT_TOOLS)) text = setBlock(text, AGENT_TOOLS, got.tools);
    }
    if (t.skills) text = setBlock(text, SKILLS, a.skills.length ? (got.skills[a.id] ?? "") : "");
    if (text === was) return;
    prompts[a.id] = text;
    ids.push(a.id);
    names.push(a.name.trim() || a.id);
  });
  if (ids.length === 0) return;
  useStore.getState().setPrompts(prompts);
  // With several agents the button opens the first one (parents come first); the others are a click away on the canvas.
  useToast.getState().show(told(names), "info", { label: "Show", run: () => showPrompt(now.name, ids[0]) });
}

/** Start watching edits. Returns what stops it. */
export const startPromptSync = () => onEdit(edited);
