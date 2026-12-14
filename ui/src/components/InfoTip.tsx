import { Info } from "lucide-react";

/** A small (i) after a label: hover it, or tab to it, to read what the field is for. */
export default function InfoTip({ text }: { text: string }) {
  return <span className="info-tip" tabIndex={0} data-tip={text} aria-label={text}><Info size={12} /></span>;
}
