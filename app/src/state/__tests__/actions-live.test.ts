import { onAuthStateChanged, signInAnonymously } from 'firebase/auth';
import { AppState, type AppStateStatus } from 'react-native';

import { source } from '@/data';

import { startApp } from '../actions';

// Live mode: Firestore only answers a signed-in user.
jest.mock('firebase/auth', () => ({ onAuthStateChanged: jest.fn(), signInAnonymously: jest.fn() }));
jest.mock('@/lib/firebase', () => ({ auth: { currentUser: null, authStateReady: jest.fn().mockResolvedValue(undefined) } }));
jest.mock('@/data', () => ({ source: { kind: 'live', subscribe: jest.fn() }, demoEngine: { controls: jest.fn(() => ({})) } }));
jest.mock('@/lib/alert-delivery', () => ({ deliverAlert: jest.fn(), onAlertTapped: jest.fn(), registerAlertActions: jest.fn(() => Promise.resolve()) }));
jest.mock('@/lib/push', () => ({ getAlertPermission: jest.fn(() => new Promise(() => {})), registerDevice: jest.fn(), requestAlertPermission: jest.fn() }));
jest.mock('@/lib/style-fonts', () => ({ loadStyleFonts: jest.fn() }));
jest.mock('@/lib/theme-transition', () => ({ withThemeTransition: jest.fn() }));
jest.mock('../prefs', () => ({ loadPrefs: jest.fn(() => new Promise(() => {})), savePrefs: jest.fn(), localDay: jest.fn() }));
jest.mock('../store', () => ({ getState: jest.fn(), setState: jest.fn(), setUi: jest.fn() }));

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

test('a first launch offline subscribes once sign-in succeeds on a later return to the app', async () => {
  const appListeners: ((state: AppStateStatus) => void)[] = [];
  jest.spyOn(AppState, 'addEventListener').mockImplementation((_type, listener) => {
    appListeners.push(listener);
    return { remove: jest.fn() };
  });
  jest.mocked(signInAnonymously).mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({} as never);

  startApp(() => {});
  await settle();

  expect(signInAnonymously).toHaveBeenCalledTimes(1); // failed: no network
  expect(source.subscribe).not.toHaveBeenCalled(); // nobody signed in, so nothing to read yet

  appListeners.forEach((listener) => listener('active'));
  await settle();
  expect(signInAnonymously).toHaveBeenCalledTimes(2); // tried again

  const onUser = jest.mocked(onAuthStateChanged).mock.calls[0][1] as (user: unknown) => void;
  onUser({ uid: 'anonymous' });
  onUser({ uid: 'anonymous' }); // a later token refresh
  expect(source.subscribe).toHaveBeenCalledTimes(1);
});
