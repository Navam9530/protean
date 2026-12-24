/** The drafts and families endpoints, and the translation between the backend's document
 * (family.json + prompts by agent id) and the UI's family (prompt on each agent). */
import { api, folderForm, pickable, stream, type OnEvent } from "./api";
import { layout, walk } from "./state/tree";
import type { Agent, Family } from "./types/family";
import type { Issue } from "./types/issue";

export interface FamilySummary {
  name: string; description: string; familyVersion: string; updatedAt: number; agentCount: number;
  family: Record<string, any>; chatCount: number; accessedAt: number; size: number; // for the card: its minimap and facts
  publishedFamilyVersion: string | null; // the familyVersion last pushed to GitHub by Protean
  listed: boolean; // the published repo is in the marketplace
}
export interface DraftSummary {
  name: string; description: string; familyVersion: string; updatedAt: number; agentCount: number;
  family: Record<string, any>; chatCount: number; accessedAt: number; size: number;
  editing: boolean; // a saved family of this name exists: these are unsaved changes to it
}
/** The values of one MCP server. Sent: a name with a value is set, one sent empty is cleared, one left out keeps what is stored;
 * `oauthClientSecret` null keeps it, "" clears it. */
export interface McpValues { clientHeaders: Record<string, string>; serverEnv: Record<string, string>; oauthClientSecret?: string | null }
/** What the editor sends with an autosave: only the values it knows, by agent id, then MCP id, skill id or hook id. */
export interface Secrets {
  mcps: Record<string, Record<string, McpValues>>;
  skills: Record<string, Record<string, Record<string, string>>>; // a skill's environment variables
  hooks: Record<string, Record<string, Record<string, string>>>; // a hook's environment variables
}
/** What a draft or a family answers with: which names have a value, never the values (see `askMcpValues`). */
export interface Stored {
  mcps: Record<string, Record<string, { clientHeaders: string[]; serverEnv: string[]; oauthClientSecret: boolean }>>;
  skills: Record<string, Record<string, string[]>>;
  hooks: Record<string, Record<string, string[]>>;
}
export interface DraftOut { name: string; updatedAt: number; family: Record<string, any>; prompts: Record<string, string>; stored: Stored; issues: Issue[] }
export type DraftSource =
  | { kind: "blank"; repo: string }
  | { kind: "family"; name: string }
  | { kind: "import"; importId: string; owner: string; repo: string };

export type Bump = "patch" | "minor" | "major";
export type ItemKind = "skills" | "mcps" | "hooks";

export const listFamilies = () => api<FamilySummary[]>("/families");
export const listDrafts = () => api<DraftSummary[]>("/drafts");
export const deleteFamily = (name: string) => api<null>(`/families/${name}`, "DELETE");
export const deleteDraft = (name: string) => api<null>(`/drafts/${name}`, "DELETE");
export const createDraft = (source: DraftSource) => api<DraftOut>("/drafts", "POST", source);
export const getDraft = (name: string) => api<DraftOut>(`/drafts/${name}`);
/** A saved family as it is on disk. Reading it creates nothing: a draft is made on the first edit. */
export const getFamily = (name: string) => api<Omit<DraftOut, "updatedAt">>(`/families/${name}`);
export const discardImport = (importId: string) => api<null>(`/imports/${importId}`, "DELETE").catch(() => null);

/** An autosave answers with the draft's new `updatedAt` and what is wrong, or worth fixing, in it now. */
export const putDraft = (name: string, f: Family, baseUpdatedAt: number | null) =>
  api<{ updatedAt: number; issues: Issue[] }>(`/drafts/${name}`, "PUT", { ...toDoc(f), baseUpdatedAt });

/** The issues of the draft as it is on disk: ask after an upload, which changes the folders. */
export const getIssues = (name: string) => api<Issue[]>(`/drafts/${name}/issues`);

/** The values of one MCP server, skill or hook: the only way to read them, one entry at a time. A draft
 * is asked where it exists (`materialized`), else the saved family. */
export type ValuesScope = "draft" | "family";
const valuesOf = (scope: ValuesScope, name: string, agentId: string, kind: "mcps" | "skills" | "hooks", itemId: string) =>
  `/values/${scope}/${name}/${agentId}/${kind}/${itemId}`;
export const askMcpValues = (scope: ValuesScope, name: string, agentId: string, mcpId: string) =>
  api<McpValues>(valuesOf(scope, name, agentId, "mcps", mcpId), "POST");
export const askSkillValues = (scope: ValuesScope, name: string, agentId: string, skillId: string) =>
  api<Record<string, string>>(valuesOf(scope, name, agentId, "skills", skillId), "POST");
export const askHookValues = (scope: ValuesScope, name: string, agentId: string, hookId: string) =>
  api<Record<string, string>>(valuesOf(scope, name, agentId, "hooks", hookId), "POST");

/** The blocks of a prompt that need the draft's folders: the tools block, and the skills block of each
 * agent in `skills` (skill ids by agent id). The skills are read from the draft's folder, so the upload comes first. */
export const getPromptSections = (name: string, skills: Record<string, string[]>) =>
  api<{ tools: string; skills: Record<string, string> }>(`/drafts/${name}/prompt-sections`, "POST", { skills });

export interface ToolParam { name: string; type: string | null; required: boolean; description: string }
export interface ToolOut { name: string; description: string; params: ToolParam[] }
export interface ToolsOut { server: string | null; tools: ToolOut[] }
/** Connect to an MCP server (starting it when Protean runs it) and list its tools, with what each takes. It reads the
 * draft as it is on disk, so the edits come first. Can take up to half a minute. */
export const listMcpTools = (scope: "draft" | "family", name: string, agentId: string, mcpId: string) =>
  api<ToolsOut>(`/mcp-tools/${scope}/${name}/${agentId}/${mcpId}`, "POST");

/** How many files were stored, and how many the picked folder had left out (see `pickable`). */
export interface Uploaded { files: number; skipped: number }

/** The folder of a skill (`itemId`: its id), or the folder an MCP server or a hook runs in (`itemId`: its `cwd`), stored at <kind>/<agent>/<itemId>/. */
export async function uploadItem(name: string, agentId: string, kind: ItemKind, itemId: string, files: File[]): Promise<Uploaded> {
  const picked = await pickable(files, "item");
  const out = await api<{ files: number }>(`/drafts/${name}/agents/${agentId}/${kind}/${itemId}`, "PUT", folderForm(picked.files));
  return { files: out.files, skipped: picked.skipped };
}

export function toFamily(out: Omit<DraftOut, "updatedAt">): Family {
  const family = structuredClone(out.family) as unknown as Family;
  family.name = out.name; // the folder's name: not part of family.json
  walk(family.agents, (a) => {
    a.prompt = out.prompts[a.id] ?? "";
    a.mcps ??= []; a.skills ??= []; a.hooks ??= []; a["sub-agents"] ??= [];
    // The values are not in the answer: the editor knows none yet, and only which names have one.
    for (const h of a.hooks) { h.envValues = {}; h.envStored = out.stored?.hooks?.[a.id]?.[h.id] ?? []; }
    for (const s of a.skills) { s.envValues = {}; s.envStored = out.stored?.skills?.[a.id]?.[s.id] ?? []; }
    for (const m of a.mcps) {
      const v = out.stored?.mcps?.[a.id]?.[m.id];
      m.clientHeaderValues = {};
      m.serverEnvValues = {};
      m.clientHeaderStored = v?.clientHeaders ?? [];
      m.serverEnvStored = v?.serverEnv ?? [];
      m.oauthClientSecretStored = v?.oauthClientSecret ?? false;
    }
    a.position = { x: 0, y: 0 }; // computed below
  });
  layout(family.agents);
  return family;
}

const empty = (v: unknown) => v == null || (Array.isArray(v) && v.length === 0) || (typeof v === "object" && !Array.isArray(v) && Object.keys(v as object).length === 0);
/** An optional key with nothing in it is left out of family.json, not written empty. The mandatory
 * ones (an agent's name and description, an MCP server's id and the like) are text, so they stay. */
function leaveOutEmpty(a: Agent) {
  a["sub-agents"].forEach(leaveOutEmpty); // the children first: the walk needs their lists
  const drop = (o: object, ...keys: string[]) => { for (const k of keys) if (empty((o as Record<string, unknown>)[k])) delete (o as Record<string, unknown>)[k]; };
  for (const m of a.mcps) drop(m, "clientHeaders", "serverEnv", "args", "disabledTools", "toolAliases", "oauth", "headersHelper", "cwd");
  for (const s of a.skills) drop(s, "env");
  for (const h of a.hooks) drop(h, "env", "cwd");
  drop(a, "mcps", "skills", "hooks", "sub-agents");
}

/** Every agent gets a prompt file, even an empty one: a saved family needs one for each. */
function toDoc(f: Family): { family: Omit<Family, "name">; prompts: Record<string, string>; secrets: Secrets } {
  const family: Partial<Family> = structuredClone(f);
  delete family.name;
  const prompts: Record<string, string> = {};
  const secrets: Secrets = { mcps: {}, skills: {}, hooks: {} };
  walk(family.agents!, (a: Agent) => {
    prompts[a.id] = a.prompt ?? ""; delete a.prompt; delete (a as Partial<Agent>).position;
    for (const h of a.hooks) { // a hook's values are kept under its agent and its id
      if (h.env?.length) (secrets.hooks[a.id] ??= {})[h.id] = h.envValues ?? {};
      delete h.envValues; delete h.envStored;
      if (!h.cwd) delete h.cwd; // no folder chosen
    }
    for (const s of a.skills) {
      if (s.env?.length) (secrets.skills[a.id] ??= {})[s.id] = s.envValues ?? {};
      delete s.envValues; delete s.envStored;
    }
    for (const m of a.mcps) { // the values go to the keys folder, the names stay in family.json
      if (m.clientHeaders?.length || m.serverEnv?.length || m.oauth?.clientId) {
        (secrets.mcps[a.id] ??= {})[m.id] = {
          clientHeaders: m.clientHeaderValues ?? {}, serverEnv: m.serverEnvValues ?? {}, oauthClientSecret: m.oauthClientSecretValue ?? null,
        };
      }
      delete m.clientHeaderValues; delete m.serverEnvValues; delete m.oauthClientSecretValue;
      delete m.clientHeaderStored; delete m.serverEnvStored; delete m.oauthClientSecretStored;
      if (!m.headersHelper) delete m.headersHelper;
      if (m.oauth && !m.oauth.clientId && !m.oauth.callbackPort && !m.oauth.scopes && !m.oauth.authServerMetadataUrl) delete m.oauth; // nothing set
      if (!m.args?.length) delete m.args;
      if (!m.cwd) delete m.cwd; // no folder chosen
    }
  });
  leaveOutEmpty(family.agents!);
  return { family: family as Omit<Family, "name">, prompts, secrets };
}


/** ---- merging an import into the open draft ---- */
export type Pick = "old" | "new" | { custom: string };
export type ItemPick = { drop: true } | { alias: string };
/** How to settle one agent that exists in both: fields, skills and MCP servers by id, and the folders (`cwd`) of MCP servers and hooks by name. */
export interface AgentResolution {
  fields: Record<string, Pick>; skills: Record<string, ItemPick>; mcps: Record<string, ItemPick>;
  mcpFolders: Record<string, ItemPick>; hookFolders: Record<string, ItemPick>;
}
export interface AgentConflict {
  agentId: string; importedId: string;
  fields: { field: string; old: unknown; new: unknown }[];
  skills: string[]; mcps: string[]; mcpFolders: string[]; hookFolders: string[];
}
export interface MergePreview {
  added: string[]; merged: string[]; conflicts: AgentConflict[]; renamed: Record<string, string>; warnings: string[];
}
export type MergeMode = "append" | "merge";
export const previewMerge = (name: string, importId: string, parentId: string, mode: MergeMode) =>
  api<MergePreview>(`/drafts/${name}/merge/preview`, "POST", { importId, parentId, mode });
export const mergeImport = (name: string, importId: string, parentId: string, mode: MergeMode, resolutions: Record<string, AgentResolution>) =>
  api<DraftOut>(`/drafts/${name}/merge`, "POST", { importId, parentId, mode, resolutions });

/** What the publish form starts from: the saved family's own README and LICENSE kind. */
export interface FamilyFiles { description: string; readme: string; license: "mit" | "apache-2.0" | "other" | null }
export const getFamilyFiles = (name: string) => api<FamilyFiles>(`/families/${name}/publish`);

/** Leave the marketplace (the repo stays on GitHub) or come back. Only these two topic changes exist. */
export const unpublish = (name: string) => api<{ listed: boolean }>(`/families/${name}/publish`, "DELETE");
export const listAgain = (name: string) => api<{ listed: boolean }>(`/families/${name}/publish/topic`, "POST");

/** A skill, MCP server or hook folder needs kind, agentId and itemId (a skill's id, or the cwd of the server or hook). */
export interface RevealTarget { scope: "family" | "draft"; name: string; kind?: ItemKind; agentId?: string; itemId?: string }
/** Ask the backend to open a folder in the system file manager (a browser page cannot). */
export const revealFolder = (target: RevealTarget) => api<null>("/reveal", "POST", target);


/** ---- signing in to an MCP server (OAuth) ---- */
export type SignInScope = "draft" | "family";
/** Where the sign-in stands, from what is kept: the server is not asked. */
export interface SignInStatus { state: "signed-out" | "signed-in" | "expired"; scope: string | null; expiresAt: number | null }
/** The first event of any sign-in: where the person is to go, and where the browser comes back to. */
export interface SignInAddress { authorizationUrl: string; redirectUri: string }
/** The first event of signing in to an MCP server. */
export interface SignInStep extends SignInAddress { scope: string | null; server: string }
export interface SignedIn { state: SignInStatus["state"]; scope: string | null; expiresAt: number | null; tools: number }
const signInPath = (scope: SignInScope, name: string, agentId: string, mcpId: string) => `/oauth/${scope}/${name}/${agentId}/${mcpId}`;
export const signInStatus = (scope: SignInScope, name: string, agentId: string, mcpId: string) =>
  api<SignInStatus>(signInPath(scope, name, agentId, mcpId));
/** Sign in: `onEvent` gets `url` (open it), and the promise ends with the result. Aborting `signal` ends the sign-in. */
export const signIn = (scope: SignInScope, name: string, agentId: string, mcpId: string, onEvent: OnEvent, signal: AbortSignal) =>
  stream<SignedIn>(`${signInPath(scope, name, agentId, mcpId)}/sign-in`, undefined, onEvent, signal);
/** For when the browser could not reach Protean: the address it ended at. */
export const pasteSignIn = (scope: SignInScope, name: string, agentId: string, mcpId: string, url: string) =>
  api<null>(`${signInPath(scope, name, agentId, mcpId)}/callback`, "POST", { url });
export const signOut = (scope: SignInScope, name: string, agentId: string, mcpId: string) =>
  api<null>(signInPath(scope, name, agentId, mcpId), "DELETE");

/** ---- the keys and sign-ins of the model providers (src/protean/models) ---- */
export type Provider = "anthropic" | "openai" | "google";
export type Effort = "low" | "medium" | "high" | "xhigh" | "max";
/** What the UI sees of a connection: what it is, never what it holds. */
export interface Connection {
  id: string; provider: Provider; label: string; type: "apiKey" | "oauth";
  baseUrl?: string; // an OpenAI key for an OpenAI-compatible service
  email?: string; expiresAt?: number; background?: boolean; // a sign-in
  ended?: boolean; // a sign-in with no tokens: OpenAI would not renew them, or the person signed out
  signedOut?: boolean; // ...and it was the person: the account is kept, so signing in again makes no new client
  default: boolean; // the model an agent uses when it has none of its own
  defaultModel?: string;
  defaultEffort?: Effort;
  modelDeprecated?: boolean; // said only when `defaultModel` is deprecated
}
export interface NewKey { provider: Provider; label: string; key: string; baseUrl?: string }
/** What to change: what is left out stays, and `baseUrl: null` takes the address away. A sign-in has only
 * `label`, `background` and the default-model fields to change. `default: true` makes this the connection
 * an agent uses when it has none of its own (and clears `default` on whichever connection had it). */
export interface ChangeKey {
  label?: string; key?: string; baseUrl?: string | null; background?: boolean;
  default?: boolean; defaultModel?: string; defaultEffort?: Effort | null;
}

export const listConnections = () => api<Connection[]>("/models");
export const addKey = (body: NewKey) => api<Connection>("/models", "POST", body);
/** Answers with every connection: making one the default changes another one too. */
export const changeKey = (id: string, body: ChangeKey) => api<Connection[]>(`/models/${id}`, "PATCH", body);
/** Forget a connection. `{ revoked: false }` when it was a sign-in that OpenAI did not confirm the end of
 * (nothing, null, when there is nothing to tell). */
export const deleteConnection = (id: string) => api<{ revoked: boolean } | null>(`/models/${id}`, "DELETE");
/** Sign out of ChatGPT on this device: the sign-in stays, as the account it was, with no tokens. `revoked`:
 * whether OpenAI confirmed that it ended. */
export const signOutConnection = (id: string) =>
  api<{ connection: Connection; revoked: boolean }>(`/models/${id}/sign-out`, "POST");
/** The key itself: the one place it comes out, and only when asked. */
export const askKey = (id: string) => api<{ key: string }>(`/models/${id}/key`, "POST").then((r) => r.key);

/** ---- the model names to suggest for each provider (src/protean/models/catalogue.py) ---- */
export type Catalogue = Partial<Record<Provider, string[]>>;
export const getCatalogue = () => api<Catalogue>("/models/catalogue");

/** ---- signing in with ChatGPT (src/protean/models/chatgpt.py) ---- */
/** `connectionId`: sign in again the connection that has it, which keeps its id. `background`: the person
 * agrees that runs in the background (jobs, hooks) may use the plan. `label` left out: ChatGPT (and the email). */
export interface ChatgptRequest { label?: string; background?: boolean; connectionId?: string }
/** Sign in: `onEvent` gets `url` (open it), and the promise ends with the connection that was saved. Aborting
 * `signal` ends the sign-in. */
export const chatgptSignIn = (body: ChatgptRequest, onEvent: OnEvent, signal: AbortSignal) =>
  stream<{ connection: Connection }>("/models/openai/chatgpt/sign-in", body, onEvent, signal).then((r) => r.connection);
/** For when the browser could not reach Protean: the address it ended at. */
export const pasteChatgpt = (url: string) => api<null>("/models/openai/chatgpt/callback", "POST", { url });

/** ---- this device's runtime settings for an agent (src/protean/configuration) ----
 * Never in family.json, never published: only this device's own choice for this agent in this family. */
export type Source = "stored" | "default";
export interface Resolved<T> { value: T; source: Source }
/** What was changed for one agent: every field optional (absent = use the default). Sent whole on a PUT:
 * a field left out goes back to its default. */
export interface AgentConfig {
  connectionId?: string; model?: string; contextWindow?: number; effort?: Effort;
  compactionPct?: number; summarizationPrompt?: string; color?: string;
  maxActiveInstances?: number; maxBackgroundInstances?: number;
  bash?: boolean; bashTimeoutSeconds?: number; toolBudgetPct?: number;
  mcpTimeouts?: Record<string, number>; // MCP server id -> seconds per tool call
}
/** `AgentConfig` resolved to real values. `effort` is null for a model that cannot reason (nothing to
 * choose). `bashLocked`: why `bash` cannot be turned off right now (the agent has skills), or null. */
export interface Effective {
  connectionId: Resolved<string | null>; model: Resolved<string | null>; contextWindow: Resolved<number | null>;
  effort: Resolved<Effort> | null;
  compactionPct: Resolved<number>; compactionTokens: number | null;
  summarizationPrompt: Resolved<string>; color: Resolved<string>;
  maxActiveInstances: Resolved<number>; maxBackgroundInstances: Resolved<number>;
  bash: Resolved<boolean>; bashLocked: string | null; bashTimeoutSeconds: Resolved<number>;
  toolBudgetPct: Resolved<number>; toolBudgetTokens: number | null; mcpTimeouts: Record<string, number>;
  knownModel: boolean; modelDeprecated: boolean;
}
export interface Usage { direct: Record<string, number>; viaDefault: Record<string, number> }

/** Said to the person next to every field here: it never leaves this device. */
export const RUNTIME_INFO = "Never published: this is a setting of your own device, for this agent in this family.";

export const getConfiguration = (family: string) => api<Record<string, Effective>>(`/configuration/families/${family}`);
export const setAgentConfiguration = (family: string, agentId: string, body: AgentConfig) =>
  api<Effective>(`/configuration/families/${family}/agents/${agentId}`, "PUT", body);
/** By family name, then agent id: the colour its planet and its card picture both use. Assigns one, once,
 * to any agent that has none yet. */
export const getColors = () => api<Record<string, Record<string, string>>>("/configuration/colors");
export const getConnectionUsage = (connectionId: string) => api<Usage>(`/configuration/usage/${connectionId}`);
