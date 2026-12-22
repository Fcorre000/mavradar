
import { muteToday, setPrefs, setTheme, startApp, toggleFollow } from '../actions';
import { source } from '@/data';
import { stepAlerts, shouldDeliver } from '@/domain/alerts';
import { deliverAlert } from '@/lib/alert-delivery';
import { getState, setState, setUi } from '../store';
import { registerDevice } from '@/lib/push';
import { savePrefs } from '../prefs';
import type { SourceSnapshot } from '@/domain/types';
import type { AppState } from '../store';
import { FOLLOW_LIMIT_MESSAGE } from '@/domain/follow-limit';
import { LAUNCH_CROSSING } from '@/domain/crossings';


// Mock the data source and capture its subscriber.

jest.mock('firebase/auth', () => ({
  onAuthStateChanged: jest.fn(),
  signInAnonymously: jest.fn(),
}));

jest.mock('@/lib/firebase', () => ({
  auth: {
    currentUser: null,
    authStateReady: jest.fn().mockResolvedValue(undefined),
  },
}));

jest.mock('@/data', () => ({
  source: {
    kind: 'demo',
    subscribe: jest.fn(),
  },
  demoEngine: {
    controls: jest.fn(() => ({})),
  },
}));

jest.mock('@/domain/alerts', () => ({
  initialAlertMemory: {},
  stepAlerts: jest.fn(),
  shouldDeliver: jest.fn(),
}));

jest.mock('@/domain/crossings', () => {
  const actual = jest.requireActual('@/domain/crossings');

  return {
    ...actual,
    crossingById: jest.fn((id: string) => ({
      id,
      name: 'Test Crossing',
    })),
  };
});

jest.mock('@/domain/freshness', () => ({
  effectiveState: jest.fn(() => ({
    state: 'blocked',
  })),
}));

jest.mock('@/lib/alert-delivery', () => ({
  deliverAlert: jest.fn(() => Promise.resolve()),
  onAlertTapped: jest.fn(),
  registerAlertActions: jest.fn(() => Promise.resolve()),
}));

jest.mock('@/lib/push', () => ({
  getAlertPermission: jest.fn(() => new Promise(() => {})),
  registerDevice: jest.fn().mockResolvedValue(undefined),
  requestAlertPermission: jest.fn(),
}));

jest.mock('@/lib/style-fonts', () => ({
  loadStyleFonts: jest.fn(),
}));

jest.mock('@/lib/theme-transition', () => ({
  withThemeTransition: jest.fn(),
}));

jest.mock('../prefs', () => ({
  loadPrefs: jest.fn(() => new Promise(() => {})),
  savePrefs: jest.fn(),
  localDay: jest.fn(() => '2026-10-31'),
}));

jest.mock('../store', () => ({
  getState: jest.fn(),
  setState: jest.fn(),
  setUi: jest.fn(),
}));

describe('onSnapshot local notification rules', () => {
  let onSnapshot: (snapshot: SourceSnapshot) => void;

  const snapshot = {
    now: Date.now(),
    readings: {
      'crossing-1': {},
    },
  } as unknown as SourceSnapshot;

  beforeAll(() => {
    // startApp registers onSnapshot using source.subscribe.
    startApp(jest.fn());

    onSnapshot = jest.mocked(source.subscribe)
      .mock.calls[0][0];
  });

  beforeEach(() => {
    jest.clearAllMocks();

    jest.mocked(getState).mockReturnValue({
      prefs: {
        following: ['crossing-1'],
        mutedDay: null,
        minBlockMin: 1,
        alertTypes: { blocked: true },
      },
      permission: 'granted',
      alertMemory: {},
      controls: {},
    } as unknown as AppState);

    // Ensure an eligible alert exists for each test.
    jest.mocked(stepAlerts).mockReturnValue({
      memory: {},
      alerts: ['blocked'],
      clearedAfterMin: undefined,
    } as ReturnType<typeof stepAlerts>);

    jest.mocked(shouldDeliver).mockReturnValue(true);
  });

  test('does not deliver local alerts in live mode', () => {
    Object.defineProperty(source, 'kind', {
      value: 'live',
      configurable: true,
    });

    onSnapshot(snapshot);

    expect(stepAlerts).toHaveBeenCalled();
    expect(deliverAlert).not.toHaveBeenCalled();
  });

  test('delivers local alerts in demo mode', () => {
    Object.defineProperty(source, 'kind', {
      value: 'demo',
      configurable: true,
    });

    onSnapshot(snapshot);

    expect(stepAlerts).toHaveBeenCalled();
    expect(deliverAlert).toHaveBeenCalledTimes(1);
  });

  
  it('rejects a 21st crossing and shows a clear snackbar', () => {
    const following20 = Array.from(
      { length: 20 },
      (_, index) => `test-crossing-${index}`,
    );

    const state = {
      ...getState(),
      prefs: {
        ...getState().prefs,
        following: following20,
      },
      permission: 'granted',
      ui: {
        ...getState().ui,
        snack: null,
      },
    } as AppState;

    jest.mocked(getState).mockReturnValue(state);

    expect(getState().prefs.following).toHaveLength(20);
    expect(following20).not.toContain(LAUNCH_CROSSING.id);

    toggleFollow(LAUNCH_CROSSING.id);

    // The 21st crossing must not be added.
    expect(getState().prefs.following).toEqual(following20);

    // No follow-related state update should occur.
    expect(jest.mocked(setState)).not.toHaveBeenCalled();

    // The user should see the limit message.
    expect(jest.mocked(setUi)).toHaveBeenCalledWith(
      expect.objectContaining({
        snack: expect.objectContaining({
          text: FOLLOW_LIMIT_MESSAGE,
        }),
      }),
    );
  });

});


describe('setTheme', () => {
  const prefsWith = (themes: AppState['prefs']['themes']) =>
    ({ prefs: { style: 'clarity', themes }, permission: 'denied' }) as unknown as AppState;

  beforeEach(() => jest.clearAllMocks());

  test('remembers the pick for the current style only', () => {
    jest.mocked(getState).mockReturnValue(prefsWith({ signal: 'cobalt' }));

    setTheme('graphite');

    expect(jest.mocked(savePrefs).mock.calls[0][0].themes).toEqual({ signal: 'cobalt', clarity: 'graphite' });
  });

  test("undefined goes back to the style's own colors", () => {
    jest.mocked(getState).mockReturnValue(prefsWith({ signal: 'cobalt', clarity: 'graphite' }));

    setTheme(undefined);

    expect(jest.mocked(savePrefs).mock.calls[0][0].themes).toEqual({ signal: 'cobalt' });
  });
});


describe('muteToday', () => {
  beforeEach(() => jest.clearAllMocks());

  test('mutes train alerts for the local day and offers an undo', () => {
    jest.mocked(getState).mockReturnValue({ prefs: { mutedDay: null }, permission: 'denied' } as unknown as AppState);

    muteToday();

    expect(jest.mocked(savePrefs).mock.calls[0][0].mutedDay).toBe('2026-10-31'); // localDay is mocked
    expect(jest.mocked(setUi)).toHaveBeenCalledWith(expect.objectContaining({ snack: expect.objectContaining({ text: 'Train alerts muted until tomorrow.', undo: expect.any(Function) }) }));
  });

  // Live alerts come from the server, so it has to know (OQ22).
  test('tells the server to hold train alerts until the end of the local day', () => {
    jest.mocked(getState).mockReturnValue({ prefs: { following: ['794980D'], mutedDay: '2026-10-31' }, permission: 'granted' } as unknown as AppState);

    muteToday();

    const midnight = new Date();
    midnight.setHours(24, 0, 0, 0);
    expect(jest.mocked(registerDevice)).toHaveBeenCalledWith(['794980D'], expect.objectContaining({ mutedUntil: midnight }));
  });

  test('turning it off, or a mute from an earlier day, clears it on the server', () => {
    jest.mocked(getState).mockReturnValue({ prefs: { following: [], mutedDay: '2026-10-30' }, permission: 'granted' } as unknown as AppState);

    setPrefs({ mutedDay: null });

    expect(jest.mocked(registerDevice)).toHaveBeenCalledWith([], expect.objectContaining({ mutedUntil: null }));
  });
});
