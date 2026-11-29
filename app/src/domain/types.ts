import type { CrossingState } from '@/constants/theme';

export type { CrossingState };

/** What a sensor node reports. `sensorOffline` means the node told us it is down or unhealthy. */
export const REPORTED_STATES = ['clear', 'approaching', 'blocked', 'stopped', 'sensorOffline'] as const;
export type ReportedState = (typeof REPORTED_STATES)[number];

/** How this phone is talking to MavRadar. `phone` = no network, `server` = network but no MavRadar. */
export type Connection = 'online' | 'phone' | 'server';

export type UnknownCause = 'sensor' | 'phone' | 'server';

export interface Crossing {
  /** App-wide ID. Equal to the USDOT crossing ID, which keys crossings/{usdotId} in Firestore. */
  id: string;
  name: string;
  city: string;
  /** Public crossing location from the FRA crossing inventory. Never a sensor node's location. */
  latitude: number;
  longitude: number;
}

/**
 * One crossing's latest report. Mirrors the planned crossings/{usdotId} document the server
 * writes (Amendment 003, 4.3). All times are epoch milliseconds.
 */
export interface CrossingReading {
  crossingId: string;
  state: ReportedState;
  /** Start of the current blockage (blocked or stopped). */
  since: number | null;
  stoppedAt: number | null;
  /** When an approaching train was detected. */
  detectedAt: number | null;
  clearSince: number | null;
  /** Last heartbeat from the node. Drives the Live, Delayed and Unknown freshness rule. */
  lastReadingAt: number;
  sensorName: string;
  sensorBatteryOk: boolean;
}

/** A finished blockage (crossings/{usdotId}/events/{eventId}). */
export interface BlockageEvent {
  id: string;
  crossingId: string;
  start: number;
  durationMin: number;
  stopped: boolean;
}

export interface SourceSnapshot {
  now: number;
  connection: Connection;
  /** Last successful sync with MavRadar. Shown when the phone or server is offline. */
  lastSyncAt: number;
  readings: Record<string, CrossingReading>;
  /**
   * Finished blockages, oldest first. The demo has all of them; the live source only today's, enough
   * for the timeline. The same array until a blockage is added, so screens can re-read on change.
   */
  events: BlockageEvent[];
}

/**
 * History's numbers: the fields of the server's summary document that History shows
 * (contract/schemas/firestore/history-summary.schema.json), so a live source can fill them from it.
 */
export interface HistoryStats {
  count: number;
  /** Median length in whole minutes. Null with too little history. */
  typicalMin: number | null;
  /** Median of stopped-train blockages only. Null with too little history. */
  typicalStoppedMin: number | null;
  longest: { durationMin: number; stopped: boolean } | null;
  /** Average blockages in each hour of the day, midnight first. 24 values. */
  hours: number[];
  /** Blockages per calendar day, oldest first, ending today. One value per day. */
  perDay: number[];
}
