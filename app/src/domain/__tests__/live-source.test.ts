import { onSnapshot } from 'firebase/firestore';

jest.mock('firebase/firestore', () => ({
  doc: jest.fn((_db: unknown, ...segments: string[]) => segments.join('/')),
  collection: jest.fn((_db: unknown, ...segments: string[]) => segments.join('/')),
  query: jest.fn((path: string) => path),
  where: jest.fn(),
  Timestamp: { fromMillis: jest.fn() },
  onSnapshot: jest.fn(() => () => {}),
}));
jest.mock('@/lib/firebase', () => ({ db: {} }));

// Every listener is billed on every phone, and the demo's other crossings have no sensor.
it('the live source listens only to the launch crossing', () => {
  process.env.EXPO_PUBLIC_MAVRADAR_SOURCE = 'live';
  const { source } = jest.requireActual<typeof import('@/data')>('@/data');

  source.subscribe(() => {})(); // and unsubscribe, or its ticker keeps Jest open

  expect(source.kind).toBe('live');
  expect(jest.mocked(onSnapshot).mock.calls.map(([path]) => path)).toEqual(['crossings/794980D', 'crossings/794980D/events']);
});
