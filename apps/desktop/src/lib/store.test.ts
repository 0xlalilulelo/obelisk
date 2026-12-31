import { beforeEach, describe, expect, it } from 'vitest';

import { useAppStore } from './store';

describe('useAppStore', () => {
  beforeEach(() => {
    useAppStore.setState({
      activeBlockId: null,
      activeTab: 'plan',
      newBlockOpen: false,
      commandPaletteOpen: false,
    });
  });

  it('sets the active block', () => {
    useAppStore.getState().setActiveBlock('block-1');
    expect(useAppStore.getState().activeBlockId).toBe('block-1');
  });

  it('switches the center tab', () => {
    useAppStore.getState().setActiveTab('coach');
    expect(useAppStore.getState().activeTab).toBe('coach');
  });

  it('toggles the new-block modal and command palette', () => {
    useAppStore.getState().setNewBlockOpen(true);
    useAppStore.getState().setCommandPaletteOpen(true);
    expect(useAppStore.getState().newBlockOpen).toBe(true);
    expect(useAppStore.getState().commandPaletteOpen).toBe(true);
  });

  it('toggles the theme between dark and light', () => {
    useAppStore.setState({ theme: 'dark' });
    useAppStore.getState().toggleTheme();
    expect(useAppStore.getState().theme).toBe('light');
    useAppStore.getState().toggleTheme();
    expect(useAppStore.getState().theme).toBe('dark');
  });
});
