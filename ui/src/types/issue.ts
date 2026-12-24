/** One problem, or piece of advice, about a family, and where it is (the backend's Issue). */
export interface Issue {
  severity: "error" | "warning";
  message: string;
  // "settings": a runtime setting of this device (see state/configuration.ts), never a family.json problem
  kind: "family" | "agent" | "mcp" | "skill" | "hook" | "settings";
  agentId?: string; // the agent, for an agent and for the MCP servers, skills and hooks it has
  itemId?: string; // the MCP server, skill or hook
  field?: string; // its field as family.json names it ("command", "serverEnv", ...); "folder" for the folder of a skill
  name?: string; // for a list of names (serverEnv, clientHeaders, env): which one
}
