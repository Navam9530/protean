/**
 * How wide the person has dragged each resizable menu. A width is kept in a CSS variable on <html>, so dragging
 * redraws no component, and in localStorage, so it is there next time. The styles read the variable with the
 * menu's usual width as the fallback: `width: var(--panel-w, 420px)`.
 */
const MENUS = {
  sidebar: { css: "--sidebar-w", key: "protean.sidebar.width", min: 180, max: 400, share: 0.35 },
  panel: { css: "--panel-w", key: "protean.panel.width", min: 340, max: 800, share: 0.6 }, // the agent and hooks panels take turns in one place, so they share it
  marketplace: { css: "--mp-w", key: "protean.marketplace.width", min: 380, max: 1000, share: 1 },
} as const;
// `share` is the most of the window a menu may take. styles/global.css says the same in each menu's max-width,
// which also covers a window that is made smaller afterwards.

export type Menu = keyof typeof MENUS;

const widths: Partial<Record<Menu, number>> = {}; // what was set in this session

/** Put a width in place, kept inside what the menu allows. Returns the width that was used. */
export function setWidth(menu: Menu, px: number): number {
  const { css, min, max, share } = MENUS[menu];
  const width = Math.round(Math.min(Math.max(px, min), max, window.innerWidth * share));
  widths[menu] = width;
  document.documentElement.style.setProperty(css, `${width}px`);
  return width;
}

/** Remember the width set so far. */
export function saveWidth(menu: Menu) {
  const width = widths[menu];
  if (width === undefined) return;
  try { localStorage.setItem(MENUS[menu].key, String(width)); } catch { /* it is just not remembered */ }
}

/** Back to the width the styles give the menu. */
export function resetWidth(menu: Menu) {
  delete widths[menu];
  document.documentElement.style.removeProperty(MENUS[menu].css);
  try { localStorage.removeItem(MENUS[menu].key); } catch { /* nothing was remembered */ }
}

/** Once, before the first draw: bring back the widths from last time. */
export function restoreWidths() {
  for (const menu of Object.keys(MENUS) as Menu[]) {
    try {
      const saved = Number(localStorage.getItem(MENUS[menu].key));
      if (saved > 0) setWidth(menu, saved);
    } catch { /* no storage: the usual widths stay */ }
  }
}
