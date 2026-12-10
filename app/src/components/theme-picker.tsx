import { Pressable, StyleSheet, View } from 'react-native';

import { CheckIcon } from '@/components/icons';
import { T } from '@/components/text';
import { paletteForStyle, styleFor, themesFor, type StyleId } from '@/constants/styles';
import { BrandSchemes, DefaultBrand, Size, type BrandScheme } from '@/constants/theme';
import { useScheme, useTheme } from '@/hooks/use-theme';

/**
 * Color theme swatches for the current style. A style with its own colors offers them first, as its
 * default; Signal has none, so its default is Transit Navy. Each swatch previews the theme as this
 * style shows it, in the current mode: the page color with the button color inside. The chosen one
 * gets a ring and a check, so the choice never rests on color alone. Undefined means the style's own.
 */
export function ThemePicker({
  styleId,
  value,
  onChange,
}: {
  styleId: StyleId;
  value: BrandScheme | undefined;
  onChange: (v: BrandScheme | undefined) => void;
}) {
  const theme = useTheme();
  const scheme = useScheme();
  const style = styleFor(styleId);
  const fallback = style.palettes ? undefined : DefaultBrand;
  const themes = themesFor(styleId);
  const options = style.palettes ? [undefined, ...themes] : themes;
  const chosen = value && themes.includes(value) ? value : fallback;
  const label = (id: BrandScheme | undefined) => `${id ? BrandSchemes[id].name : style.name}${id === fallback ? ' (default)' : ''}`;
  return (
    <View style={styles.wrap}>
      <View style={styles.row} accessibilityRole="radiogroup" accessibilityLabel="Color theme">
        {options.map((id) => {
          const p = paletteForStyle(styleId, id, scheme);
          const on = id === chosen;
          return (
            <Pressable
              key={id ?? 'style'}
              onPress={() => onChange(id)}
              accessibilityRole="radio"
              accessibilityState={{ checked: on }}
              accessibilityLabel={label(id)}
              style={({ pressed }) => [styles.ring, { borderColor: on ? theme.text : 'transparent' }, pressed && styles.pressed]}>
              <View style={[styles.swatch, { backgroundColor: p.background, borderColor: theme.outline }]}>
                <View style={[styles.dot, { backgroundColor: p.primary }]}>{on ? <CheckIcon color={p.onPrimary} /> : null}</View>
              </View>
            </Pressable>
          );
        })}
      </View>
      <T v="secondary" weight={600}>
        {label(chosen)}
      </T>
    </View>
  );
}

const RING = Size.touchTarget + 8;

const styles = StyleSheet.create({
  wrap: { gap: 8 },
  // On a very narrow phone the swatches wrap rather than shrink under the touch target.
  row: { flexDirection: 'row', flexWrap: 'wrap', justifyContent: 'space-between', rowGap: 8 },
  ring: { width: RING, height: RING, borderRadius: RING / 2, borderWidth: 2, padding: 4 },
  swatch: { flex: 1, borderRadius: RING / 2, borderWidth: 1, alignItems: 'center', justifyContent: 'center' },
  dot: { width: 26, height: 26, borderRadius: 13, alignItems: 'center', justifyContent: 'center' },
  pressed: { opacity: 0.7 },
});
