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
export interface Secrets { // by agent id, then MCP id, skill id or hook id
  mcps: Record<string, Record<string, { clientHeaders: Record<string, string>; serverEnv: Record<string, string>; oauthClientSecret?: string | null }>>;
  skills: Record<string, Record<string, Record<string, string>>>; // a skill's environment variables
  hooks: Record<string, Record<string, Record<string, string>>>; // a hook's environment variables
}
export interface DraftOut { name: string; updatedAt: number; family: Record<string, any>; prompts: Record<string, string>; secrets: Secrets; issues: Issue[] }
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

/** The blocks of a prompt that need the draft's folders: the tools block, and the skills block of each
 * agent in `skills` (skill ids by agent id). The skills are read from the draft's folder, so the upload comes first. */
export const getPromptSections = (name: string, skills: Record<string, string[]>) =>
  api<{ tools: string; skills: Record<string, string> }>(`/drafts/${name}/prompt-sections`, "POST", { skills });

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
    for (const h of a.hooks) h.envValues = out.secrets?.hooks?.[a.id]?.[h.id] ?? {};
    for (const s of a.skills) s.envValues = out.secrets?.skills?.[a.id]?.[s.id] ?? {};
    for (const m of a.mcps) {
      const v = out.secrets?.mcps?.[a.id]?.[m.id];
      m.clientHeaderValues = v?.clientHeaders ?? {};
      m.serverEnvValues = v?.serverEnv ?? {};
      m.oauthClientSecretValue = v?.oauthClientSecret ?? "";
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
      delete h.envValues;
      if (!h.cwd) delete h.cwd; // no folder chosen
    }
    for (const s of a.skills) {
      if (s.env?.length) (secrets.skills[a.id] ??= {})[s.id] = s.envValues ?? {};
      delete s.envValues;
    }
    for (const m of a.mcps) { // the values go to the keys folder, the names stay in family.json
      if (m.clientHeaders?.length || m.serverEnv?.length || m.oauth?.clientId) {
        (secrets.mcps[a.id] ??= {})[m.id] = {
          clientHeaders: m.clientHeaderValues ?? {}, serverEnv: m.serverEnvValues ?? {}, oauthClientSecret: m.oauthClientSecretValue || null,
        };
      }
      delete m.clientHeaderValues; delete m.serverEnvValues; delete m.oauthClientSecretValue;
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
/** The first event of a sign-in: where the person is to go. */
export interface SignInStep { authorizationUrl: string; scope: string | null; server: string; redirectUri: string }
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
