import type { McpValues } from "../backend";
import type { Hook, McpEntry } from "../types/family";

/** A draft or a family answers with which names have a value, never the values (see backend.ts). An
 * entry that is renamed, or whose agent is, must take its values along, so they are fetched first and
 * join the ones the editor knows: those win, being newer. */

const unseenIn = (stored: string[] | undefined, known: Record<string, string> | undefined) =>
  (stored ?? []).some((n) => !(n in (known ?? {})));

/** Whether the server has a value the editor has not seen. */
export const unseenMcp = (m: McpEntry) =>
  unseenIn(m.clientHeaderStored, m.clientHeaderValues) || unseenIn(m.serverEnvStored, m.serverEnvValues) ||
  (Boolean(m.oauthClientSecretStored) && m.oauthClientSecretValue === undefined);

export const withMcpValues = (m: McpEntry, got: McpValues): McpEntry => ({
  ...m,
  clientHeaderValues: { ...got.clientHeaders, ...m.clientHeaderValues },
  serverEnvValues: { ...got.serverEnv, ...m.serverEnvValues },
  oauthClientSecretValue: m.oauthClientSecretValue ?? got.oauthClientSecret ?? undefined,
});

/** Whether the hook has a value the editor has not seen. */
export const unseenHook = (h: Hook) => unseenIn(h.envStored, h.envValues);

export const withHookValues = (h: Hook, got: Record<string, string>): Hook => ({ ...h, envValues: { ...got, ...h.envValues } });
