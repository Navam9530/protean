import { type ReactNode } from "react";
import { useEscape } from "../state/useEscape";

export default function ConfirmDialog({ title, children, confirmLabel = "Delete", onConfirm, onCancel }: {
  title: string; children: ReactNode; confirmLabel?: string; onConfirm: () => void; onCancel: () => void;
}) {
  useEscape(onCancel);
  return (
    <div className="overlay" onClick={onCancel}>
      <div className="dialog" role="alertdialog" onClick={(e) => e.stopPropagation()}>
        <h3>{title}</h3>
        <p>{children}</p>
        <div className="dialog-actions">
          <button className="btn" autoFocus onClick={onCancel}>Cancel</button>
          <button className="btn danger-solid" onClick={onConfirm}>{confirmLabel}</button>
        </div>
      </div>
    </div>
  );
}
