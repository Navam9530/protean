import { FolderUp } from "lucide-react";

/** A folder picker button. The folder's name becomes its name in the family. */
export default function FolderButton({ label, busy, busyLabel = "Uploading…", onPick }: { label: string; busy: boolean; busyLabel?: string; onPick: (files: File[]) => void }) {
  return (
    <label className={`btn ${busy ? "disabled" : ""}`} onClick={(e) => e.stopPropagation()}>
      <FolderUp size={14} /> {busy ? busyLabel : label}
      <input type="file" hidden disabled={busy}
        // @ts-expect-error webkitdirectory is not in the DOM typings
        webkitdirectory="" onChange={(e) => { onPick(Array.from(e.target.files ?? [])); e.target.value = ""; }} />
    </label>
  );
}
