// Mirrors family.json (schema v1). Tool lists are never stored.
export interface McpEntry {
  id: string;
  managedBy: "harness" | "external";
  transport?: "http" | "stdio"; // not set when external
  command?: string; // harness only: the program that starts the server (node, python3, npx, uvx ...)
  args?: string[]; // harness only: its arguments, one each, with no shell
  cwd?: string; // harness only: the folder mcps/<agent>/<cwd>/ it runs in and ships with; without one it runs in the family folder
  url?: string; // not set for stdio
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
  toolAliases?: Record<string, string>;
}

export interface Skill {
  id: string;
  env?: string[]; // names of the environment variables its scripts need
  envValues?: Record<string, string>; // UI only: the values the editor knows; they are kept in the keys folder, never in family.json
  envStored?: string[]; // UI only: the names that have a value the editor has not seen
}

/** Of an agent: when `event` happens to it, run the command `action` (with sh -c). */
export interface Hook {
  id: string; // names the hook within its agent; its environment variable values are kept under it
  event: string;
  action: string; // the command
  cwd?: string; // the folder hooks/<agent>/<cwd>/ it runs in and ships with; without one it runs in the family folder
  env?: string[]; // names of the environment variables the command needs
  envValues?: Record<string, string>; // UI only: the values the editor knows; they are kept in the keys folder, never in family.json
  envStored?: string[]; // UI only: the names that have a value the editor has not seen
}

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
}

/** The open draft. `name` is <owner>_<repo>, the folder name; it is UI only and never in family.json. */
export interface Family {
  $schema: string;
  schemaVersion: 1;
  name: string;
  familyVersion: string; // read-only here: the backend raises it when a saved family is saved again
  agents: Agent;
}
