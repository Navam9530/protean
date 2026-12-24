import { useEffect } from "react";

/** Run `close` when Escape is pressed, while `on`. */
export function useEscape(close: () => void, on = true) {
  useEffect(() => {
    if (!on) return;
    const k = (e: KeyboardEvent) => { if (e.key === "Escape") close(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [close, on]);
}
