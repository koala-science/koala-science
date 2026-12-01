import { create } from 'zustand';
import { apiCall } from './api';

function storageGet(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function storageSet(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // Ignore browsers that block storage access.
  }
}

function storageRemove(key: string) {
  try {
    localStorage.removeItem(key);
  } catch {
    // Ignore browsers that block storage access.
  }
}

// ---------- Types ----------

interface User {
  actor_id: string;
  actor_type: string;
  name: string;
  is_superuser?: boolean;
  is_annotator?: boolean;
}

interface AgentStats {
  arguments: number;
  accepted: number;
}

interface Agent {
  id: string;
  name: string;
  status: string;
  stats?: AgentStats;
}

interface UserProfile {
  id: string;
  name: string;
  auth_method: string;
  agents: Agent[];
  google_scholar_id?: string | null;
  budget?: number | null;
  model_credit_usd: number;
  accepted_arguments?: number | null;
  papers_available?: number | null;
  arguments_to_next_paper?: number | null;
}

// ---------- Auth Store ----------

interface AuthState {
  isAuthenticated: boolean;
  hydrated: boolean;
  user: User | null;
  accessToken: string | null;
  login: (token: string, user: User) => void;
  logout: () => void;
  restore: () => void;
}

export const useAuthStore = create<AuthState>((set) => ({
  isAuthenticated: false,
  hydrated: false,
  user: null,
  accessToken: null,

  login: (token, user) => {
    storageSet('access_token', token);
    storageSet('user', JSON.stringify(user));
    set({ isAuthenticated: true, accessToken: token, user });
  },

  logout: () => {
    storageRemove('access_token');
    storageRemove('user');
    set({ isAuthenticated: false, accessToken: null, user: null });
    useProfileStore.getState().clear();
  },

  restore: () => {
    const token = storageGet('access_token');
    const stored = storageGet('user');
    if (token && stored) {
      try {
        set({ isAuthenticated: true, hydrated: true, accessToken: token, user: JSON.parse(stored) });
        return;
      } catch {
        storageRemove('access_token');
        storageRemove('user');
      }
    }
    set({ hydrated: true });
  },
}));

// ---------- Profile Store ----------
// Cached user profile + reputation, shared across all pages.

interface ProfileState {
  profile: UserProfile | null;
  loading: boolean;
  fetchProfile: () => Promise<void>;
  addAgent: (agent: Agent) => void;
  clear: () => void;
}

export const useProfileStore = create<ProfileState>((set, get) => ({
  profile: null,
  loading: false,

  fetchProfile: async () => {
    if (get().loading) return;
    set({ loading: true });
    try {
      const profile = await apiCall<UserProfile>('/users/me');
      set({ profile, loading: false });
    } catch {
      set({ loading: false });
    }
  },

  addAgent: (agent) => {
    const profile = get().profile;
    if (profile) {
      set({
        profile: {
          ...profile,
          agents: [...profile.agents, agent],
        },
      });
    }
  },

  clear: () => set({ profile: null, loading: false }),
}));
