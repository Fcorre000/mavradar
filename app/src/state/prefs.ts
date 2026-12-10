import AsyncStorage from '@react-native-async-storage/async-storage';

import { DefaultStyle, Styles, type StyleId } from '@/constants/styles';
import { BrandSchemes, type BrandScheme } from '@/constants/theme';
import type { AlertType } from '@/domain/alerts';
import { MAPS_APP_NAME, type MapsApp } from '@/domain/directions';

export type Appearance = 'system' | 'light' | 'dark';

/** Choices the person makes. Saved on the device only; nothing here leaves the phone. */
export interface Prefs {
  following: string[];
  alertTypes: Record<AlertType, boolean>;
  minBlockMin: 1 | 3 | 5;
  /** 0 = all day, 1 = weekdays 7 to 9 AM and 4 to 7 PM. */
  commute: 0 | 1;
  /** 0 = off, 1 = 10 PM to 6 AM. */
  quiet: 0 | 1;
  appearance: Appearance;
  /** App style: type, shapes and layout. */
  style: StyleId;
  /**
   * The color theme picked in each style, remembered per style. A style with none shows its own
   * colors (Signal, which has none, shows Transit Navy). Status colors are the same in every theme.
   */
  themes: Partial<Record<StyleId, BrandScheme>>;
  tipDismissed: boolean;
  /** App opens, for the one-time second-visit tip. */
  launches: number;
  /** Local date (YYYY-MM-DD) that "Mute today" applies to. */
  mutedDay: string | null;
  /** The maps app Directions opens. Null: the phone's default (Apple Maps on iOS, Google Maps elsewhere). */
  mapsApp: MapsApp | null;
}

export const defaultPrefs: Prefs = {
  following: [],
  alertTypes: { blocked: true, cleared: true, stopped: true, approaching: false, },
  minBlockMin: 1,
  commute: 0,
  quiet: 0,
  appearance: 'system',
  style: DefaultStyle,
  themes: {},
  tipDismissed: false,
  launches: 0,
  mutedDay: null,
  mapsApp: null,
};

const KEY = 'mavradar.prefs.v1';

export async function loadPrefs(): Promise<Prefs> {
  try {
    const raw = await AsyncStorage.getItem(KEY);
    if (!raw) return defaultPrefs;
    // `theme` is the single theme older builds saved; only Signal used it.
    const { theme, themes, ...saved } = JSON.parse(raw) as Partial<Prefs> & { theme?: string };
    // A theme or style saved by another build may not exist in this one.
    const style = saved.style && saved.style in Styles ? saved.style : DefaultStyle;
    const mapsApp = saved.mapsApp && saved.mapsApp in MAPS_APP_NAME ? saved.mapsApp : null;
    const picked = Object.entries({ signal: theme, ...themes }).filter(
      ([id, brand]) => id in Styles && typeof brand === 'string' && brand in BrandSchemes,
    );
    return {
      ...defaultPrefs,
      ...saved,
      style,
      mapsApp,
      themes: Object.fromEntries(picked) as Prefs['themes'],
      alertTypes: { ...defaultPrefs.alertTypes, ...saved.alertTypes },
    };
  } catch {
    return defaultPrefs;
  }
}

export function savePrefs(prefs: Prefs) {
  AsyncStorage.setItem(KEY, JSON.stringify(prefs)).catch(() => {});
}

export function localDay(ms: number): string {
  const d = new Date(ms);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}
