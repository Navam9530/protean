/** This device's runtime settings for the agents of a family: never in family.json, never
 * published. See backend.ts and src/protean/configuration for what the fields mean. */
import { create } from "zustand";
import * as backend from "../backend";
import { useToast } from "./toast";
import { useStore } from "./store";
import type { AgentConfig, Catalogue, Effective } from "../backend";

/** What is actually stored, rebuilt from `Effective` (a field whose `source` is "default" is left
 * out, so a PUT with one field changed does not also freeze every other field at its current
 * default forever). */
export function toStored(eff: Effective): AgentConfig {
  const out: AgentConfig = {};
  if (eff.connectionId.source === "stored" && eff.connectionId.value) out.connectionId = eff.connectionId.value;
  if (eff.model.source === "stored" && eff.model.value) out.model = eff.model.value;
  if (eff.contextWindow.source === "stored" && eff.contextWindow.value) out.contextWindow = eff.contextWindow.value;
  if (eff.effort && eff.effort.source === "stored") out.effort = eff.effort.value;
  if (eff.compactionPct.source === "stored") out.compactionPct = eff.compactionPct.value;
  if (eff.summarizationPrompt.source === "stored") out.summarizationPrompt = eff.summarizationPrompt.value;
  if (eff.color.source === "stored") out.color = eff.color.value;
  if (eff.maxActiveInstances.source === "stored") out.maxActiveInstances = eff.maxActiveInstances.value;
  if (eff.maxBackgroundInstances.source === "stored") out.maxBackgroundInstances = eff.maxBackgroundInstances.value;
  if (eff.bash.source === "stored") out.bash = eff.bash.value;
  if (eff.bashTimeoutSeconds.source === "stored") out.bashTimeoutSeconds = eff.bashTimeoutSeconds.value;
  if (eff.toolBudgetPct.source === "stored") out.toolBudgetPct = eff.toolBudgetPct.value;
  if (Object.keys(eff.mcpTimeouts).length) out.mcpTimeouts = eff.mcpTimeouts;
  return out;
}

interface ConfigurationState {
  byFamily: Record<string, Record<string, Effective>>;
  colors: Record<string, Record<string, string>>;
  catalogue: Catalogue | null;
  /** Every agent of `family`, resolved. Safe to call again (a family screen may remount). */
  load: (family: string) => Promise<void>;
  loadColors: () => Promise<void>;
  loadCatalogue: () => Promise<void>;
  /** Replaces one agent's settings entirely: `patch` is the whole desired state (see `toStored`
   * to build it from what is already there). */
  set: (family: string, agentId: string, patch: AgentConfig) => Promise<void>;
}

let catalogueAsked: Promise<void> | null = null; // one request, however many components ask at once

export const useConfiguration = create<ConfigurationState>()((set) => ({
  byFamily: {},
  colors: {},
  catalogue: null,
  load: async (family) => {
    const found = await backend.getConfiguration(family);
    set((s) => ({ byFamily: { ...s.byFamily, [family]: found } }));
  },
  loadColors: async () => set({ colors: await backend.getColors() }),
  loadCatalogue: () =>
    (catalogueAsked ??= backend.getCatalogue().then(
      (catalogue) => set({ catalogue }),
      (e) => { catalogueAsked = null; throw e; }, // ask again next time
    )),
  set: async (family, agentId, patch) => {
    const effective = await backend.setAgentConfiguration(family, agentId, patch);
    set((s) => ({
      byFamily: { ...s.byFamily, [family]: { ...s.byFamily[family], [agentId]: effective } },
    }));
  },
}));

let queue: Promise<unknown> = Promise.resolve(); // one change at a time: each is built on the last answer

/** One agent's resolved settings, and a setter that replaces only the field(s) given: it merges
 * `patch` into what is already stored (not what is merely shown as a default), so a field nobody
 * touched keeps following its default. It says whether the change was accepted. */
export function useAgentConfig(family: string | undefined, agentId: string) {
  const eff = useConfiguration((s) => (family ? s.byFamily[family]?.[agentId] : undefined));
  const update = (patch: AgentConfig): Promise<boolean> => {
    const next = queue.then(async () => {
      const latest = family ? useConfiguration.getState().byFamily[family]?.[agentId] : undefined;
      if (!family || !latest) return false;
      try {
        await useConfiguration.getState().set(family, agentId, { ...toStored(latest), ...patch });
        void useStore.getState().refreshIssues(); // a setting can raise or clear a problem
        return true;
      } catch (e) {
        useToast.getState().show((e as Error).message, "error");
        return false;
      }
    });
    queue = next;
    return next;
  };
  return { eff, update };
}

/** An agent given a new id keeps its settings: they are stored under the id, so they are written
 * again under the new one (the old file goes at the next save). `rename` does the renaming. */
export async function renameKeepingSettings(family: string, agentId: string, newId: string, rename: () => boolean): Promise<boolean> {
  const before = useConfiguration.getState().byFamily[family]?.[agentId];
  if (!rename()) return false;
  if (!before) return true;
  try {
    await useStore.getState().flush(); // the backend must know the new id first
    await useConfiguration.getState().set(family, newId, toStored(before));
    void useStore.getState().refreshIssues();
  } catch (e) { useToast.getState().show((e as Error).message, "error"); }
  return true;
}

/** The 12 colours a new agent is assigned from (see src/protean/configuration/store.py's own copy),
 * also offered as swatches to pick from by hand. */
export const PALETTE = ["#5fa8ff", "#ff6b6b", "#4df0a8", "#ffd23f", "#c68bff", "#ff8a2b", "#5fe3ff", "#ff4fd1", "#8c97b8", "#6f86ff", "#f4a83c", "#3ddc97"];

/** The hue a planet (and a family card's picture) uses, while nothing has loaded yet: the same
 * hash-based guess the canvas used before colours were a runtime setting, so there is no flash of
 * an unrelated colour. */
export const guessColor = (id: string): string => {
  let h = 0;
  for (const c of id) h = (h * 31 + c.charCodeAt(0)) >>> 0;
  return PALETTE[h % PALETTE.length];
};
