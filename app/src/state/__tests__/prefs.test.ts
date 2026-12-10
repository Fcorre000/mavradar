import AsyncStorage from '@react-native-async-storage/async-storage';

import { defaultPrefs, loadPrefs } from '../prefs';

jest.mock('@react-native-async-storage/async-storage', () => jest.requireActual('@react-native-async-storage/async-storage/jest/async-storage-mock'));

const save = (prefs: object) => AsyncStorage.setItem('mavradar.prefs.v1', JSON.stringify(prefs));

beforeEach(() => AsyncStorage.clear());

test('a fresh install picks no theme, so every style shows its own colors', async () => {
  expect((await loadPrefs()).themes).toEqual({});
  expect(defaultPrefs.themes).toEqual({});
});

test("an older build's single theme carries over to Signal, the only style that used it", async () => {
  await save({ theme: 'cobalt', style: 'clarity' });

  const prefs = await loadPrefs();

  expect(prefs.themes).toEqual({ signal: 'cobalt' });
  expect(prefs.style).toBe('clarity');
  expect(prefs).not.toHaveProperty('theme');
});

test('each style keeps its own pick, and picks this build does not know are dropped', async () => {
  await save({ theme: 'cobalt', themes: { signal: 'graphite', clarity: 'railtie', civic: 'neon', future: 'cobalt' } });

  expect((await loadPrefs()).themes).toEqual({ signal: 'graphite', clarity: 'railtie' });
});
