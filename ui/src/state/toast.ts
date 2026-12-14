import { create } from "zustand";

const SHOWN_MS = 4000;
const SHOWN_WITH_BUTTON_MS = 6000; // a button needs time to be reached

export interface ToastButton {
  label: string;
  run: () => void;
}

export interface Toast {
  text: string;
  kind: "info" | "error";
  n: number; // a second message while one is showing replaces it and starts again
  button?: ToastButton; // closes the message when it is clicked
}

let timer: ReturnType<typeof setTimeout> | undefined;
let count = 0;

/** A small message in the top right corner that goes away by itself. */
export const useToast = create<{
  toast: Toast | null;
  show: (text: string, kind?: Toast["kind"], button?: ToastButton) => void;
  dismiss: () => void;
}>()((set) => ({
  toast: null,
  show: (text, kind = "info", button) => {
    clearTimeout(timer);
    set({ toast: { text, kind, n: ++count, button } });
    timer = setTimeout(() => set({ toast: null }), button ? SHOWN_WITH_BUTTON_MS : SHOWN_MS);
  },
  dismiss: () => {
    clearTimeout(timer);
    set({ toast: null });
  },
}));
