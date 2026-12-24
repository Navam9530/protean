import { useId, useMemo } from "react";
import type { Agent } from "../types/family";
import { NODE_H, NODE_W, layout, walk } from "../state/tree";
import { guessColor, useConfiguration } from "../state/configuration";

/** A small galaxy of a family's agent tree, drawn from family.json as the backend lists it: the root is a sun, every other agent
 *  a planet of the colour it has on the canvas, with the same tidy layout. */
export default function TreeThumb({ family, name }: { family: Record<string, any>; name: string }) {
  const colors = useConfiguration((s) => s.colors[name]);
  const sun = useId(); // each picture has its own gradient, so two pictures never share an id
  const { items, parents } = useMemo(() => {
    const root = structuredClone(family.agents) as Agent;
    walk(root, (a) => { a["sub-agents"] ??= []; a.position = { x: 0, y: 0 }; });
    layout(root); // the same tidy layout as the canvas
    const items: Agent[] = [];
    const parents = new Map<string, Agent>();
    walk(root, (a, p) => { items.push(a); if (p) parents.set(a.id, p); });
    return { items, parents };
  }, [family]);

  const xs = items.map((a) => a.position.x), ys = items.map((a) => a.position.y);
  const minX = Math.min(...xs), minY = Math.min(...ys);
  const w = Math.max(...xs) - minX + NODE_W, h = Math.max(...ys) - minY + NODE_H;
  const pad = 14 + NODE_H * 0.65; // room for the glow of the sun
  const centre = (a: Agent) => ({ x: a.position.x - minX + NODE_W / 2, y: a.position.y - minY + NODE_H / 2 });
  return (
    <svg className="thumb" viewBox={`${-pad} ${-pad} ${w + pad * 2} ${h + pad * 2}`} preserveAspectRatio="xMidYMid meet">
      <defs>
        <radialGradient id={sun}>
          <stop offset="0" stopColor="#ffb84d" stopOpacity=".85" />
          <stop offset=".45" stopColor="#ff8c2e" stopOpacity=".28" />
          <stop offset="1" stopColor="#ff8c2e" stopOpacity="0" />
        </radialGradient>
      </defs>
      {items.map((a) => {
        const p = parents.get(a.id);
        if (!p) return null;
        const x1 = p.position.x - minX + NODE_W, y1 = p.position.y - minY + NODE_H / 2;
        const x2 = a.position.x - minX, y2 = a.position.y - minY + NODE_H / 2, mx = (x1 + x2) / 2;
        return <path key={a.id} className="link" d={`M${x1} ${y1} C${mx} ${y1} ${mx} ${y2} ${x2} ${y2}`} />;
      })}
      {items.map((a, i) => {
        const { x, y } = centre(a);
        if (i === 0) {
          return (
            <g key={a.id}>
              <circle cx={x} cy={y} r={NODE_H * 2.2} fill={`url(#${sun})`} />
              <circle cx={x} cy={y} r={NODE_H * 0.63} fill="#fff3d6" />
            </g>
          );
        }
        const color = colors?.[a.id] || guessColor(a.id), r = NODE_H * 0.45;
        return (
          <g key={a.id}>
            <circle cx={x} cy={y} r={r * 1.7} fill={color} fillOpacity={0.24} />
            <circle cx={x} cy={y} r={r} fill={color} />
            <circle cx={x - r * 0.3} cy={y - r * 0.3} r={r * 0.38} fill="#fff" fillOpacity={0.55} />
          </g>
        );
      })}
    </svg>
  );
}
