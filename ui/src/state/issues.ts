import type { Family } from "../types/family";
import type { Issue } from "../types/issue";
import { findAgent } from "./tree";

type Level = "error" | "warning";

/** The worst level among the issues: an error, else a warning, else none. */
export const worst = (issues: Issue[]): Level | null =>
  issues.some((i) => i.severity === "error") ? "error" : issues.length > 0 ? "warning" : null;

/** What is wrong with an agent: itself, the MCP servers it has, its skills, its hooks, and this
 * device's runtime settings for it. */
export const ofAgent = (issues: Issue[], agentId: string) =>
  issues.filter(
    (i) => (i.kind === "agent" || i.kind === "mcp" || i.kind === "skill" || i.kind === "hook" || i.kind === "settings") && i.agentId === agentId,
  );

/** What is wrong with one MCP server, skill or hook. */
export const ofItem = (issues: Issue[], kind: Issue["kind"], itemId: string) =>
  issues.filter((i) => i.kind === kind && i.itemId === itemId);

/** What is wrong with one field and, for a list of names, with one name of it. */
export const ofField = (issues: Issue[], field: string, name?: string) =>
  issues.filter((i) => i.field === field && (name === undefined || i.name === name));

/** The class a field gets: red for an error, amber for advice. */
export const mark = (issues: Issue[]) => {
  const level = worst(issues);
  return level === "error" ? "error" : level === "warning" ? "todo" : "";
};

/** What a person sees: the message as a sentence. */
export const sentence = (text: string) => (text ? text[0].toUpperCase() + text.slice(1) : text);

const FIELD: Record<string, string> = {
  name: "Name", id: "ID", description: "Description", prompt: "Prompt", "sub-agents": "Sub-agents",
  transport: "Transport", command: "Command", args: "Arguments", url: "URL", port: "Port", path: "Path", scope: "Scope", wait: "Wait", folder: "Folder",
  serverEnv: "Server environment variable", clientHeaders: "Client header", disabledTools: "Disabled tools",
  toolAliases: "Tool aliases", env: "Environment variable", action: "Command", cwd: "Folder", event: "Event",
  oauth: "Sign-in", headersHelper: "Headers command",
  connectionId: "Connection", model: "Model", contextWindow: "Context window", toolBudgetPct: "Tool budget",
  compactionPct: "Compaction", maxActiveInstances: "Max active", maxBackgroundInstances: "Max background",
  bashTimeoutSeconds: "Bash timeout", timeout: "Tool call timeout",
};

/** Where an issue is, in words: "Reviewer › MCP files › Server environment variable FILES_ROOT". */
export function where(issue: Issue, family: Family | null): string {
  const parts: string[] = [];
  if (issue.kind === "family") parts.push("Family");
  else {
    const agent = issue.agentId && family ? findAgent(family.agents, issue.agentId) : null;
    parts.push(agent?.name || issue.agentId || "Agent");
    if (issue.kind === "mcp") parts.push(`MCP ${issue.itemId ?? ""}`.trim());
    if (issue.kind === "skill") parts.push(`Skill ${issue.itemId ?? ""}`.trim());
    if (issue.kind === "hook") parts.push(`Hook ${issue.itemId ?? ""}`.trim());
    if (issue.kind === "settings" && issue.itemId) parts.push(`MCP ${issue.itemId}`);
  }
  if (issue.field) parts.push(`${FIELD[issue.field] ?? issue.field}${issue.name ? ` ${issue.name}` : ""}`);
  return parts.join(" › ");
}
