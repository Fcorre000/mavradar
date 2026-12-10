import type { CrossingState } from '@/constants/theme';

/** What the train scene shows for a crossing state (the side view in Signal, Clarity and Civic). */
export type ScenePlan = {
  /** Unknown: gray scenery with no train, no gate arms and no lit lamps, so it never implies a state. */
  gray: boolean;
  gates: 'up' | 'down' | 'none';
  lamps: 'dark' | 'lit' | 'flashing' | 'gray';
  /** 'approaching': a locomotive coming toward the road; 'consist': freight cars across the road. */
  train: 'none' | 'approaching' | 'consist';
  /** Cars move only for an approaching or blocked train, and only when motion is allowed. */
  moving: boolean;
};

/** `motion` is false with reduced motion, off screen, or in the background: then nothing moves and lamps stay lit. */
export function scenePlan(state: CrossingState, motion: boolean): ScenePlan {
  const known = state !== 'unknown';
  const near = state === 'approaching' || state === 'blocked' || state === 'stopped';
  return {
    gray: !known,
    gates: !known ? 'none' : near ? 'down' : 'up',
    lamps: !known ? 'gray' : !near ? 'dark' : motion ? 'flashing' : 'lit',
    train: state === 'approaching' ? 'approaching' : state === 'blocked' || state === 'stopped' ? 'consist' : 'none',
    moving: motion && (state === 'approaching' || state === 'blocked'),
  };
}
