import { useEffect, useState } from "react";

/** What an id may be: of an agent, an MCP server, a skill or a hook. */
export const ID = /^[a-z0-9][a-z0-9-]*$/;
export const ID_RULE = "IDs must be unique, lowercase letters, digits or dashes.";

/** An id box. It says at once when the id can't be used; only one that can reaches the draft, when
 * the field is left (or on Enter), or with `live` at every key. A refused one goes back. */
export function useIdField(stored: string, taken: (id: string) => boolean, commit: (id: string) => void,
  { live = false, clean = (text: string) => text.toLowerCase() } = {}) {
  const [text, setText] = useState(stored);
  const [wrong, setWrong] = useState(false);
  useEffect(() => { setText(stored); setWrong(false); }, [stored]);
  const usable = (id: string) => ID.test(id) && (id === stored || !taken(id));
  return {
    wrong,
    props: {
      value: text,
      onChange: (e: React.ChangeEvent<HTMLInputElement>) => {
        const id = clean(e.target.value);
        setText(id);
        setWrong(!usable(id));
        if (live && usable(id)) commit(id);
      },
      onKeyDown: (e: React.KeyboardEvent<HTMLInputElement>) => { if (e.key === "Enter") e.currentTarget.blur(); },
      onBlur: () => {
        if (wrong) { setText(stored); setWrong(false); }
        else if (!live && text !== stored) commit(text);
      },
    },
  };
}
