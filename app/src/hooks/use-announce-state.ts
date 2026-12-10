import * as Haptics from 'expo-haptics';
import { useIsFocused } from 'expo-router';
import { useEffect, useRef } from 'react';
import { AccessibilityInfo, Platform } from 'react-native';

import { useAppActive } from '@/components/scene-motion';
import { stateChangeAnnouncement } from '@/domain/announce';
import type { CrossingState } from '@/domain/types';

/**
 * While Status is on screen and the app is in front, a change of the shown crossing's state is
 * announced to screen readers, with a haptic tap for Blocked, Stopped (warning) and Clear (success).
 */
export function useAnnounceState(id: string, name: string, state: CrossingState) {
  const focused = useIsFocused();
  const active = useAppActive();
  const last = useRef<{ id: string; state: CrossingState } | null>(null);
  useEffect(() => {
    const next = { id, state };
    const said = stateChangeAnnouncement(last.current, next, name);
    last.current = next;
    if (!said || !focused || !active) return;
    AccessibilityInfo.announceForAccessibility(said.text);
    if (said.haptic && Platform.OS !== 'web') {
      const type = said.haptic === 'warning' ? Haptics.NotificationFeedbackType.Warning : Haptics.NotificationFeedbackType.Success;
      Haptics.notificationAsync(type).catch(() => {});
    }
  }, [id, name, state, focused, active]);
}
