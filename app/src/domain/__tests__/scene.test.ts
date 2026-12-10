import { scenePlan } from '@/domain/scene';

// What the side-view train scene shows (Signal, Clarity, Civic). The status card says the state in
// words; the scene must never contradict it, and Unknown must never look like a calm crossing.

test('clear: an empty track, gates up, lamps dark', () => {
  expect(scenePlan('clear', true)).toEqual({ gray: false, gates: 'up', lamps: 'dark', train: 'none', moving: false });
});

test('approaching: the locomotive rolls in, gates down, lamps flash', () => {
  expect(scenePlan('approaching', true)).toEqual({ gray: false, gates: 'down', lamps: 'flashing', train: 'approaching', moving: true });
});

test('blocked: cars roll through; stopped: the same cars stand still', () => {
  expect(scenePlan('blocked', true)).toMatchObject({ gates: 'down', lamps: 'flashing', train: 'consist', moving: true });
  expect(scenePlan('stopped', true)).toMatchObject({ gates: 'down', lamps: 'flashing', train: 'consist', moving: false });
});

test('unknown: gray, with no train, no gate arms and no lit lamps', () => {
  expect(scenePlan('unknown', true)).toEqual({ gray: true, gates: 'none', lamps: 'gray', train: 'none', moving: false });
});

test('with reduced motion (or off screen) nothing moves and the lamps stay lit', () => {
  for (const state of ['approaching', 'blocked', 'stopped'] as const) {
    expect(scenePlan(state, false)).toMatchObject({ lamps: 'lit', moving: false });
  }
});
