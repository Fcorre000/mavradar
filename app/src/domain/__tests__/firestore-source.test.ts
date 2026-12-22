import { doc, getDoc, getDocs, onSnapshot, query } from 'firebase/firestore';

import { FirestoreSource } from '@/data/firestore-source';
import type { SourceSnapshot } from '@/domain/types';

// Firebase is mocked: paths are joined into strings, queries are the list of their parts.
jest.mock('firebase/firestore', () => ({
  doc: jest.fn((_db: unknown, ...segments: string[]) => segments.join('/')),
  collection: jest.fn((_db: unknown, ...segments: string[]) => segments.join('/')),
  query: jest.fn((...parts: unknown[]) => parts),
  where: jest.fn((...args: unknown[]) => ['where', ...args]),
  orderBy: jest.fn((...args: unknown[]) => ['orderBy', ...args]),
  limit: jest.fn((n: number) => ['limit', n]),
  Timestamp: { fromMillis: jest.fn((ms: number) => ({ toMillis: () => ms })) },
  onSnapshot: jest.fn(),
  getDoc: jest.fn(),
  getDocs: jest.fn(),
}));
jest.mock('@/lib/firebase', () => ({ db: {} }));

const mockedOnSnapshot = jest.mocked(onSnapshot);
const mockedGetDoc = jest.mocked(getDoc);
const mockedGetDocs = jest.mocked(getDocs);
const at = (ms: number) => ({ toMillis: () => ms });
const eventDoc = (id: string, start: number, durationMin = 5, stopped = false) => ({
  id,
  data: () => ({ start: at(start), end: at(start + durationMin * 60_000), durationMin, stopped }),
});

/** Subscribes and returns what was emitted plus the listener callbacks, in the order they were opened. */
function subscribed(ids = ['794980D']) {
  const callbacks: ((snap: any) => void)[] = [];
  const unsubscribers: jest.Mock[] = [];
  mockedOnSnapshot.mockImplementation((...args: any[]) => {
    callbacks.push(args.find((a) => typeof a === 'function'));
    const u = jest.fn();
    unsubscribers.push(u);
    return u;
  });
  const received: SourceSnapshot[] = [];
  const unsubscribe = new FirestoreSource(ids).subscribe((s) => received.push(s));
  return { callbacks, unsubscribers, received, unsubscribe };
}

beforeEach(() => jest.clearAllMocks());

describe('FirestoreSource.subscribe', () => {
  it('listens to each crossing and its blockages today, nothing more', () => {
    const { callbacks, unsubscribers, unsubscribe } = subscribed(['794980D', '794984F']);

    expect(callbacks).toHaveLength(4); // 2 crossings x (status + today's blockages): no summaries, no 30-day lists

    unsubscribe();
    expect(unsubscribers.every((u) => u.mock.calls.length === 1)).toBe(true);
  });

  it('maps a crossing document onto its reading', () => {
    const { callbacks, received, unsubscribe } = subscribed();

    callbacks[0]({
      metadata: { fromCache: false },
      data: () => ({ state: 'blocked', lastReadingAt: at(Date.now()), sensor: { name: 'Crossing node', batteryOk: false } }),
    });

    expect(received.at(-1)?.readings['794980D']).toMatchObject({ state: 'blocked', sensorName: 'Crossing node', sensorBatteryOk: false });
    unsubscribe();
  });

  it("puts today's blockages in the snapshot, oldest first, and keeps the same list between ticks", () => {
    jest.useFakeTimers();
    const { callbacks, received, unsubscribe } = subscribed();
    const now = Date.now();

    callbacks[1]({ docs: [eventDoc('b', now - 60_000), eventDoc('a', now - 120_000)] });
    const events = received.at(-1)?.events;
    jest.advanceTimersByTime(3000);

    expect(events?.map((e) => e.id)).toEqual(['a', 'b']);
    // A new array would make every screen keyed on it read Firestore again, every second.
    expect(received.at(-1)?.events).toBe(events);
    unsubscribe();
    jest.useRealTimers();
  });
});

describe('FirestoreSource reads', () => {
  it('reads the summary document for the range', async () => {
    mockedGetDoc.mockResolvedValue({
      data: () => ({ days: 7, count: 9, typicalMin: 6, typicalStoppedMin: 14, longest: { start: at(0), durationMin: 23.5, stopped: true }, hours: Array(24).fill(1), perDay: [1, 2, 1, 0, 2, 1, 2] }),
    } as any);

    const stats = await new FirestoreSource([]).getHistory('794980D', 7);

    expect(jest.mocked(doc).mock.calls.at(-1)?.slice(1)).toEqual(['crossings', '794980D', 'summary', '7d']);
    expect(stats).toEqual({ count: 9, typicalMin: 6, typicalStoppedMin: 14, longest: { durationMin: 24, stopped: true }, hours: Array(24).fill(1), perDay: [1, 2, 1, 0, 2, 1, 2] });
  });

  it('reads a crossing with no summary yet as no blockages', async () => {
    mockedGetDoc.mockResolvedValue({ data: () => undefined } as any);

    const stats = await new FirestoreSource([]).getHistory('794980D', 30);

    expect(stats).toEqual({ count: 0, typicalMin: null, typicalStoppedMin: null, longest: null, hours: Array(24).fill(0), perDay: Array(30).fill(0) });
  });

  it('reads the blockages in the window, newest first', async () => {
    const now = Date.now();
    mockedGetDocs.mockResolvedValue({ docs: [eventDoc('new', now - 60_000, 11, true), eventDoc('old', now - 3_600_000)] } as any);

    const list = await new FirestoreSource([]).getBlockages('794980D', 7);

    const q = jest.mocked(query).mock.calls.at(-1);
    expect(q).toContainEqual(['orderBy', 'start', 'desc']);
    expect(list.map((e) => [e.id, e.crossingId, e.durationMin, e.stopped])).toEqual([
      ['new', '794980D', 11, true],
      ['old', '794980D', 5, false],
    ]);
  });

  it('shows whole minutes: the server saves the exact length', async () => {
    mockedGetDocs.mockResolvedValue({ docs: [eventDoc('a', 2000, 5.7333375166666665), eventDoc('b', 1000, 0.2)] } as any);

    const list = await new FirestoreSource([]).getBlockages('794980D', 7);

    expect(list.map((e) => e.durationMin)).toEqual([6, 1]); // never "0 min"
  });

  it('reads only the newest blockage for "last blockage", or null with none', async () => {
    mockedGetDocs.mockResolvedValueOnce({ docs: [eventDoc('last', 1000)] } as any).mockResolvedValueOnce({ docs: [] } as any);
    const source = new FirestoreSource([]);

    expect((await source.getLastBlockage('794980D'))?.id).toBe('last');
    expect(jest.mocked(query).mock.calls.at(-1)).toContainEqual(['limit', 1]);
    expect(await source.getLastBlockage('794980D')).toBeNull();
  });
});
