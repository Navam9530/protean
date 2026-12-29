// Mirrors family.json (schema v1). Tool lists are never stored.
// `key` and the `...Origin` maps are UI only: they say which thing is which after a rename, so that
// the autosave can tell the backend where its kept values are now (see movesBetween in backend.ts).
/** Name -> what it was called when it was first known. A name not listed was never renamed. */
export type Origin = Record<string, string>;
/** Who shares one running copy of a server Protean starts. */
export type McpScope = "instance" | "chat" | "all";
export interface McpEntry {
  key?: string;
  clientHeaderOrigin?: Origin;
  serverEnvOrigin?: Origin;
  id: string;
  managedBy: "harness" | "external";
  transport?: "http" | "stdio"; // not set when external
  command?: string; // harness only: the program that starts the server (node, python3, npx, uvx ...)
  args?: string[]; // harness only: its arguments, one each, with no shell
  cwd?: string; // harness only: the folder mcps/<agent>/<cwd>/ it runs in and ships with; without one it runs in the family folder
  url?: string; // external only
  port?: number; // harness http only: a fixed one; without it Protean picks a free one at each start
  path?: string; // harness http only: of its endpoint
  scope?: McpScope; // harness only
  clientHeaders?: string[]; // not set for stdio
  serverEnv?: string[]; // not set when external
  /** How to sign in (OAuth), for a server that wants it and does not register clients by itself; http only. */
  oauth?: { clientId?: string; callbackPort?: number; scopes?: string; authServerMetadataUrl?: string };
  headersHelper?: string; // http only: a command that prints the headers to send, as a JSON object
  // Their values. UI only: the backend keeps them in the keys folder, never in family.json, and never
  // answers with them unless asked. These hold only the values the editor knows (typed, or asked for).
  clientHeaderValues?: Record<string, string>;
  serverEnvValues?: Record<string, string>;
  oauthClientSecretValue?: string; // the secret of the client in `oauth.clientId`: undefined = not known, "" = cleared
  // UI only: the names that have a value the backend keeps and the editor has not seen.
  clientHeaderStored?: string[];
  serverEnvStored?: string[];
  oauthClientSecretStored?: boolean;
  disabledTools?: string[];
  timeout?: number; // UI only: this device's seconds per tool call; travels with the agent's runtime settings
  toolAliases?: Record<string, string>;
}

export interface Skill {
  key?: string;
  envOrigin?: Origin;
  id: string;
  env?: string[]; // names of the environment variables its scripts need
  envValues?: Record<string, string>; // UI only: the values the editor knows; they are kept in the keys folder, never in family.json
  envStored?: string[]; // UI only: the names that have a value the editor has not seen
}

/** Of an agent: when `event` happens to it, run the command `action` (with sh -c). */
export interface Hook {
  key?: string;
  envOrigin?: Origin;
  id: string; // names the hook within its agent; its environment variable values are kept under it
  event: string;
  action: string; // the command
  cwd?: string; // the folder hooks/<agent>/<cwd>/ it runs in and ships with; without one it runs in the family folder
  env?: string[]; // names of the environment variables the command needs
  wait?: boolean; // the agent takes no next step until the hook has finished
  envValues?: Record<string, string>; // UI only: the values the editor knows; they are kept in the keys folder, never in family.json
  envStored?: string[]; // UI only: the names that have a value the editor has not seen
}

/** This device's own settings for an agent: only what the person changed. */
export interface AgentSettings {
  connectionId?: string; model?: string; contextWindow?: number; effort?: Effort;
  compactionPct?: number; summarizationPrompt?: string; color?: string;
  maxActiveInstances?: number; maxBackgroundInstances?: number;
  bash?: boolean; bashTimeoutSeconds?: number; toolBudgetPct?: number;
}

export type Effort = "low" | "medium" | "high" | "xhigh" | "max";

export interface Agent {
  id: string;
  name: string;
  description: string;
  /** UI only: computed by the canvas layout, never stored in family.json. */
  position: { x: number; y: number };
  mcps: McpEntry[];
  skills: Skill[];
  hooks: Hook[]; // run in the order listed, for each event of this agent
  "sub-agents": Agent[];
  /** Lives in prompts/<id>.md, not in family.json. */
  prompt?: string;
  /** Lives on this device (~/.protean/configuration), never in family.json. */
  runtime?: AgentSettings;
}

/** The open draft. `name` is <owner>_<repo>, the folder name; it is UI only and never in family.json. */
export interface Family {
  $schema: string;
  schemaVersion: 1;
  name: string;
  familyVersion: string; // read-only here: the backend raises it when a saved family is saved again
  agents: Agent;
}
