import { create } from "zustand";

/** The two tabs of the sidebar. A family that is open for editing belongs to Families. */
export type Tab = "families" | "models";

export const useView = create<{ tab: Tab; show: (t: Tab) => void }>()((set) => ({
  tab: "families",
  show: (tab) => set({ tab }),
}));
