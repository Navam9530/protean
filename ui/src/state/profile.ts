import { create } from "zustand";
import { api, ApiError, stream } from "../api";

export interface ProfileData {
  source: "hostname" | "github" | null; // null until the first-run choice is made
  owner: string; // id prefix + display name
  avatarUrl: string | null;
}

/** A sign-in with GitHub that has not ended: waiting (for the code, then for the approval), or how it ended. */
export interface LoginStatus {
  state: "pending" | "denied" | "expired" | "error";
  userCode?: string; // once GitHub has given one
  verificationUri?: string;
  expiresAt?: number; // when the code ends, in milliseconds since 1970
  error?: string | null;
}

interface Profile extends ProfileData {
  loaded: boolean;
  loadError: string | null;
  login: LoginStatus | null; // null = choice screen, otherwise device-flow progress (told by a stream, not asked for)
  /** Re-opens the sign-in popup (after the user previously skipped it). */
  authOpen: boolean;
  load: () => Promise<void>;
  openAuth: () => void;
  closeAuth: () => void;
  startLogin: () => Promise<void>;
  backToChoice: () => Promise<void>;
  continueWithHostname: () => Promise<void>;
  logout: () => Promise<void>;
}

let signing: AbortController | undefined; // the sign-in going on: aborting it ends it on the backend too

export const useProfile = create<Profile>()((set, get) => {
  const apply = (p: ProfileData) => set({ ...p, loaded: true, loadError: null });
  const fail = (e: unknown) => set({ login: { state: "error", error: (e as Error).message } });

  return {
    source: null,
    owner: "",
    avatarUrl: null,
    loaded: false,
    loadError: null,
    login: null,
    authOpen: false,

    load: async () => {
      try { apply(await api<ProfileData>("/profile")); }
      catch (e) { set({ loadError: (e as Error).message }); }
    },
    openAuth: () => set({ authOpen: true, login: null }),
    closeAuth: () => { void get().backToChoice(); set({ authOpen: false }); },

    // The steps of a sign-in are listed in src/protean/modules/account/github_login.py. This is the UI's part:
    // step 1 (the blank tab), step 2 (the stream), steps 5-6 (the code arrives; show it, point the tab) and step 12 (done).
    startLogin: async () => {
      // Step 1: open the tab now, inside the click, or the popup blocker stops it; point it at GitHub once we have the URL.
      const tab = window.open("about:blank", "_blank");
      let sent = false; // the tab has been pointed at GitHub
      signing?.abort();
      const mine = (signing = new AbortController());
      set({ login: { state: "pending" } });
      try {
        // Step 2: the backend polls GitHub (steps 8-9) and tells us: `code` when the person is to approve it, then `done`.
        const done = await stream<{ profile: ProfileData }>("/profile/github/sign-in", undefined, (event, data) => {
          if (event !== "code") return; // steps 5-6: show the code (the dialog does) and point the tab at GitHub
          set({ login: { state: "pending", userCode: data.userCode, verificationUri: data.verificationUri, expiresAt: Date.now() + data.expiresIn * 1000 } });
          if (tab && data.verificationUri) { tab.opener = null; tab.location.href = data.verificationUri; sent = true; }
          else tab?.close();
        }, mine.signal);
        apply(done.profile); // step 12: the `done` event carries the profile, so there is nothing to ask for
        set({ login: null, authOpen: false });
      } catch (e) {
        if (mine.signal.aborted) return; // the person went back: there is nothing to show
        if (!sent) tab?.close();
        const err = e as ApiError;
        if (err.code === "already_signed_in") { await get().load(); set({ login: null, authOpen: false }); }
        else if (err.code === "login_denied") set({ login: { state: "denied" } });
        else if (err.code === "login_expired") set({ login: { state: "expired" } });
        else fail(e);
      }
    },
    backToChoice: async () => {
      signing?.abort(); // ends the sign-in on the backend: nothing goes on polling GitHub
      signing = undefined;
      set({ login: null });
    },
    logout: async () => {
      try { apply(await api<ProfileData>("/profile/github/sign-out", "POST")); }
      catch (e) { set({ loadError: (e as Error).message }); }
    },
    continueWithHostname: async () => {
      try { apply(await api<ProfileData>("/profile/skip-github", "POST")); set({ authOpen: false }); }
      catch (e) { fail(e); }
    },
  };
});

/** True when the signed-in GitHub user is the owner of the repo (GitHub logins are case-insensitive). */
export const ownsRepo = (p: Pick<ProfileData, "source" | "owner">, repoOwner: string) =>
  p.source === "github" && p.owner.toLowerCase() === repoOwner.toLowerCase();
