import { STATE_WORD } from './copy';
import type { CrossingState } from './types';

export type Announcement = { text: string; haptic: 'warning' | 'success' | null };

/**
 * What to say, and feel, when the crossing on screen changes state while Status is open. Nothing
 * on the first reading or when the user switches crossings: only a real change of state.
 */
export function stateChangeAnnouncement(
  prev: { id: string; state: CrossingState } | null,
  next: { id: string; state: CrossingState },
  name: string,
): Announcement | null {
  if (!prev || prev.id !== next.id || prev.state === next.state) return null;
  const text = next.state === 'unknown' ? `${name} status is unknown.` : `${name} is now ${STATE_WORD[next.state].toLowerCase()}.`;
  const haptic = next.state === 'blocked' || next.state === 'stopped' ? 'warning' : next.state === 'clear' ? 'success' : null;
  return { text, haptic };
}
