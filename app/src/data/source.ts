import type { BlockageEvent, HistoryStats, SourceSnapshot } from '@/domain/types';

/**
 * Where crossing status comes from. The demo engine implements it today; FirestoreSource will
 * replace it once the server writes crossings/{usdotId}. Screens never know which one is active.
 */
export interface CrossingSource {
  readonly kind: 'demo' | 'live';
  /** Calls `listener` right away and on every change. Returns an unsubscribe function. */
  subscribe(listener: (snapshot: SourceSnapshot) => void): () => void;
  /**
   * A crossing's blockage numbers for the last 7 or 30 days, today included (OQ11). Live, it's one
   * read of the server's summary document, so it arrives later, as a Promise.
   */
  getHistory(crossingId: string, rangeDays: 7 | 30): Promise<HistoryStats>;
  /**
   * The finished blockages in the same window, newest first. A separate read from the numbers, so a
   * slow or failed one doesn't hold up the other.
   */
  getBlockages(crossingId: string, rangeDays: 7 | 30): Promise<BlockageEvent[]>;
  /** The crossing's most recent finished blockage, however long ago. Null if it has none. */
  getLastBlockage(crossingId: string): Promise<BlockageEvent | null>;
}
