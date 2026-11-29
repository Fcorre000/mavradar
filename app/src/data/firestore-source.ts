import { collection, doc, getDoc, getDocs, limit, onSnapshot, orderBy, query, Timestamp, where } from 'firebase/firestore';

import { windowStart } from '@/domain/stats';
import { startOfDay } from '@/domain/time';
import type { BlockageEvent, Connection, CrossingReading, HistoryStats, SourceSnapshot } from '@/domain/types';
import { db } from '@/lib/firebase';

import { toBlockage, toHistoryStats, toReading } from './firestore-mapping';
import type { CrossingSource } from './source';

/**
 * Live crossing status from Firestore, written by the server. Document shapes: contract/schemas/firestore.
 *
 * What it costs stays small however long a crossing's history gets: one listener on each crossing
 * and one on its blockages today, plus one-off reads of a summary document or a blockage list only
 * when a screen asks for them.
 */
export class FirestoreSource implements CrossingSource {
  readonly kind = 'live' as const;

  constructor(private readonly crossingIds: string[]) {}

  subscribe(listener: (snapshot: SourceSnapshot) => void): () => void {
    const readings: Record<string, CrossingReading> = {};
    const today: Record<string, BlockageEvent[]> = {};
    let events: BlockageEvent[] = []; // a new array only when a blockage changes, never on the tick
    let connection: Connection = 'online';
    let lastSyncAt = 0;
    const emit = () => listener({ now: Date.now(), connection, lastSyncAt, readings: { ...readings }, events });
    const offline = () => {
      connection = 'server';
      emit();
    };

    const unsubscribes = this.crossingIds.flatMap((id) => [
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
        offline,
      ),
      // shortcut: "today" is fixed when the app subscribes, so after midnight yesterday's blockages
      // stay in the list (the timeline filters them out) until the app restarts. Fine for a phone app.
      onSnapshot(
        query(collection(db, 'crossings', id, 'events'), where('start', '>=', Timestamp.fromMillis(startOfDay(Date.now())))),
        (snap) => {
          today[id] = snap.docs.map((d) => toBlockage(id, d.id, d.data()));
          events = Object.values(today).flat().sort((a, b) => a.start - b.start);
          emit();
        },
        offline,
      ),
    ]);
    // Re-emit every second so freshness keeps aging even when no document changes.
    const ticker = setInterval(emit, 1000);
    return () => {
      unsubscribes.forEach((u) => u());
      clearInterval(ticker);
    };
  }

  async getHistory(crossingId: string, rangeDays: 7 | 30): Promise<HistoryStats> {
    const snap = await getDoc(doc(db, 'crossings', crossingId, 'summary', `${rangeDays}d`));
    return toHistoryStats(snap.data(), rangeDays);
  }

  async getBlockages(crossingId: string, rangeDays: 7 | 30): Promise<BlockageEvent[]> {
    const from = Timestamp.fromMillis(windowStart(Date.now(), rangeDays));
    const snap = await getDocs(query(collection(db, 'crossings', crossingId, 'events'), where('start', '>=', from), orderBy('start', 'desc')));
    return snap.docs.map((d) => toBlockage(crossingId, d.id, d.data()));
  }

  async getLastBlockage(crossingId: string): Promise<BlockageEvent | null> {
    const snap = await getDocs(query(collection(db, 'crossings', crossingId, 'events'), orderBy('start', 'desc'), limit(1)));
    const last = snap.docs[0];
    return last ? toBlockage(crossingId, last.id, last.data()) : null;
  }
}
