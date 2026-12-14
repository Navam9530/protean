/** The blocks Protean keeps in an agent's prompt, as text: the sub-agents it can call, the tools for
 * working with them, and its skills. The sub-agents block is built here from what the UI already
 * has; the other two come from the backend (family/prompt_sections.py), which also has the tag
 * names. A block sits in its own tag, so it can be found again. */
import type { Agent } from "../types/family";

export const SUB_AGENTS = "sub_agents";
export const AGENT_TOOLS = "agent_tools";
export const SKILLS = "skills";

const oneLine = (s: string) => s.replace(/\s+/g, " ").trim();

/** One line per sub-agent, by its name (a parent calls them by name); "" when there are none. */
export function subAgentsBlock(agent: Agent): string {
  if (agent["sub-agents"].length === 0) return "";
  const lines = agent["sub-agents"].map((c) => {
    const name = oneLine(c.name) || c.id;
    const what = oneLine(c.description);
    return what ? `- ${name}: ${what}` : `- ${name}`;
  });
  return `<${SUB_AGENTS}>\nYou can delegate work to these sub-agents:\n${lines.join("\n")}\n</${SUB_AGENTS}>`;
}

/** What the skills block lists. When it changes, the block is out of date. */
export const skillsKey = (agent: Agent) => agent.skills.map((s) => s.id).join(",");

const find = (prompt: string, tag: string) => new RegExp(`<${tag}>[\\s\\S]*?</${tag}>`).exec(prompt);

export const hasBlock = (prompt: string, tag: string) => find(prompt, tag) !== null;

/** Put `block` into the prompt: in place of the block that is there, at the end when there is none
 * yet, or (an empty `block`) take it out. The rest of the text stays as it is. */
export function setBlock(prompt: string, tag: string, block: string): string {
  const found = find(prompt, tag);
  if (!found) {
    if (!block) return prompt;
    const text = prompt.trimEnd();
    return text ? `${text}\n\n${block}` : block;
  }
  const before = prompt.slice(0, found.index);
  const after = prompt.slice(found.index + found[0].length);
  if (block) return before + block + after;
  const [head, tail] = [before.trimEnd(), after.replace(/^(?:[ \t]*\r?\n)+/, "")];
  return head && tail ? `${head}\n\n${tail}` : head || tail;
}
