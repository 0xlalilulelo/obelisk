import { create } from 'zustand';

export type CenterTab = 'plan' | 'coach' | 'log' | 'analytics' | 'settings';
export type Theme = 'dark' | 'light';

const THEME_KEY = 'obelisk.theme';

function initialTheme(): Theme {
  try {
    return localStorage?.getItem(THEME_KEY) === 'light' ? 'light' : 'dark';
  } catch {
    return 'dark'; // non-browser env (tests) or storage disabled
  }
}

interface AppState {
  activeBlockId: string | null;
  activeTab: CenterTab;
  newBlockOpen: boolean;
  commandPaletteOpen: boolean;
  theme: Theme;

  setActiveBlock: (id: string | null) => void;
  setActiveTab: (tab: CenterTab) => void;
  setNewBlockOpen: (open: boolean) => void;
  setCommandPaletteOpen: (open: boolean) => void;
  setTheme: (theme: Theme) => void;
  toggleTheme: () => void;
}

export const useAppStore = create<AppState>((set, get) => ({
  activeBlockId: null,
  activeTab: 'plan',
  newBlockOpen: false,
  commandPaletteOpen: false,
  theme: initialTheme(),

  setActiveBlock: (id) => set({ activeBlockId: id }),
  setActiveTab: (tab) => set({ activeTab: tab }),
  setNewBlockOpen: (open) => set({ newBlockOpen: open }),
  setCommandPaletteOpen: (open) => set({ commandPaletteOpen: open }),
  setTheme: (theme) => {
    try {
      localStorage?.setItem(THEME_KEY, theme);
    } catch {
      /* storage unavailable — keep in-memory only */
    }
    set({ theme });
  },
  toggleTheme: () => get().setTheme(get().theme === 'dark' ? 'light' : 'dark'),
}));
