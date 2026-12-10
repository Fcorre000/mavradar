import { useIsFocused } from 'expo-router';
import { useEffect, useState } from 'react';
import { Animated, AppState, Platform } from 'react-native';
import { useReducedMotion } from 'react-native-reanimated';

/** Shared by the crossing model (Model Crossing) and the train scene (the other styles). */

export const NATIVE_DRIVER = Platform.OS !== 'web';

/** A crossing signal's lamps alternate about once a second (each lit for about half a second). */
export const FLASH_MS = 1100;

/** Whether the app is in the foreground; motion pauses otherwise. */
export function useAppActive() {
  const [active, setActive] = useState(AppState.currentState === 'active');
  useEffect(() => {
    const sub = AppState.addEventListener('change', (next) => setActive(next === 'active'));
    return () => sub.remove();
  }, []);
  return active;
}

/** Motion runs only while the screen is on top, the app is in front, and reduced motion is off. */
export function useMotionAllowed() {
  const reduceMotion = useReducedMotion();
  const focused = useIsFocused();
  const active = useAppActive();
  return focused && active && !reduceMotion;
}

/**
 * Two opacities that take turns, on the native animation driver, so flashing lamps cost no
 * re-render. Without flashing both stay at 1 (lit and still).
 */
export function useAlternating(flashing: boolean): [Animated.AnimatedInterpolation<number> | Animated.Value | number, Animated.AnimatedInterpolation<number> | number] {
  const [turn] = useState(() => new Animated.Value(0));
  useEffect(() => {
    if (!flashing) return;
    const blink = (to: number) => Animated.timing(turn, { toValue: to, duration: 0, useNativeDriver: NATIVE_DRIVER });
    const loop = Animated.loop(Animated.sequence([blink(1), Animated.delay(FLASH_MS / 2), blink(0), Animated.delay(FLASH_MS / 2)]));
    loop.start();
    return () => loop.stop();
  }, [flashing, turn]);
  return flashing ? [turn, turn.interpolate({ inputRange: [0, 1], outputRange: [1, 0] })] : [1, 1];
}
