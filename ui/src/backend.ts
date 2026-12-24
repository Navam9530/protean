/** The backend's endpoints, and the translation between the backend's document
 * (family.json + prompts by agent id) and the UI's family (prompt on each agent). */
import { api, folderForm, pickable, stream, type OnEvent } from "./api";
import { layout, walk } from "./state/tree";
import type { Agent, AgentSettings, Effort, Family, Origin } from "./types/family";
import type { Issue } from "./types/issue";

/** An agent of the picture on a family card: its place in the tree and its colour. */
export interface TreeNode { id: string; color: string; "sub-agents": TreeNode[] }
/** What a card on the home screen shows. */
export interface CardFields {
  name: string; tree: TreeNode; rootName: string; description: string; familyVersion: string;
  updatedAt: number; agentCount: number; chatCount: number; accessedAt: number; size: number;
}
export interface FamilySummary extends CardFields {
  publishedFamilyVersion: string | null; // the familyVersion last pushed to GitHub by Protean
  listed: boolean; // the published repo is in the marketplace
  unsaved: boolean; // a draft edits it: the card shows the draft's picture and numbers
}
export type DraftSummary = CardFields;
/** The values of one MCP server. Sent: a name with a value is set, one sent empty is cleared, one left out keeps what is stored;
 * `oauthClientSecret` null keeps it, "" clears it. */
export interface McpValues { clientHeaders: Record<string, string>; serverEnv: Record<string, string>; oauthClientSecret?: string | null }
/** What the editor sends with an autosave: only the values it knows, by agent id, then MCP id, skill id or hook id. */
export interface Secrets {
  mcps: Record<string, Record<string, McpValues>>;
  skills: Record<string, Record<string, Record<string, string>>>; // a skill's environment variables
  hooks: Record<string, Record<string, Record<string, string>>>; // a hook's environment variables
}
/** What a draft or a family answers with: which names have a value, never the values (see `askMcpHeader` and the others). */
export interface Stored {
  mcps: Record<string, Record<string, { clientHeaders: string[]; serverEnv: string[]; oauthClientSecret: boolean }>>;
  skills: Record<string, Record<string, string[]>>;
  hooks: Record<string, Record<string, string[]>>;
}
/** As it is stored and sent: the settings, and the tool call timeouts by MCP server id. */
export type SentSettings = AgentSettings & { mcpTimeouts?: Record<string, number> };
/** What an agent runs with, as only the backend can work out. `connectionId`, `model` and `contextWindow`
 * are the ones in use (the person's or the default), null when there is none. `efforts` is empty for a
 * model that cannot reason. `bashLocked`: why Bash cannot be turned off, or null. */
export interface AgentInfo {
  connectionId: string | null; model: string | null; contextWindow: number | null;
  knownModel: boolean; modelDeprecated: boolean; defaultEffort: Effort; efforts: Effort[];
  compactionTokens: number | null; toolBudgetTokens: number | null; bashLocked: string | null; color: string;
}
/** The backend's defaults and choices: the editor has none of its own. A new agent, server or hook is a
 * copy of the ones here, with its id numbered. */
export interface Editor {
  runtime: {
    compactionPct: number; maxActiveInstances: number; maxBackgroundInstances: number; bash: boolean;
    bashTimeoutSeconds: number; toolBudgetPct: number; mcpTimeoutSeconds: number; summarizationPrompt: string;
  };
  newAgent: { id: string; name: string; description: string };
  newMcp: { id: string; managedBy: "harness" | "external"; url: string; clientHeaders: string[] };
  newHarnessMcp: { transport: "http" | "stdio"; command: string };
  newHook: { id: string; event: string; action: string };
  hookEvents: string[];
}
/** A connection as an agent chooses it. */
export interface ConnectionChoice { id: string; label: string; provider: Provider; default: boolean }
/** Where the sign-in to an MCP server stands, from what is kept: the server is not asked. */
export interface SignInStatus { state: "signed-out" | "signed-in" | "expired"; scope: string | null }
export type SignIns = Record<string, Record<string, SignInStatus>>; // by agent id, then MCP server id
export type Suggestions = Partial<Record<Provider, string[]>>; // model names
export interface FamilyOut {
  name: string; updatedAt: number | null; // a draft's; null for a saved family with no draft
  family: Record<string, any>; prompts: Record<string, string>; stored: Stored; issues: Issue[];
  settings: Record<string, SentSettings>; agents: Record<string, AgentInfo>; editor: Editor;
  connections: ConnectionChoice[]; models: Suggestions; signIn: SignIns;
  defaultBump?: Bump | null; // drafts only; null: a first save keeps its version
}
export type DraftSource =
  | { kind: "blank"; repo: string }
  | { kind: "family"; name: string }
  | { kind: "import"; importId: string; owner: string; repo: string };

export type Bump = "patch" | "minor" | "major";
export type ItemKind = "skills" | "mcps" | "hooks";

/** The home screen: saved families, and the drafts that are not an edit of one of them. */
export const listHome = () => api<{ families: FamilySummary[]; drafts: DraftSummary[] }>("/families");
export const deleteFamily = (name: string) => api<null>(`/families/${name}`, "DELETE");
export const deleteDraft = (name: string) => api<null>(`/drafts/${name}`, "DELETE");
export const createDraft = (source: DraftSource) => api<FamilyOut>("/drafts", "POST", source);
/** The current copy of a family: its draft when there is one, else the saved family as it is on
 * disk. Reading creates nothing: a draft is made on the first edit. */
export const getFamily = (name: string) => api<FamilyOut>(`/families/${name}`);
export const discardImport = (importId: string) => api<null>(`/imports/${importId}`, "DELETE").catch(() => null);

/** An autosave answers with the draft's new `updatedAt` and what is wrong, or worth fixing, in it now. */
export const putDraft = (name: string, f: Family, baseUpdatedAt: number | null, saved: Family | null) =>
  api<{ updatedAt: number; issues: Issue[]; agents: Record<string, AgentInfo>; signIn: SignIns }>(`/drafts/${name}`, "PUT", { ...toDoc(f), baseUpdatedAt, moves: saved ? movesBetween(saved, f) : [] });

/** The values of one MCP server, skill or hook: the only way to read them, one entry at a time. A draft
 * is asked where it exists (`materialized`), else the saved family. */
const item = (name: string, agentId: string, kind: ItemKind, itemId: string) => `/families/${name}/agents/${agentId}/${kind}/${itemId}`;
/** One group of one entry's values, name -> value: what an eye button asks for, and no more. A skill
 * or hook has only "env". */
export type ValueGroup = "headers" | "env" | "oauth";
const value = (name: string, agentId: string, kind: ItemKind, itemId: string, group: ValueGroup, key: string) =>
  api<{ value: string | null }>(`${item(name, agentId, kind, itemId)}/values/${group}/${encodeURIComponent(key)}`, "POST").then((r) => r.value);
export const askMcpHeader = (name: string, agentId: string, mcpId: string, key: string) => value(name, agentId, "mcps", mcpId, "headers", key);
export const askMcpEnv = (name: string, agentId: string, mcpId: string, key: string) => value(name, agentId, "mcps", mcpId, "env", key);
export const askMcpClientSecret = (name: string, agentId: string, mcpId: string) => value(name, agentId, "mcps", mcpId, "oauth", "clientSecret");
export const askSkillValue = (name: string, agentId: string, skillId: string, key: string) => value(name, agentId, "skills", skillId, "env", key);
export const askHookValue = (name: string, agentId: string, hookId: string, key: string) => value(name, agentId, "hooks", hookId, "env", key);

/** The blocks of a prompt that need the draft's folders: the tools block, and the skills block of each
 * agent in `skills` (skill ids by agent id). The skills are read from the draft's folder, so the upload comes first. */
export const getPromptSections = (name: string, skills: Record<string, string[]>) =>
  api<{ tools: string; skills: Record<string, string> }>(`/drafts/${name}/prompt-sections`, "POST", { skills });

export interface ToolParam { name: string; type: string | null; required: boolean; description: string }
export interface ToolOut { name: string; description: string; params: ToolParam[] }
export interface ToolsOut { server: string | null; tools: ToolOut[] }
/** Connect to an MCP server (starting it when Protean runs it) and list its tools, with what each takes. It reads the
 * draft as it is on disk, so the edits come first. Can take up to half a minute. */
export const listMcpTools = (name: string, agentId: string, mcpId: string) =>
  api<ToolsOut>(`${item(name, agentId, "mcps", mcpId)}/tools`, "POST");

/** How many files were stored, and how many the picked folder had left out (see `pickable`). */
export interface Uploaded { files: number; skipped: number; issues: Issue[] } // issues: the draft as it is now

/** The folder of a skill (`itemId`: its id), or the folder an MCP server or a hook runs in (`itemId`: its `cwd`), stored at <kind>/<agent>/<itemId>/. */
export async function uploadItem(name: string, agentId: string, kind: ItemKind, itemId: string, files: File[]): Promise<Uploaded> {
  const picked = await pickable(files, "item");
  const out = await api<{ files: number; issues: Issue[] }>(`/drafts/${name}/agents/${agentId}/${kind}/${itemId}`, "PUT", folderForm(picked.files));
  return { ...out, skipped: picked.skipped };
}

export function toFamily(out: FamilyOut): Family {
  const family = structuredClone(out.family) as unknown as Family;
  family.name = out.name; // the folder's name: not part of family.json
  walk(family.agents, (a) => {
    a.prompt = out.prompts[a.id] ?? "";
    a.mcps ??= []; a.skills ??= []; a.hooks ??= []; a["sub-agents"] ??= [];
    // The values are not in the answer: the editor knows none yet, and only which names have one.
    for (const h of a.hooks) { h.key = `${a.id}/hooks/${h.id}`; h.envValues = {}; h.envStored = out.stored?.hooks?.[a.id]?.[h.id] ?? []; }
    for (const s of a.skills) { s.key = `${a.id}/skills/${s.id}`; s.envValues = {}; s.envStored = out.stored?.skills?.[a.id]?.[s.id] ?? []; }
    for (const m of a.mcps) {
      const v = out.stored?.mcps?.[a.id]?.[m.id];
      m.key = `${a.id}/mcps/${m.id}`;
      m.clientHeaderValues = {};
      m.serverEnvValues = {};
      m.clientHeaderStored = v?.clientHeaders ?? [];
      m.serverEnvStored = v?.serverEnv ?? [];
      m.oauthClientSecretStored = v?.oauthClientSecret ?? false;
    }
    a.position = { x: 0, y: 0 }; // computed below
    const { mcpTimeouts, ...runtime } = out.settings?.[a.id] ?? {};
    a.runtime = runtime;
    for (const m of a.mcps) m.timeout = mcpTimeouts?.[m.id];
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
function toDoc(f: Family): { family: Omit<Family, "name">; prompts: Record<string, string>; secrets: Secrets; settings: Record<string, SentSettings> } {
  const family: Partial<Family> = structuredClone(f);
  delete family.name;
  const prompts: Record<string, string> = {};
  const secrets: Secrets = { mcps: {}, skills: {}, hooks: {} };
  const settings: Record<string, SentSettings> = {};
  walk(family.agents!, (a: Agent) => {
    prompts[a.id] = a.prompt ?? ""; delete a.prompt; delete (a as Partial<Agent>).position;
    const timeouts = Object.fromEntries(a.mcps.filter((m) => m.timeout !== undefined).map((m) => [m.id, m.timeout!]));
    settings[a.id] = { ...a.runtime, ...(Object.keys(timeouts).length && { mcpTimeouts: timeouts }) };
    delete a.runtime;
    for (const m of a.mcps) delete m.timeout;
    for (const h of a.hooks) { // a hook's values are kept under its agent and its id
      if (h.env?.length) (secrets.hooks[a.id] ??= {})[h.id] = h.envValues ?? {};
      delete h.envValues; delete h.envStored; delete h.key; delete h.envOrigin;
      if (!h.cwd) delete h.cwd; // no folder chosen
    }
    for (const s of a.skills) {
      if (s.env?.length) (secrets.skills[a.id] ??= {})[s.id] = s.envValues ?? {};
      delete s.envValues; delete s.envStored; delete s.key; delete s.envOrigin;
    }
    for (const m of a.mcps) { // the values go to the keys folder, the names stay in family.json
      if (m.clientHeaders?.length || m.serverEnv?.length || m.oauth?.clientId) {
        (secrets.mcps[a.id] ??= {})[m.id] = {
          clientHeaders: m.clientHeaderValues ?? {}, serverEnv: m.serverEnvValues ?? {}, oauthClientSecret: m.oauthClientSecretValue ?? null,
        };
      }
      delete m.clientHeaderValues; delete m.serverEnvValues; delete m.oauthClientSecretValue;
      delete m.clientHeaderStored; delete m.serverEnvStored; delete m.oauthClientSecretStored;
      delete m.key; delete m.clientHeaderOrigin; delete m.serverEnvOrigin;
      if (!m.headersHelper) delete m.headersHelper;
      if (m.oauth && !m.oauth.clientId && !m.oauth.callbackPort && !m.oauth.scopes && !m.oauth.authServerMetadataUrl) delete m.oauth; // nothing set
      if (!m.args?.length) delete m.args;
      if (!m.cwd) delete m.cwd; // no folder chosen
    }
  });
  leaveOutEmpty(family.agents!);
  return { family: family as Omit<Family, "name">, prompts, secrets, settings };
}


/** An MCP server, skill or hook whose kept values are somewhere else than at the last autosave. */
export interface Move {
  kind: ItemKind; wasAgentId: string; wasItemId: string; agentId: string; itemId: string;
  names: Record<string, Record<string, string>>; // "clientHeaders", "serverEnv" or "env": new name -> old name
}

interface Kept { kind: ItemKind; agentId: string; itemId: string; names: Record<string, { list: string[]; origin: Origin }> }

/** Every server, skill and hook of the family by its `key`. */
function keptThings(f: Family): Map<string, Kept> {
  const found = new Map<string, Kept>();
  walk(f.agents, (a) => {
    const add = (kind: ItemKind, key: string | undefined, itemId: string, names: Kept["names"]) => {
      if (key) found.set(key, { kind, agentId: a.id, itemId, names });
    };
    for (const m of a.mcps) add("mcps", m.key, m.id, {
      clientHeaders: { list: m.clientHeaders ?? [], origin: m.clientHeaderOrigin ?? {} },
      serverEnv: { list: m.serverEnv ?? [], origin: m.serverEnvOrigin ?? {} },
    });
    for (const s of a.skills) add("skills", s.key, s.id, { env: { list: s.env ?? [], origin: s.envOrigin ?? {} } });
    for (const h of a.hooks) add("hooks", h.key, h.id, { env: { list: h.env ?? [], origin: h.envOrigin ?? {} } });
  });
  return found;
}

const ID = /^[a-z0-9][a-z0-9-]*$/;

/** What was renamed between `was` (as last saved) and `now`: an agent's new id moves all it has. The
 * backend takes the kept values and sign-ins along, so the editor never has to fetch them. */
export function movesBetween(was: Family, now: Family): Move[] {
  const before = keptThings(was);
  const moves: Move[] = [];
  for (const [key, is] of keptThings(now)) {
    const old = before.get(key);
    if (!old || ![old.agentId, old.itemId, is.agentId, is.itemId].every((id) => ID.test(id))) continue;
    const names: Move["names"] = {};
    for (const [field, { list, origin }] of Object.entries(is.names)) {
      const then = old.names[field];
      const called = new Map(then.list.map((n) => [then.origin[n] ?? n, n]));
      for (const name of list) {
        const previous = called.get(origin[name] ?? name);
        if (name && previous && previous !== name) (names[field] ??= {})[name] = previous;
      }
    }
    if (old.agentId !== is.agentId || old.itemId !== is.itemId || Object.keys(names).length) {
      moves.push({ kind: is.kind, wasAgentId: old.agentId, wasItemId: old.itemId, agentId: is.agentId, itemId: is.itemId, names });
    }
  }
  return moves;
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
  suggested: Record<string, string>; // the name an imported one would get if both are kept
}
export interface MergePreview {
  added: string[]; merged: string[]; conflicts: AgentConflict[]; renamed: Record<string, string>; warnings: string[];
}
export type MergeMode = "append" | "merge";
export const previewMerge = (name: string, importId: string, parentId: string, mode: MergeMode) =>
  api<MergePreview>(`/drafts/${name}/merge/preview`, "POST", { importId, parentId, mode });
export const mergeImport = (name: string, importId: string, parentId: string, mode: MergeMode, resolutions: Record<string, AgentResolution>) =>
  api<FamilyOut>(`/drafts/${name}/merge`, "POST", { importId, parentId, mode, resolutions });

/** What the publish form starts from: the saved family's own README and LICENSE kind. */
export interface FamilyFiles { description: string; readme: string; license: "mit" | "apache-2.0" | "other" | null }
export const getFamilyFiles = (name: string) => api<FamilyFiles>(`/families/${name}/publish`);

/** Leave the marketplace (the repo stays on GitHub). Publishing again lists it. */
export const unpublish = (name: string) => api<{ listed: boolean }>(`/families/${name}/publish`, "DELETE");

/** A skill, MCP server or hook folder needs kind, agentId and itemId (a skill's id, or the cwd of the server or hook). */
export interface RevealTarget { name: string; kind?: ItemKind; agentId?: string; itemId?: string }
/** Ask the backend to open a folder in the system file manager (a browser page cannot). */
export const revealFolder = ({ name, ...folder }: RevealTarget) => api<null>(`/families/${name}/reveal`, "POST", folder);


/** ---- signing in to an MCP server (OAuth) ---- */
/** The first event of any sign-in: where the person is to go, and where the browser comes back to. */
export interface SignInAddress { authorizationUrl: string; redirectUri: string }
/** The first event of signing in to an MCP server. */
export interface SignInStep extends SignInAddress { scope: string | null; server: string }
export interface SignedIn extends SignInStatus { expiresAt: number | null; tools: number; issues: Issue[] }
const signInPath = (name: string, agentId: string, mcpId: string) => `${item(name, agentId, "mcps", mcpId)}/sign-in`;
/** Sign in: `onEvent` gets `url` (open it), and the promise ends with the result. Aborting `signal` ends the sign-in. */
export const signIn = (name: string, agentId: string, mcpId: string, onEvent: OnEvent, signal: AbortSignal) =>
  stream<SignedIn>(signInPath(name, agentId, mcpId), undefined, onEvent, signal);
/** For when the browser could not reach Protean: the address it ended at. */
export const pasteSignIn = (name: string, agentId: string, mcpId: string, url: string) =>
  api<null>(`${signInPath(name, agentId, mcpId)}/callback`, "POST", { url });
export const signOut = (name: string, agentId: string, mcpId: string) =>
  api<SignInStatus>(signInPath(name, agentId, mcpId), "DELETE");

/** ---- the keys and sign-ins of the model providers (src/protean/providers) ---- */
export type Provider = "anthropic" | "openai" | "google";
export type { Effort };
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

/** Everything the Models screen shows. */
export interface ModelsOut { connections: Connection[]; models: Suggestions; efforts: Effort[]; defaultEffort: Effort }
export const listModels = () => api<ModelsOut>("/models");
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

/** ---- signing in with ChatGPT (src/protean/providers/chatgpt.py) ---- */
/** `connectionId`: sign in again the connection that has it, which keeps its id. `background`: the person
 * agrees that runs in the background (jobs, hooks) may use the plan. `label` left out: ChatGPT (and the email). */
export interface ChatgptRequest { label?: string; background?: boolean; connectionId?: string }
/** Sign in: `onEvent` gets `url` (open it), and the promise ends with the connection that was saved. Aborting
 * `signal` ends the sign-in. */
export const chatgptSignIn = (body: ChatgptRequest, onEvent: OnEvent, signal: AbortSignal) =>
  stream<{ connection: Connection }>("/models/openai/chatgpt/sign-in", body, onEvent, signal).then((r) => r.connection);
/** For when the browser could not reach Protean: the address it ended at. */
export const pasteChatgpt = (url: string) => api<null>("/models/openai/chatgpt/callback", "POST", { url });

/** Where a connection is used, for the confirmation before it is removed. */
export interface Usage { direct: Record<string, number>; viaDefault: Record<string, number> }
export const getConnectionUsage = (connectionId: string) => api<Usage>(`/models/${connectionId}/usage`);

/** Said to the person next to every runtime field: it never leaves this device. */
export const RUNTIME_INFO = "Never published: this is a setting of your own device, for this agent in this family.";
