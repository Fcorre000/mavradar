
import type { SourceSnapshot } from '@/domain/types';
import { onSnapshot } from 'firebase/firestore';

import { FirestoreSource } from '@/data/firestore-source';
// Mock Firebase before loading FirestoreSource.
jest.mock('firebase/firestore', () => ({
  doc: jest.fn((...segments: string[]) => segments.join('/')),
  collection: jest.fn((...segments: string[]) => segments.join('/')),
  query: jest.fn((ref: string) => ref),
  where: jest.fn(),
  Timestamp: {
    fromMillis: jest.fn((ms: number) => ({ toMillis: () => ms })),
  },
  onSnapshot: jest.fn(),
}));

jest.mock('@/lib/firebase', () => ({
  db: {},
}));

const mockedOnSnapshot = jest.mocked(onSnapshot);

describe('FirestoreSource live updates', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('subscribes to crossing and history documents', () => {
    mockedOnSnapshot.mockImplementation(
      () => jest.fn()
    );

    const source = new FirestoreSource(['794980D']);

    const unsubscribe = source.subscribe(
      (_snapshot: SourceSnapshot) => {}
    );

    // 1 crossing + 2 summaries + 1 events query
    expect(mockedOnSnapshot).toHaveBeenCalledTimes(4);

    unsubscribe();
  });

  it('returns empty history until a summary is received', () => {
    mockedOnSnapshot.mockImplementation(
      () => jest.fn()
    );

    const source = new FirestoreSource(['794980D']);
    const result = source.getHistory('794980D', Date.now(), 7);

    expect(result.count).toBe(0);
    expect(result.days).toBe(7);
    expect(result.events).toEqual([]);
  });

  it('updates crossing state when Firestore sends a snapshot', () => {
  const callbacks: ((snapshot: any) => void)[] = [];

  mockedOnSnapshot.mockImplementation((...args: any[]) => {
    const callback = args.find((arg) => typeof arg === 'function');
    callbacks.push(callback);
    return jest.fn();
  });

  const source = new FirestoreSource(['794980D']);
  const received: SourceSnapshot[] = [];

  const unsubscribe = source.subscribe((snapshot) => {
    received.push(snapshot);
  });

  // The first listener is the crossing-status listener.
  callbacks[0]({
    metadata: { fromCache: false },
    data: () => ({
      state: 'blocked',
      lastReadingAt: { toMillis: () => Date.now() },
      sensor: {
        name: 'Crossing node',
        batteryOk: true,
      },
    }),
  });

  expect(received.at(-1)?.readings['794980D'].state).toBe('blocked');
  expect(received.at(-1)?.readings['794980D'].sensorName).toBe('Crossing node');

  unsubscribe();
});

it('loads the 7-day summary into getHistory()', () => {
  const callbacks: ((snapshot: any) => void)[] = [];

  mockedOnSnapshot.mockImplementation((...args: any[]) => {
    const callback = args.find((arg) => typeof arg === 'function');
    callbacks.push(callback);
    return jest.fn();
  });

  const source = new FirestoreSource(['794980D']);
  const unsubscribe = source.subscribe(() => {});

  // Listener 0 = crossing status
  // Listener 1 = summary/7d
  callbacks[1]({
    data: () => ({
      days: 7,
      count: 9,
      typicalMin: 6,
      typicalStoppedMin: 14,
      longest: null,
      hours: Array(24).fill(0),
      perDay: [1, 2, 1, 0, 2, 1, 2],
    }),
  });

  const stats = source.getHistory('794980D', Date.now(), 7);

  expect(stats.count).toBe(9);
  expect(stats.typicalMin).toBe(6);
  expect(stats.typicalStoppedMin).toBe(14);
  expect(stats.perDay).toEqual([1, 2, 1, 0, 2, 1, 2]);

  unsubscribe();
});

it('loads completed blockage events from Firestore', () => {
  const callbacks: ((snapshot: any) => void)[] = [];

  mockedOnSnapshot.mockImplementation((...args: any[]) => {
    const callback = args.find((arg) => typeof arg === 'function');
    callbacks.push(callback);
    return jest.fn();
  });

  const source = new FirestoreSource(['794980D']);
  const received: SourceSnapshot[] = [];

  const unsubscribe = source.subscribe((snapshot) => {
    received.push(snapshot);
  });

  const eventStart = Date.now() - 60_000;

  // Listener 3 = completed blockage events
  callbacks[3]({
    docs: [
      {
        id: 'example-stopped',
        data: () => ({
          start: { toMillis: () => eventStart },
          durationMin: 12.5,
          stopped: true,
        }),
      },
    ],
  });

  const stats = source.getHistory('794980D', Date.now(), 7);

  expect(stats.events).toHaveLength(1);
  expect(stats.events[0]).toEqual({
    id: 'example-stopped',
    crossingId: '794980D',
    start: eventStart,
    durationMin: 12.5,
    stopped: true,
  });

  expect(received.at(-1)?.events).toHaveLength(1);

  unsubscribe();
});

it('unsubscribes from all Firestore listeners', () => {
  const unsubscribeMocks: jest.Mock[] = [];

  mockedOnSnapshot.mockImplementation(() => {
    const stopListening = jest.fn();
    unsubscribeMocks.push(stopListening);
    return stopListening;
  });

  const source = new FirestoreSource(['794980D']);

  const unsubscribe = source.subscribe(() => {});

  expect(unsubscribeMocks).toHaveLength(4);

  unsubscribe();

  for (const stopListening of unsubscribeMocks) {
    expect(stopListening).toHaveBeenCalledTimes(1);
  }
});
});
