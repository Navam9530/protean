import { create } from "zustand";
import * as backend from "../backend";
import type { ChangeKey, Connection, NewKey, Provider } from "../backend";

/** The providers Protean can talk to, in the order the screen lists them. */
export const PROVIDERS: { id: Provider; name: string }[] = [
  { id: "openai", name: "OpenAI" },
  { id: "google", name: "Google" },
  { id: "anthropic", name: "Anthropic" },
];

interface Models {
  connections: Connection[]; // the keys and sign-ins, in the order they were made; never what they hold
  loaded: boolean;
  error: string | null;
  load: () => Promise<void>;
  /** These reject with the backend's message, for the dialog that asked to show. */
  add: (body: NewKey) => Promise<void>;
  change: (id: string, body: ChangeKey) => Promise<void>;
  /** Both of these say whether OpenAI confirmed that a sign-in ended (true when there was nothing to end). */
  remove: (id: string) => Promise<boolean>;
  signOut: (id: string) => Promise<boolean>;
  /** After a sign-in: a new connection is added, one that was signed in again takes its place. */
  put: (connection: Connection) => void;
}

export const useModels = create<Models>()((set) => ({
  connections: [],
  loaded: false,
  error: null,
  load: async () => {
    try { set({ connections: await backend.listConnections(), loaded: true, error: null }); }
    catch (e) { set({ error: (e as Error).message }); }
  },
  add: async (body) => {
    const made = await backend.addKey(body);
    set((s) => ({ connections: [...s.connections, made] }));
  },
  change: async (id, body) => {
    const changed = await backend.changeKey(id, body);
    set((s) => ({ connections: s.connections.map((c) => (c.id === id ? changed : c)) }));
  },
  remove: async (id) => {
    const told = await backend.deleteConnection(id);
    set((s) => ({ connections: s.connections.filter((c) => c.id !== id) }));
    return told?.revoked !== false;
  },
  signOut: async (id) => {
    const { connection, revoked } = await backend.signOutConnection(id);
    set((s) => ({ connections: s.connections.map((c) => (c.id === id ? connection : c)) }));
    return revoked;
  },
  put: (connection) =>
    set((s) => ({
      connections: s.connections.some((c) => c.id === connection.id)
        ? s.connections.map((c) => (c.id === connection.id ? connection : c))
        : [...s.connections, connection],
    })),
}));
