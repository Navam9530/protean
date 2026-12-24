import { create } from "zustand";
import { ApiError } from "../api";
import * as backend from "../backend";
import type { AgentInfo, Bump, ConnectionChoice, FamilyOut, DraftSummary, Editor, FamilySummary, SignIns, SignInStatus, Suggestions } from "../backend";
import type { Agent, AgentSettings, Family } from "../types/family";
import type { Issue } from "../types/issue";
import { useToast } from "./toast";
import { ID } from "./useIdField";
import { useTools } from "./tools";
import { findAgent, inSubtree, layout, uniqueId, newAgent, walk } from "./tree";

const AUTOSAVE_MS = 1500;
const HISTORY_MAX = 100;
const COALESCE_MS = 1000; // edits of one field this close together are one undo step
const clone = <T,>(x: T): T => structuredClone(x);

/** idle: unsaved edits are waiting · saved · saving · error (will retry on the next edit) ·
 * conflict: the draft was changed elsewhere, so nothing more is saved until it is reloaded. */
type AutosaveState = "idle" | "saving" | "saved" | "error" | "conflict";

interface State {
  families: FamilySummary[];
  drafts: DraftSummary[];
  listError: string | null;
  draft: Family | null; // the open draft; its `name` is the draft's folder name
  baseUpdatedAt: number | null; // what the backend last said the draft's updatedAt is
  /** False while a saved family is open and unchanged: its draft is only created on the first edit. */
  materialized: boolean;
  dirty: boolean; // edits not yet sent to the backend
  autosave: AutosaveState;
  autosaveError: string | null;
  selectedId: string | null;
  /** What is wrong, or worth fixing, in the draft, from the backend: the canvas and the panels show it. */
  issues: Issue[];
  /** Where a click on an issue took the person: the panels open that tab and item. `n` makes a second click count. */
  focus: (Issue & { n: number }) | null;
  /** What each agent runs with, by id, and the backend's defaults: see backend.ts. */
  info: Record<string, AgentInfo>;
  editor: Editor | null;
  defaultBump: Bump | null;
  connections: ConnectionChoice[]; // to choose from, as they were when the family was opened
  suggestions: Suggestions; // model names
  signIns: SignIns;
  canUndo: boolean;
  canRedo: boolean;
  refresh: () => Promise<void>;
  createBlank: (repo: string) => Promise<void>;
  openFamily: (name: string) => Promise<void>;
  /** Show a draft the backend just returned (a new draft). The undo history starts again. */
  adopt: (out: FamilyOut) => Promise<void>;
  /** Show the result of a merge as one more step: it can be undone. */
  adoptMerged: (out: FamilyOut) => Promise<void>;
  undo: () => void;
  redo: () => void;
  reload: () => Promise<void>;
  /** Make sure the draft exists on disk and holds the latest edits (before an upload or a merge,
   * which work on its folder and read what is listed in it). */
  ensureDraft: () => Promise<void>;
  close: () => Promise<boolean>;
  removeFamily: (name: string) => Promise<void>;
  removeDraft: (name: string) => Promise<void>;
  /** Send pending edits now. False when they could not be saved. */
  flush: () => Promise<boolean>;
  select: (id: string | null) => void;
  setFocus: (issue: Issue | null) => void;
  /** Mark problems that only a save finds (a server that did not answer) on the canvas and in the panels. The next autosave replaces them: after an edit they may be out of date. */
  showIssues: (found: Issue[]) => void;
  /** Take the issues an upload or a sign-in answered with: they changed the draft's folders. */
  setIssues: (issues: Issue[]) => void;
  setSignIn: (agentId: string, mcpId: string, status: SignInStatus) => void;
  addChild: (parentId: string) => void;
  updateAgent: (id: string, p: Partial<Agent>) => void;
  /** Have the backend write an agent's prompt blocks again: a skill folder was uploaded anew. */
  rebuildPrompts: (agentId: string) => void;
  /** Change this device's settings of an agent; a field given as undefined goes back to its default. */
  setRuntime: (id: string, patch: AgentSettings) => void;
  renameAgentId: (id: string, newId: string) => boolean;
  deleteAgent: (id: string) => void;
  canReparent: (childId: string, parentId: string) => boolean;
  reparent: (childId: string, parentId: string) => void;
}

let timer: ReturnType<typeof setTimeout> | undefined;
let onDisk: Family | null = null; // the draft as the backend last had it: renames are told against it
let sending: Promise<void> | null = null;
let creating: Promise<void> | null = null;
// Undo history: whole-draft snapshots. Skill, MCP and hook folders are not in them: a removed item only
// loses its listing, its folder stays in the draft until save, so undo can list it again.
let past: Family[] = [];
let future: Family[] = [];
let lastKey = "";
let lastAt = 0;
let focusCount = 0;
const stale = new Set<string>(); // agents whose prompt blocks the next autosave is to write again

const told = (names: string[]) =>
  names.length === 1 ? `Updated the prompt of “${names[0]}”`
  : names.length <= 3 ? `Updated the prompts of ${names.map((n) => `“${n}”`).join(", ")}`
  : `Updated the prompts of ${names.length} agents`;

export const useStore = create<State>()((set, get) => {
  const fail = (e: unknown) => set({ listError: (e as Error).message });

  /** `soon`: save right away (a change of shape, not typing), so its issues show at once. */
  function changed(d: Family, soon = false) {
    const s = get();
    set({ draft: d, dirty: true, autosave: s.autosave === "conflict" ? "conflict" : "idle", canUndo: past.length > 0, canRedo: future.length > 0 });
    if (s.selectedId && !findAgent(d.agents, s.selectedId)) set({ selectedId: null });
    clearTimeout(timer);
    timer = setTimeout(() => void get().flush(), soon ? 0 : AUTOSAVE_MS);
  }

  /** Remember the draft for undo, unless this edit continues the previous one (`key`, e.g. typing). */
  function remember(s: { draft: Family | null }, key: string | undefined) {
    const now = Date.now();
    const continues = key !== undefined && key === lastKey && now - lastAt < COALESCE_MS;
    if (!continues && s.draft) { past.push(s.draft); if (past.length > HISTORY_MAX) past.shift(); }
    future = [];
    lastKey = key ?? "";
    lastAt = now;
  }

  function forget() { past = []; future = []; lastKey = ""; set({ canUndo: false, canRedo: false }); }

  /** Change the draft and schedule the autosave. */
  function edit(fn: (root: Agent, family: Family) => void, key?: string) {
    const s = get();
    if (!s.draft) return;
    const d = clone(s.draft);
    fn(d.agents, d);
    layout(d.agents);
    // Looking is not editing: the same document is not saved, makes no undo step and no draft.
    if (JSON.stringify(d) === JSON.stringify(s.draft)) return;
    remember(s, key);
    changed(d, key === undefined);
  }

  /** Say that the backend wrote prompts, with a button to the first one (parents come first). */
  function tellPrompts(ids: string[]) {
    const draft = get().draft;
    if (!draft || ids.length === 0) return;
    const names = ids.map((id) => findAgent(draft.agents, id)?.name.trim() || id);
    useToast.getState().show(told(names), "info", {
      label: "Show",
      run: () => {
        const now = get().draft;
        if (now?.name !== draft.name || !findAgent(now.agents, ids[0])) return; // another family is open now, or the agent is gone
        get().select(ids[0]);
        get().setFocus({ severity: "warning", message: "", kind: "agent", agentId: ids[0], field: "prompt" }); // after select(), which clears the focus
      },
    });
  }

  /** Move to the previous (undo) or next (redo) draft in the history. */
  function travel(from: Family[], to: Family[]) {
    const s = get();
    const target = from.pop();
    if (!s.draft || !target) return;
    to.push(s.draft);
    lastKey = "";
    changed(target);
  }

  /** Create the draft copy of the open saved family. */
  function materialize(): Promise<void> {
    const name = get().draft?.name;
    if (!name || get().materialized) return Promise.resolve(); // nothing to create
    creating ??= backend.createDraft({ kind: "family", name })
      .then((out) => { set({ materialized: true, baseUpdatedAt: out.updatedAt, info: out.agents, signIns: out.signIn, connections: out.connections, suggestions: out.models, defaultBump: out.defaultBump ?? null }); })
      .finally(() => { creating = null; });
    return creating;
  }

  async function send() {
    set({ autosave: "saving" });
    let asked: string[] = [];
    try {
      await materialize();
      const { draft, baseUpdatedAt } = get();
      if (!draft) return;
      asked = [...stale];
      stale.clear();
      const { updatedAt, issues, agents, signIn: signIns, prompts } = await backend.putDraft(draft.name, draft, baseUpdatedAt, onDisk, asked);
      onDisk = draft;
      const untouched = get().draft === draft; // else edited meanwhile: the next send follows
      set({ baseUpdatedAt: updatedAt, issues, info: agents, signIns, ...(untouched ? { dirty: false, autosave: "saved", autosaveError: null } : { autosave: "idle" }) });
      takePrompts(draft, prompts);
      keepColors(agents);
    } catch (e) {
      asked.forEach((id) => stale.add(id));
      const conflict = e instanceof ApiError && e.code === "conflict";
      set({ autosave: conflict ? "conflict" : "error", autosaveError: (e as Error).message });
    }
  }

  /** Put the prompts the backend rewrote into the draft. Not an edit of the person's: no undo step,
   * nothing to send. One typed in while the save was on its way keeps the person's text, and its
   * blocks are asked for again. */
  function takePrompts(sent: Family, prompts: Record<string, string>) {
    const d = get().draft;
    if (!d || d.name !== sent.name || Object.keys(prompts).length === 0) return;
    const next = clone(d);
    const written: string[] = [];
    walk(next.agents, (a) => {
      if (!(a.id in prompts)) return;
      if (a.prompt !== findAgent(sent.agents, a.id)?.prompt) stale.add(a.id);
      else { a.prompt = prompts[a.id]; written.push(a.id); }
    });
    set({ draft: next });
    tellPrompts(written);
  }

  /** A new agent's colour is chosen by the backend: keep it on the agent, so that a new id does not
   * change it. Not an edit of the person's: no undo step, nothing to send. */
  function keepColors(agents: Record<string, AgentInfo>) {
    const d = get().draft;
    if (!d) return;
    const lacks: string[] = [];
    walk(d.agents, (a) => { if (!a.runtime?.color && agents[a.id]) lacks.push(a.id); });
    if (!lacks.length) return;
    const next = clone(d);
    walk(next.agents, (a) => { if (lacks.includes(a.id)) a.runtime = { ...a.runtime, color: agents[a.id].color }; });
    set({ draft: next });
  }

  /** A draft from the backend has an `updatedAt`; a saved family opened for viewing has none yet. */
  async function show(out: FamilyOut, keepHistory = false) {
    clearTimeout(timer);
    stale.clear();
    if (!keepHistory) { forget(); useTools.getState().forget(); } // another draft: the tool lists were of the one before
    onDisk = backend.toFamily(out);
    set({ draft: onDisk, materialized: out.updatedAt != null, baseUpdatedAt: out.updatedAt, dirty: false, autosave: "saved", autosaveError: null, selectedId: null, issues: out.issues ?? [], focus: null, info: out.agents, editor: out.editor, signIns: out.signIn, connections: out.connections, suggestions: out.models, defaultBump: out.defaultBump ?? null });
  }

  return {
    families: [],
    drafts: [],
    listError: null,
    draft: null,
    baseUpdatedAt: null,
    materialized: true,
    dirty: false,
    autosave: "saved",
    autosaveError: null,
    selectedId: null,
    issues: [],
    focus: null,
    info: {},
    editor: null,
    defaultBump: null,
    connections: [],
    suggestions: {},
    signIns: {},
    canUndo: false,
    canRedo: false,

    refresh: async () => {
      try {
        const { families, drafts } = await backend.listHome();
        set({ families, drafts, listError: null });
      } catch (e) { fail(e); }
    },
    createBlank: async (repo) => { await show(await backend.createDraft({ kind: "blank", repo })); },
    openFamily: async (name) => { await show(await backend.getFamily(name)); }, // the draft, when there is one
    adopt: (out) => show(out),
    adoptMerged: async (out) => {
      const before = get().draft;
      if (before) { remember({ draft: before }, undefined); set({ canUndo: true, canRedo: false }); }
      await show(out, true);
      tellPrompts(out.rewritten ?? []);
    },
    undo: () => travel(past, future),
    redo: () => travel(future, past),
    ensureDraft: async () => {
      await materialize();
      await get().flush();
    },
    reload: async () => {
      const name = get().draft?.name;
      if (name) await show(await backend.getFamily(name));
    },
    flush: async () => {
      clearTimeout(timer);
      for (;;) {
        await sending;
        const s = get();
        if (!s.draft) return true;
        if (s.autosave === "conflict" || s.autosave === "error") return false;
        if (!s.dirty) return true;
        sending = send().finally(() => { sending = null; });
      }
    },
    close: async () => {
      const ok = await get().flush();
      forget();
      useTools.getState().forget();
      set({ draft: null, dirty: false, selectedId: null, autosave: "saved", issues: [], focus: null });
      void get().refresh();
      return ok;
    },
    removeFamily: async (name) => { await backend.deleteFamily(name); await get().refresh(); },
    removeDraft: async (name) => { await backend.deleteDraft(name); await get().refresh(); },

    select: (id) => set({ selectedId: id, focus: null }), // a click elsewhere forgets "go to this problem"
    setFocus: (issue) => set({ focus: issue ? { ...issue, n: ++focusCount } : null }), // `n` only grows: select() clears the focus, and a counter that restarted could repeat itself within one click
    showIssues: (found) => set((s) => {
      const key = (i: Issue) => [i.kind, i.agentId, i.itemId, i.field, i.name, i.message].join("\u0000");
      const have = new Set(s.issues.map(key));
      const fresh = found.filter((i) => !have.has(key(i)));
      if (fresh.length === 0) return {};
      const all = [...s.issues, ...fresh];
      return { issues: [...all.filter((i) => i.severity === "error"), ...all.filter((i) => i.severity !== "error")] };
    }),
    setIssues: (issues) => set({ issues }),
    setSignIn: (agentId, mcpId, status) => set((s) => ({ signIns: { ...s.signIns, [agentId]: { ...s.signIns[agentId], [mcpId]: status } } })),
    addChild: (parentId) => {
      let newId = "";
      const template = get().editor?.newAgent;
      if (!template) return;
      edit((root) => {
        const parent = findAgent(root, parentId);
        if (!parent) return;
        newId = uniqueId(root, template.id);
        const number = newId.slice(template.id.length); // the name is numbered as the id is
        parent["sub-agents"].push(newAgent(newId, template.name + number, template.description));
      });
      if (newId) set({ selectedId: newId, focus: null });
    },
    // a change of the skills is not typing: it is saved at once, so the prompt follows
    updateAgent: (id, p) => edit((root) => { const a = findAgent(root, id); if (a) Object.assign(a, p); }, "skills" in p ? undefined : `${id}:${Object.keys(p).join(",")}`),
    rebuildPrompts: (agentId) => {
      const d = get().draft;
      if (!d) return;
      stale.add(agentId);
      changed(clone(d), true);
    },
    setRuntime: (id, patch) => edit((root) => { const a = findAgent(root, id); if (a) a.runtime = { ...a.runtime, ...patch }; }),
    renameAgentId: (id, newId) => {
      const root = get().draft?.agents;
      if (!root || !ID.test(newId)) return false;
      if (newId !== id && findAgent(root, newId)) return false;
      const selected = get().selectedId === id; // edit() deselects an id that no longer exists
      edit((r) => { const a = findAgent(r, id); if (a) a.id = newId; });
      if (selected) set({ selectedId: newId });
      return true;
    },
    canReparent: (childId, parentId) => {
      const root = get().draft?.agents;
      if (!root || childId === root.id) return false;
      const child = findAgent(root, childId);
      if (!child || !findAgent(root, parentId)) return false;
      // no cycles, not onto itself, and not to the parent it has (which would only reorder)
      return !inSubtree(child, parentId) && !findAgent(root, parentId)!["sub-agents"].some((c) => c.id === childId);
    },
    reparent: (childId, parentId) => {
      if (!get().canReparent(childId, parentId)) return;
      edit((root) => {
        let moved: Agent | null = null;
        walk(root, (a) => {
          const i = a["sub-agents"].findIndex((c) => c.id === childId);
          if (i >= 0) moved = a["sub-agents"].splice(i, 1)[0];
        });
        const parent = findAgent(root, parentId);
        if (moved && parent) parent["sub-agents"].push(moved);
      });
    },
    deleteAgent: (id) => {
      edit((root) => { walk(root, (a) => { a["sub-agents"] = a["sub-agents"].filter((c) => c.id !== id); }); });
      set({ selectedId: null });
    },
  };
});
