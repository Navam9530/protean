import { Download, Import, Pencil, Plus, FileText, Trash2, Upload } from "lucide-react";
import { useState } from "react";
import { useStore } from "../../state/store";
import { useMarketplace } from "../../state/marketplace";
import { ago, bytes } from "../../state/family";
import NewFamilyDialog from "../../components/NewFamilyDialog";
import type { CardFields } from "../../backend";
import ConfirmDialog from "../../components/ConfirmDialog";
import TreeThumb from "../../components/TreeThumb";
import RevealButton from "../../components/RevealButton";
import PublishDialog from "../../components/PublishDialog";
import { ownsRepo, useProfile } from "../../state/profile";

interface Card extends CardFields { kind: "family" | "draft"; publishedFamilyVersion?: string | null; listed?: boolean; unsaved?: boolean }

export default function Families() {
  const { families, drafts, listError, createBlank, openFamily, removeFamily, removeDraft } = useStore();
  const [toDelete, setToDelete] = useState<Card | null>(null);
  const [creating, setCreating] = useState(false);
  const [publishing, setPublishing] = useState<string | null>(null);
  const profile = useProfile();
  const publishedFamily = families.find((f) => f.name === publishing);
  const [error, setError] = useState<string | null>(null);
  const openMarketplace = useMarketplace((m) => m.open);

  const attempt = (job: Promise<unknown>) => job.then(() => setError(null), (e: Error) => setError(e.message));
  const saved: Card[] = families.map((f) => ({ ...f, kind: "family" as const }));
  const standalone: Card[] = drafts.map((d) => ({ ...d, kind: "draft" as const }));

  const grid = (cards: Card[]) => (
    <div className="grid">
      {cards.map((c) => (
        <div key={`${c.kind}:${c.name}`} className="card" role="button" tabIndex={0}
          onClick={() => void attempt(openFamily(c.name))}
          onKeyDown={(e) => e.key === "Enter" && void attempt(openFamily(c.name))}>
          <button className="btn ghost icon del" title={c.kind === "family" ? "Delete family" : "Discard draft"} onClick={(e) => { e.stopPropagation(); setToDelete(c); }}>
            <Trash2 size={14} />
          </button>
          <RevealButton className="btn ghost icon reveal" name={c.name} />
          {c.kind === "family" && (
            <a className="btn ghost icon export" href={`/api/families/${c.name}/export`} download title="Download the saved family as a zip" onClick={(e) => e.stopPropagation()}>
              <Download size={14} />
            </a>
          )}
          {c.kind === "family" && ownsRepo(profile, c.name.split("_")[0]) && (
            c.publishedFamilyVersion === c.familyVersion ? (
              <button className="btn ghost icon pub" disabled={c.unsaved}
                title={c.unsaved ? "Save or discard your unsaved changes first" : "Up to date on GitHub. Edit the README or license"}
                onClick={(e) => { e.stopPropagation(); setPublishing(c.name); }}>
                <FileText size={14} />
              </button>
            ) : (
              <button className="btn ghost icon pub" disabled={c.unsaved}
                title={c.unsaved ? "Save or discard your unsaved changes first" : "Publish to GitHub"}
                onClick={(e) => { e.stopPropagation(); setPublishing(c.name); }}>
                <Upload size={14} />
              </button>
            )
          )}
          <div className="thumb-wrap"><TreeThumb tree={c.tree} /></div>
          <div className="card-body">
            <h3>{c.name}<span className="ver-inline">v{c.familyVersion}</span></h3>
            {c.unsaved && (
              <button className="editing-tag" title="Open your unsaved changes" onClick={(e) => { e.stopPropagation(); void attempt(openFamily(c.name)); }}>
                <Pencil size={10} /> Unsaved changes
              </button>
            )}
            {c.kind === "family" && c.publishedFamilyVersion && (
              <span className="pub-tag">{c.publishedFamilyVersion === c.familyVersion ? `Published v${c.publishedFamilyVersion}` : `Published v${c.publishedFamilyVersion} · changes to publish`}{!c.listed && " · not listed"}</span>
            )}
            <p className="desc">{c.description || "No description"}</p>
            <dl className="facts">
              <div><dt>Root agent</dt><dd title={c.rootName}>{c.rootName}</dd></div>
              <div><dt>Agents</dt><dd>{c.agentCount}</dd></div>
              <div><dt>Chats</dt><dd>{c.chatCount}</dd></div>
              <div><dt>Size</dt><dd>{bytes(c.size)}</dd></div>
              <div><dt>Modified</dt><dd>{ago(c.updatedAt)}</dd></div>
              <div><dt>Accessed</dt><dd>{ago(c.accessedAt)}</dd></div>
            </dl>
          </div>
        </div>
      ))}
    </div>
  );

  return (
    <div className="page">
      <div className="families">
        <div className="page-head">
          <div>
            <h1>Families</h1>
          </div>
          <div className="head-actions">
            <button className="btn" onClick={() => openMarketplace({ kind: "family" })}><Import size={14} /> Import</button>
            <button className="btn primary" onClick={() => setCreating(true)}><Plus size={15} /> New family</button>
          </div>
        </div>
        {(listError || error) && <div className="mp-error">{error ?? listError}</div>}
        {saved.length === 0 && standalone.length === 0 ? (
          <div className="empty">
            <h2>No families yet</h2>
            <span>Use “New family” to start composing agents, or “Import” to browse the marketplace.</span>
          </div>
        ) : (
          <>
            {saved.length > 0 && (
              <>
                {standalone.length > 0 && <h2 className="section first">Saved</h2>}
                {grid(saved)}
              </>
            )}
            {standalone.length > 0 && (
              <>
                {saved.length > 0 && <hr className="divider" />}
                <h2 className={`section${saved.length === 0 ? " first" : ""}`}>Drafts <span>{standalone.length} not saved as families yet</span></h2>
                {grid(standalone)}
              </>
            )}
          </>
        )}
      </div>
      {creating && (
        <NewFamilyDialog existing={[...families, ...drafts].map((f) => f.name)} onCancel={() => setCreating(false)}
          onCreate={async (repo) => { await createBlank(repo); setCreating(false); }} />
      )}
      {publishing && <PublishDialog name={publishing} listed={publishedFamily?.publishedFamilyVersion ? publishedFamily.listed : null} onClose={() => { setPublishing(null); void useStore.getState().refresh(); }} />}
      {toDelete && (
        <ConfirmDialog title={toDelete.kind === "family" ? `Delete “${toDelete.name}”?` : `Discard “${toDelete.name}”?`}
          confirmLabel={toDelete.kind === "family" ? "Delete family" : "Discard draft"}
          onCancel={() => setToDelete(null)}
          onConfirm={() => { const c = toDelete; setToDelete(null); void attempt(c.kind === "family" ? removeFamily(c.name) : removeDraft(c.name)); }}>
          {toDelete.kind === "family"
            ? "This removes the saved family from this device. Unsaved changes you have in a draft of it are kept. This can’t be undone."
            : "This deletes the draft and everything uploaded to it. This can’t be undone."}
        </ConfirmDialog>
      )}
    </div>
  );
}
