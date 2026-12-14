import { useToast } from "../state/toast";

/** The small message in the top right corner (see state/toast.ts), with its button if it has one. */
export default function Toast() {
  const toast = useToast((t) => t.toast);
  const dismiss = useToast((t) => t.dismiss);
  if (!toast) return null;
  const { button } = toast;
  return (
    <div key={toast.n} className={`toast ${toast.kind}`} role={toast.kind === "error" ? "alert" : "status"}>
      <span>{toast.text}</span>
      {button && <button className="toast-button" onClick={() => { dismiss(); button.run(); }}>{button.label}</button>}
    </div>
  );
}
