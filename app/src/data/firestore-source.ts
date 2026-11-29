import { collection, doc, onSnapshot, Timestamp, where, query } from 'firebase/firestore';

import type { BlockageEvent, Connection, CrossingReading, SourceSnapshot, HistoryStats } from '@/domain/types';
import { startOfDay } from '@/domain/time';
import { db } from '@/lib/firebase';

import { toReading } from './firestore-mapping';
import type { CrossingSource } from './source';

/**
 * Live crossing status from Firestore. Not used yet: the server doesn't write crossings/{usdotId}
 * so the app runs on DemoEngine. Document shape: see toReading() in ./firestore-mapping.ts.
 *
 * History (crossings/{usdotId}/events) is read in a later step.
 */
export class FirestoreSource implements CrossingSource {
  readonly kind = 'live' as const;
  private historyCache = new Map<string, HistoryStats>();
  private historyEvents = new Map<string, BlockageEvent[]>();

  constructor(private readonly crossingIds: string[]) {}

  subscribe(listener: (snapshot: SourceSnapshot) => void): () => void {
    const readings: Record<string, CrossingReading> = {};
    let connection: Connection = 'online';
    let lastSyncAt = 0;

    let allEvents: BlockageEvent[] = [];

    const emit = () => listener({ now: Date.now(), connection, lastSyncAt, readings: { ...readings }, events: allEvents });

    const unsubscribes = this.crossingIds.map((id) =>
      onSnapshot(
        doc(db, 'crossings', id),
        { includeMetadataChanges: true },
        (snap) => {
          // Served from cache means no fresh data from the server right now.
          connection = snap.metadata.fromCache ? 'phone' : 'online';
          if (!snap.metadata.fromCache) lastSyncAt = Date.now();
          const data = snap.data();
          if (data) readings[id] = toReading(id, data);
          emit();
        },
        () => {
          connection = 'server';
          emit();
        },
      ),
    );

    const refreshEvents = () => {
      allEvents = [...this.historyEvents.values()].flat();
      emit();
    };

    const historyUnsubscribes: (() => void)[] = [];

    for (const crossingId of this.crossingIds) {
      for (const days of [7, 30] as const) {
        const summaryRef = doc(db, 'crossings', crossingId,'summary', `${days}d`);

        historyUnsubscribes.push(
          onSnapshot(summaryRef, (snap) => {
            const data = snap.data();
            if (data) {
              this.historyCache.set(`${crossingId}-${days}`, mapSummary(crossingId, data as SummaryData));
            } else {
              this.historyCache.delete(`${crossingId}-${days}`);
            }
              allEvents = [...allEvents];
              emit();
          },
          () => {
            connection = 'server';
            emit();
          },
          ),
        );
      }
      const firstDay = new Date(startOfDay(Date.now()));
      firstDay.setDate(firstDay.getDate() - 29);
      const eventsQuery = query(
        collection(db, 'crossings', crossingId, 'events'),
        where('start', '>=', Timestamp.fromMillis(firstDay.getTime())),
      );

      historyUnsubscribes.push(
        onSnapshot(eventsQuery, (snap) => {
          const events: BlockageEvent[] = snap.docs.map((eventDoc) => {
            const data = eventDoc.data();
            return {
              id: eventDoc.id,
              crossingId,
              start: data.start.toMillis(),
              durationMin: data.durationMin,
              stopped: data.stopped,
            };
          });

          this.historyEvents.set(crossingId, events);
          refreshEvents();
        },
        () => {
          connection = 'server';
          emit();
        },
       ),
      );
    } 

    // Re-emit every second so freshness keeps aging even when no document changes.
    const ticker = setInterval(emit, 1000);
    return () => {
      unsubscribes.forEach((u) => u());
      historyUnsubscribes.forEach((u) => u());
      clearInterval(ticker);
    };
  }

  getHistory(
    crossingId: string, 
    end: number, 
    range: 7 | 30): HistoryStats {
      const key = `${crossingId}-${range}`;
      const summary = this.historyCache.get(key) ?? emptyHistory(range);

      const today = startOfDay(end);
      const from = new Date(today);
      from.setDate(from.getDate() - (range - 1));

      const events = (this.historyEvents.get(crossingId) ?? [])
        .filter((ev) => ev.start >= from.getTime() && ev.start <= end)
        .sort((a, b) => b.start - a.start);

      return {
        ...summary,
        events,
      };
    }
  }

function emptyHistory(days: 7 | 30): HistoryStats {
  return {
    days,
    count: 0,
    typicalMin: null,
    typicalStoppedMin: null,
    longest: null,
    hours: Array(24).fill(0),
    perDay: Array(days).fill(0),
    events: [],
  };
}

type SummaryData = {
  days: 7 | 30;
  count: number;
  typicalMin: number | null;
  typicalStoppedMin: number | null;
  longest: {
    start: Timestamp;
    durationMin: number;
    stopped: boolean;
  } | null;
  hours: number[];
  perDay: number[];
};

function mapSummary(
  crossingId: string,
  data: SummaryData,
): HistoryStats {
  return {
    days: data.days,
    count: data.count,
    typicalMin: data.typicalMin,
    typicalStoppedMin: data.typicalStoppedMin,

    longest: data.longest
      ? {
          id: 'summary-longest',
          crossingId,
          start: data.longest.start.toMillis(),
          durationMin: data.longest.durationMin,
          stopped: data.longest.stopped,
        }
      : null,
    hours: data.hours,
    perDay: data.perDay,
    events: [],
  };
}
