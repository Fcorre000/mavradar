
import * as Notifications from 'expo-notifications';

import {
  onAlertTapped,
  openLastTapped,
  registerAlertActions,
} from '../alert-delivery';

// Mock Expo Notifications so no actual notification is sent.
jest.mock('expo-notifications', () => ({
  addNotificationResponseReceivedListener: jest.fn(),
  getLastNotificationResponseAsync: jest.fn(),
  clearLastNotificationResponseAsync: jest.fn(),
  setNotificationCategoryAsync: jest.fn(),
}));

// Avoid running the real push initialization.
jest.mock('@/lib/push', () => ({}));

describe('A6 notification response handling', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('opens the crossing only once for the same notification response', async () => {
    const navigate = jest.fn();
    const removeListener = jest.fn();

    const response = {
      actionIdentifier: 'default',
      notification: {
        request: {
          identifier: 'a6-duplicate-test',
          content: {
            data: {
              crossingId: '794980D',
              kind: 'blocked',
            },
          },
        },
      },
    } as unknown as Notifications.NotificationResponse;

    let listener:
      | ((response: Notifications.NotificationResponse) => void)
      | undefined;

    // Capture the callback registered by onAlertTapped().
    jest.mocked(
      Notifications.addNotificationResponseReceivedListener,
    ).mockImplementation((callback) => {
      listener = callback;

      return {
        remove: removeListener,
      } as Notifications.EventSubscription;
    });

    jest.mocked(
      Notifications.getLastNotificationResponseAsync,
    ).mockResolvedValue(response);

    jest.mocked(
      Notifications.clearLastNotificationResponseAsync,
    ).mockResolvedValue(undefined);

    // Register the normal notification tap listener.
    const unsubscribe = onAlertTapped(navigate);

    // Simulate the notification tap arriving normally.
    expect(listener).toBeDefined();
    listener!(response);

    // Simulate startup retrieving that same response.
    await openLastTapped(navigate);

    // Both paths received the notification,
    // but navigation should happen only once.
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledWith('794980D', 'open');

    // Verify the consumed startup response is cleared.
    expect(
      Notifications.clearLastNotificationResponseAsync,
    ).toHaveBeenCalledTimes(1);

    unsubscribe();

    expect(removeListener).toHaveBeenCalledTimes(1);
  });
});


describe('alert buttons', () => {
  beforeEach(() => jest.clearAllMocks());

  it('registers Directions and Mute today for Blocked, Directions for Stopped, both opening the app', async () => {
    await registerAlertActions();

    const calls = jest.mocked(Notifications.setNotificationCategoryAsync).mock.calls;
    expect(calls.map(([kind, actions]) => [kind, actions.map((a) => a.identifier)])).toEqual([
      ['blocked', ['directions', 'mute']],
      ['stopped', ['directions']],
    ]);
    expect(calls.flatMap(([, actions]) => actions).every((a) => a.options?.opensAppToForeground)).toBe(true);
  });

  it("passes a button's action to the handler", () => {
    let listener: ((r: Notifications.NotificationResponse) => void) | undefined;
    jest.mocked(Notifications.addNotificationResponseReceivedListener).mockImplementation((cb) => {
      listener = cb;
      return { remove: jest.fn() } as Notifications.EventSubscription;
    });
    const handler = jest.fn();
    onAlertTapped(handler);
    const tap = (identifier: string, actionIdentifier: string) =>
      listener!({ actionIdentifier, notification: { request: { identifier, content: { data: { crossingId: '794980D', kind: 'blocked' } } } } } as unknown as Notifications.NotificationResponse);

    tap('n1', 'directions');
    tap('n2', 'mute');

    expect(handler.mock.calls).toEqual([
      ['794980D', 'directions'],
      ['794980D', 'mute'],
    ]);
  });
});
