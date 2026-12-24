import { useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Info } from "lucide-react";

/** The text of an InfoTip, placed under its icon but always inside the window. It is drawn on the
 * page itself, so no panel can cut it off. */
function Tip({ at, text }: { at: DOMRect; text: string }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = ref.current!;
    const below = at.bottom + 6;
    el.style.left = `${Math.max(8, Math.min(at.left - 4, window.innerWidth - el.offsetWidth - 8))}px`;
    el.style.top = `${below + el.offsetHeight > window.innerHeight - 8 ? at.top - el.offsetHeight - 6 : below}px`;
  }, [at, text]);
  return <div className="info-float" role="tooltip" ref={ref}>{text}</div>;
}

/** A small (i) after a label: hover it, or tab to it, to read what the field is for. */
export default function InfoTip({ text }: { text: string }) {
  const [at, setAt] = useState<DOMRect | null>(null);
  const show = (e: React.SyntheticEvent<HTMLElement>) => setAt(e.currentTarget.getBoundingClientRect());
  const hide = () => setAt(null);
  return (
    <span className="info-tip" tabIndex={0} aria-label={text} onMouseEnter={show} onMouseLeave={hide} onFocus={show} onBlur={hide}>
      <Info size={12} />
      {at && createPortal(<Tip at={at} text={text} />, document.body)}
    </span>
  );
}
