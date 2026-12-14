/** Thin fetch wrapper for the backend. Errors carry the backend's `{error: {code, message, issues?}}`. */
import type { Issue } from "./types/issue";

export class ApiError extends Error {
  constructor(public code: string, message: string, public issues: Issue[] = []) {
    super(message);
  }
}

const NETWORK = "Cannot reach the Protean backend. Is it running?";

/** A JSON object becomes a JSON body; FormData (uploads) is sent as it is. */
function init(method: string, body?: unknown, signal?: AbortSignal): RequestInit {
  if (body === undefined) return { method, signal };
  if (body instanceof FormData) return { method, body, signal };
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal };
}

async function failure(res: Response): Promise<ApiError> {
  const body = await res.json().catch(() => null);
  return new ApiError(body?.error?.code ?? "unknown", body?.error?.message ?? `Request failed (${res.status})`, body?.error?.issues ?? []);
}

export async function api<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`/api${path}`, init(method, body));
  } catch {
    throw new ApiError("network", NETWORK);
  }
  if (!res.ok) throw await failure(res);
  return (await res.json().catch(() => null)) as T; // 204 has no body
}

/** Called for every event except the last one (`done` or `error`). */
export type OnEvent = (event: string, data: Record<string, any>) => void;

/**
 * POST and read the server-sent events. Resolves with the `done` data, rejects with an ApiError
 * for an `error` event (or a failure before streaming started, which is a normal error response).
 * Aborting `signal` ends the operation on the backend too, and rejects with the code `aborted`.
 */
export async function stream<T>(path: string, body: unknown, onEvent: OnEvent, signal?: AbortSignal): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`/api${path}`, init("POST", body, signal));
  } catch {
    throw new ApiError(signal?.aborted ? "aborted" : "network", signal?.aborted ? "Cancelled." : NETWORK);
  }
  if (!res.ok) throw await failure(res);
  if (!res.body) throw new ApiError("unknown", "The backend sent no data.");
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    let chunk: ReadableStreamReadResult<string>;
    try {
      chunk = await reader.read();
    } catch {
      throw new ApiError(signal?.aborted ? "aborted" : "network", signal?.aborted ? "Cancelled." : "The connection to the backend was lost.");
    }
    if (chunk.done) throw new ApiError("unknown", "The operation ended without a result.");
    buffer += chunk.value;
    let end: number;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const frame = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      const event = /^event: (.*)$/m.exec(frame)?.[1];
      const data = JSON.parse(/^data: (.*)$/m.exec(frame)?.[1] ?? "{}");
      if (event === "done") return data as T; // the server ends the stream itself; cancelling it can hide the body in DevTools
      if (event === "error") throw new ApiError(data.code ?? "unknown", data.message ?? "Failed.", data.issues ?? []);
      if (event) onEvent(event, data);
    }
  }
}

/** A folder picked from the user's computer, as multipart parts named by relative path. */
export function folderForm(files: FileList | File[], extra: Record<string, string> = {}): FormData {
  const form = new FormData();
  for (const [k, v] of Object.entries(extra)) form.append(k, v);
  for (const f of Array.from(files)) form.append("files", f, f.webkitRelativePath || f.name);
  return form;
}

/** What a picked folder had left out, in words ("" when nothing was). */
export const skippedNote = (n: number) =>
  n === 0 ? "" : `${n} file${n === 1 ? "" : "s"} left out (.gitignore files, node_modules, caches).`;

/**
 * The files of a picked folder that are worth uploading. The backend decides, so the browser and
 * the server always leave out the same files: what the folder's .gitignore files list, and
 * node_modules, caches and the like. Only the paths and the .gitignore texts are sent. `kind` is a
 * skill, MCP server or hook folder ("item"), or a whole family folder ("family").
 */
export async function pickable(files: File[], kind: "item" | "family"): Promise<{ files: File[]; skipped: number }> {
  const path = (f: File) => f.webkitRelativePath || f.name;
  const gitignores: Record<string, string> = {};
  for (const f of files) if (f.name === ".gitignore") gitignores[path(f)] = await f.text();
  const { keep } = await api<{ keep: string[] }>("/picks/filter", "POST", { kind, paths: files.map(path), gitignores });
  const wanted = new Set(keep);
  const kept = files.filter((f) => wanted.has(path(f)));
  return { files: kept, skipped: files.length - kept.length };
}
