import type { AlertAction, AlertKind } from '@/domain/alerts';
import type { Effective } from '@/domain/freshness';
import type { Crossing } from '@/domain/types';

// The web preview has no notifications.
export async function deliverAlert(
  _kind: AlertKind,
  _crossing: Crossing,
  _e: Effective,
  _now: number,
  _mode: 'demo' | 'live',
  _clearedAfterMin?: number,
) {}

export async function registerAlertActions() {}

export function onAlertTapped(_handler: (crossingId: string, action: AlertAction) => void): () => void {
  return () => {};
}

export async function openLastTapped(
  _handler: (crossingId: string, action: AlertAction) => void,
): Promise<void> {
  // No-op on web.
}
