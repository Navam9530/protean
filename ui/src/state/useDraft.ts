import { useEffect, useState } from "react";

/** The text of a field whose value the backend keeps: typed freely, sent when the field is left
 * (or on Enter, in a one-line field). `commit` says whether it was accepted; if not, the stored
 * text comes back. */
export function useDraft(stored: string | number | undefined, commit: (text: string) => Promise<boolean>) {
  const saved = String(stored ?? "");
  const [text, setText] = useState(saved);
  useEffect(() => setText(saved), [saved]);
  return {
    value: text,
    onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setText(e.target.value),
    onBlur: () => { if (text !== saved) void commit(text).then((ok) => { if (!ok) setText(saved); }); },
    onKeyDown: (e: React.KeyboardEvent) => { if (e.key === "Enter" && e.currentTarget.tagName === "INPUT") (e.currentTarget as HTMLInputElement).blur(); },
  };
}
