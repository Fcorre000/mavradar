import { AppState as RNAppState, type AppStateStatus } from 'react-native';

import { getAlertPermission, registerDevice } from '@/lib/push';

import { startApp } from '../actions';
import { defaultPrefs } from '../prefs';
import { getState } from '../store';

// The real store and actions: only the phone, the network and storage are replaced.
jest.mock('@react-native-async-storage/async-storage', () => ({ getItem: jest.fn(() => Promise.resolve(null)), setItem: jest.fn(() => Promise.resolve()) }));
jest.mock('firebase/auth', () => ({ onAuthStateChanged: jest.fn(), signInAnonymously: jest.fn() }));
jest.mock('@/lib/firebase', () => ({ auth: { currentUser: null }, db: {} }));
jest.mock('@/lib/alert-delivery', () => ({ deliverAlert: jest.fn(() => Promise.resolve()), onAlertTapped: jest.fn(), registerAlertActions: jest.fn(() => Promise.resolve()) }));
jest.mock('@/lib/push', () => ({ getAlertPermission: jest.fn(), registerDevice: jest.fn(() => Promise.resolve(null)), requestAlertPermission: jest.fn() }));
jest.mock('@/lib/style-fonts', () => ({ loadStyleFonts: jest.fn() }));

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

test('turning notifications on in the phone settings registers the phone on the way back', async () => {
  const appListeners: ((state: AppStateStatus) => void)[] = [];
  jest.spyOn(RNAppState, 'addEventListener').mockImplementation((_type, listener) => {
    appListeners.push(listener);
    return { remove: jest.fn() };
  });
  const comeBack = async () => {
    appListeners.forEach((listener) => listener('active'));
    await settle();
  };
  jest.mocked(getAlertPermission).mockResolvedValue('denied');

  startApp(() => {});
  await settle();
  expect(getState().permission).toBe('denied');
  expect(registerDevice).not.toHaveBeenCalled();

  jest.mocked(getAlertPermission).mockResolvedValue('granted');
  await comeBack();
  expect(getState().permission).toBe('granted');
  expect(registerDevice).toHaveBeenCalledTimes(1);
  expect(registerDevice).toHaveBeenCalledWith(defaultPrefs.following, expect.anything());

  await comeBack(); // nothing changed, so nothing to write
  expect(registerDevice).toHaveBeenCalledTimes(1);

  jest.mocked(getAlertPermission).mockResolvedValue('denied');
  await comeBack();
  expect(getState().permission).toBe('denied'); // turned off again: Settings says so
});
