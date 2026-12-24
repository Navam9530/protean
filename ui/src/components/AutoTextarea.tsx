import { useEffect, useLayoutEffect, useRef, type TextareaHTMLAttributes } from "react";

/** A textarea as tall as its text (or, while empty, its placeholder). The limits are the CSS
 * min-height and max-height of its class; past the maximum it scrolls. */
export default function AutoTextarea(props: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const fit = () => {
    const el = ref.current;
    if (!el) return;
    const scroller = el.closest(".panel-body"), top = scroller?.scrollTop ?? 0;
    const empty = !el.value && el.placeholder;
    if (empty) el.value = el.placeholder; // scrollHeight does not count a placeholder
    el.style.height = "auto";
    el.style.height = `${el.scrollHeight + 2}px`; // 2: the border
    if (empty) el.value = "";
    if (scroller) scroller.scrollTop = top; // shrinking for the measure must not move the panel
  };
  useLayoutEffect(fit);
  useEffect(() => { // the panel can be resized: the text then wraps differently
    let width = ref.current?.clientWidth;
    const seen = new ResizeObserver(() => {
      if (ref.current && ref.current.clientWidth !== width) { width = ref.current.clientWidth; fit(); }
    });
    if (ref.current) seen.observe(ref.current);
    return () => seen.disconnect();
  }, []);
  return <textarea ref={ref} {...props} />;
}
