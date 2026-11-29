import * as Notifications from 'expo-notifications';
import { Platform } from 'react-native';

import { alertContent, channelFor, type AlertKind } from '@/domain/alerts';
import type { Effective } from '@/domain/freshness';
import type { Crossing } from '@/domain/types';

import '@/lib/push'; // registers the foreground notification handler

/**
 * Shows an alert as a local notification. Demo alerts always use the service-status channel and
 * are never Time Sensitive on iOS: both one-shot channels are reserved for real train events.
 */
export async function deliverAlert(
  kind: AlertKind,
  crossing: Crossing,
  e: Effective,
  now: number,
  mode: 'demo' | 'live',
  clearedAfterMin?: number,
) {
  const { title, body } = alertContent(kind, crossing, e, now, clearedAfterMin);
  const timeSensitive = mode === 'live' && kind !== 'sensorOffline';
  await Notifications.scheduleNotificationAsync({
    content: {
      title,
      body,
      data: { crossingId: crossing.id, kind },
      ...(timeSensitive ? { interruptionLevel: 'timeSensitive' as const } : {}),
    },
    trigger:
      Platform.OS === 'android'
        ? { type: Notifications.SchedulableTriggerInputTypes.TIME_INTERVAL, seconds: 1, channelId: channelFor(kind, mode) }
        : null,
  });
}

const processedResponses = new Set<string>();

function handleNotificationResponse(
  response: Notifications.NotificationResponse,
  handler: (crossingId: string) => void,
): boolean {
  const id = response.notification.request.content.data?.crossingId;

  if (typeof id !== 'string' || !id) return false;

  const responseKey =
    `${response.notification.request.identifier}:${response.actionIdentifier}`;

  if (processedResponses.has(responseKey)) return false;

  processedResponses.add(responseKey);
  handler(id);

  return true;
}

/** Handles notification taps while the app is running or in the background. */
export function onAlertTapped(
  handler: (crossingId: string) => void,
): () => void {
  const sub = Notifications.addNotificationResponseReceivedListener(
    (response) => {
      handleNotificationResponse(response, handler);
    },
  );

  return () => sub.remove();
}

/** Handles a notification that launched the app from a fully closed state. */
export async function openLastTapped(
  handler: (crossingId: string) => void,
): Promise<void> {
  const response =
    await Notifications.getLastNotificationResponseAsync();

  if (!response) return;

  handleNotificationResponse(response, handler);
  await Notifications.clearLastNotificationResponseAsync();
}
