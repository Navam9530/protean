/** The tools each MCP server lists, asked for with the Reveal button. They are the server's, and vary by
 * account, so they are never stored in the family: they stay here until the draft is closed. */
import { create } from "zustand";
import * as backend from "../backend";
import type { ToolsOut } from "../backend";

export type Listing = { state: "loading" } | { state: "error"; message: string } | ({ state: "ready" } & ToolsOut);

const key = (draft: string, agentId: string, mcpId: string) => `${draft}/${agentId}/${mcpId}`;

export const useTools = create<{
  lists: Record<string, Listing>;
  reveal: (scope: "draft" | "family", draft: string, agentId: string, mcpId: string) => Promise<void>;
  forget: () => void;
}>()((set, get) => ({
  lists: {},
  reveal: async (scope, draft, agentId, mcpId) => {
    const k = key(draft, agentId, mcpId);
    if (get().lists[k]?.state === "loading") return;
    set((s) => ({ lists: { ...s.lists, [k]: { state: "loading" } } }));
    let next: Listing;
    try { next = { state: "ready", ...(await backend.listMcpTools(scope, draft, agentId, mcpId)) }; }
    catch (e) { next = { state: "error", message: (e as Error).message }; }
    set((s) => ({ lists: { ...s.lists, [k]: next } }));
  },
  forget: () => set({ lists: {} }),
}));

export const listingOf = (lists: Record<string, Listing>, draft: string, agentId: string, mcpId: string): Listing | undefined =>
  lists[key(draft, agentId, mcpId)];
