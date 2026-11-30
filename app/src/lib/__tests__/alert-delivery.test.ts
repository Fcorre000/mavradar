
import * as Notifications from 'expo-notifications';

import {
  onAlertTapped,
  openLastTapped,
} from '../alert-delivery';

// Mock Expo Notifications so no actual notification is sent.
jest.mock('expo-notifications', () => ({
  addNotificationResponseReceivedListener: jest.fn(),
  getLastNotificationResponseAsync: jest.fn(),
  clearLastNotificationResponseAsync: jest.fn(),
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
    expect(navigate).toHaveBeenCalledWith('794980D');

    // Verify the consumed startup response is cleared.
    expect(
      Notifications.clearLastNotificationResponseAsync,
    ).toHaveBeenCalledTimes(1);

    unsubscribe();

    expect(removeListener).toHaveBeenCalledTimes(1);
  });
});
