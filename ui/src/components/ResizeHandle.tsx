import { useEffect, useRef } from "react";
import { resetWidth, saveWidth, setWidth, type Menu } from "../state/layout";

const STEP = 24; // px for each arrow key

/**
 * A thin bar on a menu's inner edge. Drag it to change the menu's width, double-click (or press Home) to put it back.
 * Put it inside the menu, which must be `position: relative` (or fixed). `edge` is the side of the menu it sits on:
 * "right" for a menu docked on the left, "left" for one docked on the right.
 */
export default function ResizeHandle({ menu, edge, label }: { menu: Menu; edge: "left" | "right"; label: string }) {
  const bar = useRef<HTMLDivElement>(null);
  const drag = useRef<{ x: number; width: number; moved: boolean } | null>(null);
  const grow = edge === "right" ? 1 : -1; // moving the edge to the right widens a menu on the left and narrows one on the right
  const width = () => bar.current?.parentElement?.getBoundingClientRect().width ?? 0;
  useEffect(() => () => document.body.classList.remove("resizing"), []); // the menu may close in the middle of a drag

  function end() {
    if (!drag.current) return;
    if (drag.current.moved) saveWidth(menu); // a plain click, or the first half of a double-click, changes nothing
    drag.current = null;
    document.body.classList.remove("resizing");
  }

  return (
    <div
      ref={bar}
      className={`resizer ${edge}`}
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      title="Drag to resize. Double-click to reset."
      tabIndex={0}
      onPointerDown={(e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        e.currentTarget.setPointerCapture(e.pointerId); // the drag goes on over the canvas and outside the window
        drag.current = { x: e.clientX, width: width(), moved: false };
        document.body.classList.add("resizing");
      }}
      onPointerMove={(e) => {
        const d = drag.current;
        if (!d) return;
        const next = setWidth(menu, d.width + grow * (e.clientX - d.x));
        if (next !== Math.round(d.width)) d.moved = true;
      }}
      onPointerUp={end}
      onPointerCancel={end}
      onDoubleClick={() => resetWidth(menu)}
      onKeyDown={(e) => {
        if (e.key === "Home") { resetWidth(menu); return; }
        const dir = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
        if (!dir) return;
        e.preventDefault();
        setWidth(menu, width() + dir * grow * STEP);
        saveWidth(menu);
      }}
    />
  );
}
