import type { DocumentData } from 'firebase/firestore';

import type { BlockageEvent, CrossingReading, HistoryStats, ReportedState } from '@/domain/types';

// Kept apart from firestore-source.ts so Jest can load it without initializing Firebase.

/** A Firestore Timestamp, or anything else that reads as epoch milliseconds. */
interface TimestampLike {
  toMillis(): number;
}

const ms = (t: TimestampLike | null | undefined) => (t ? t.toMillis() : null);

/** The server saves a blockage's exact length; the app shows whole minutes, and never "0 min". */
const wholeMinutes = (min: number) => Math.max(1, Math.round(min));

/**
 * Maps a crossings/{usdotId} document to a CrossingReading. The full shape lives in
 * contract/schemas/firestore/crossing.schema.json; the fields read here:
 *
 *   state: 'clear' | 'approaching' | 'blocked' | 'stopped' | 'sensorOffline'
 *   since, stoppedAt, detectedAt, clearSince: Timestamp | null
 *   lastReadingAt: Timestamp            last heartbeat from the node
 *   sensor: { name: string, batteryOk: boolean }
 */
export function toReading(crossingId: string, d: DocumentData): CrossingReading {
  return {
    crossingId,
    state: (d.state as ReportedState) ?? 'sensorOffline',
    since: ms(d.since),
    stoppedAt: ms(d.stoppedAt),
    detectedAt: ms(d.detectedAt),
    clearSince: ms(d.clearSince),
    lastReadingAt: ms(d.lastReadingAt) ?? 0,
    sensorName: d.sensor?.name ?? 'Sensor',
    sensorBatteryOk: d.sensor?.batteryOk ?? true,
  };
}

/**
 * Maps a crossings/{usdotId}/events/{id} document (contract/schemas/firestore/blockage-event.schema.json)
 * to a BlockageEvent.
 */
export function toBlockage(crossingId: string, id: string, d: DocumentData): BlockageEvent {
  return { id, crossingId, start: ms(d.start) ?? 0, durationMin: wholeMinutes(d.durationMin), stopped: d.stopped };
}

/**
 * Maps a crossings/{usdotId}/summary/{7d or 30d} document (contract/schemas/firestore/history-summary.schema.json)
 * to HistoryStats. No document yet (a crossing with no history) reads as no blockages.
 */
export function toHistoryStats(d: DocumentData | undefined, days: 7 | 30): HistoryStats {
  if (!d) return { count: 0, typicalMin: null, typicalStoppedMin: null, longest: null, hours: Array(24).fill(0), perDay: Array(days).fill(0) };
  const longest = d.longest ? { durationMin: wholeMinutes(d.longest.durationMin), stopped: d.longest.stopped } : null;
  return { count: d.count, typicalMin: d.typicalMin, typicalStoppedMin: d.typicalStoppedMin, longest, hours: d.hours, perDay: d.perDay };
}
