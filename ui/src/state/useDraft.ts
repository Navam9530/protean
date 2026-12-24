import { useEffect, useState } from "react";

/** The text of a field that is applied when the field is left (or on Enter, in a one-line field),
 * not at every key. */
export function useDraft(stored: string | number | undefined, commit: (text: string) => void) {
  const saved = String(stored ?? "");
  const [text, setText] = useState(saved);
  useEffect(() => setText(saved), [saved]);
  return {
    value: text,
    onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setText(e.target.value),
    onBlur: () => { if (text !== saved) commit(text); },
    onKeyDown: (e: React.KeyboardEvent) => { if (e.key === "Enter" && e.currentTarget.tagName === "INPUT") (e.currentTarget as HTMLInputElement).blur(); },
  };
}
