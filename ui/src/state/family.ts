export const NO_FOLDER_ID = "The folder name must contain letters or digits.";

/** The id a picked folder gets: its own name, as a slug ("" when that leaves nothing). */
export const folderId = (files: File[]) => slugify(files[0].webkitRelativePath.split("/")[0]);

/** "Code Review Crew" -> "code-review-crew". Becomes the repo part of the family name. */
export function slugify(name: string): string {
  return name.trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
}

const dateFmt = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric" });

/** A byte count for a card: 812 B, 14.2 KB, 3.1 MB. */
export function bytes(n: number) {
  if (n < 1000) return `${n} B`;
  if (n < 1_000_000) return `${(n / 1000).toFixed(1)} KB`;
  return `${(n / 1_000_000).toFixed(1)} MB`;
}

/** "5m ago", "3d ago", or a date for anything older than a month. */
export function ago(t?: number) {
  if (!t) return "—";
  const m = Math.round((Date.now() - t) / 60000);
  if (m < 1) return "just now";
  if (m < 60) return `${m}m ago`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h}h ago`;
  const d = Math.round(h / 24);
  return d < 30 ? `${d}d ago` : dateFmt.format(t);
}
