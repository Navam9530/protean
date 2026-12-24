import { FolderOpen } from "lucide-react";
import { revealFolder } from "../backend";
import type { RevealTarget } from "../backend";

type Props = RevealTarget & { className?: string; size?: number };

/** Opens the folder in the file explorer: the draft's when there is one, else the saved family's. */
export default function RevealButton({ className = "btn ghost icon", size = 14, ...target }: Props) {
  return (
    <button className={className} title="Show in file explorer"
      onClick={(e) => { e.stopPropagation(); revealFolder(target).catch((err: Error) => alert(err.message)); }}>
      <FolderOpen size={size} />
    </button>
  );
}
