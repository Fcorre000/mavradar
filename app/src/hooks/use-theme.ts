/**
 * Learn more about light and dark modes:
 * https://docs.expo.dev/guides/color-schemes/
 */

import { paletteForStyle, styleFor, type AppStyle } from '@/constants/styles';
import type { Palette } from '@/constants/theme';
import { useColorScheme } from '@/hooks/use-color-scheme';
import { useApp } from '@/state/store';

/** 'light' or 'dark'. Follows Settings > Appearance, which sets the app's color scheme. */
export function useScheme(): 'light' | 'dark' {
  const scheme = useColorScheme();
  return scheme === 'dark' ? 'dark' : 'light';
}

/** The style chosen in Settings > Appearance: type, shapes, spacing and sizes. */
export function useStyle(): AppStyle {
  return styleFor(useApp((s) => s.prefs.style));
}

/** The palette in the current scheme: the theme picked for this style, or the style's own colors. */
export function useTheme(): Palette {
  const style = useApp((s) => s.prefs.style);
  const brand = useApp((s) => s.prefs.themes[s.prefs.style]);
  return paletteForStyle(style, brand, useScheme());
}
