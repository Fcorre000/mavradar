
import { effectiveState } from '@/domain/freshness';

import { toReading } from '../../data/firestore-mapping';

const NOW = Date.parse('2026-11-28T18:00:00Z');
const CROSSING_ID = '794980D';

// Lightweight Firestore Timestamp substitute.
// Matches the toMillis() method used by firestore-mapping.ts.
const timestamp = (milliseconds: number) => ({
  toMillis: () => milliseconds,
});

function firestoreDocument(
  state: 'clear' | 'blocked' | 'stopped' | 'sensorOffline',
  ageSeconds: number,
) {
  return {
    state,
    since: null,
    stoppedAt: null,
    detectedAt: null,
    clearSince: null,

    lastReadingAt: timestamp(
      NOW - ageSeconds * 1000
    ),

    sensor: {
      name: 'Crossing node',
      batteryOk: true,
    },
  };
}

const context = {
  now: NOW,
  connection: 'online' as const,
  lastSyncAt: NOW,
};

describe('A5 Firestore mapping and freshness', () => {
  it('maps a recent blocked reading to Live', () => {
    const data = firestoreDocument('blocked', 5);

    const reading = toReading(CROSSING_ID, data);
    const result = effectiveState(reading, context);

    expect(reading.sensorName).toBe('Crossing node');
    expect(reading.sensorBatteryOk).toBe(true);
    expect(result.state).toBe('blocked');
    expect(result.freshness).toBe('live');
  });

  it('marks an aging blocked reading as Delayed', () => {
    const reading = toReading(
      CROSSING_ID,
      firestoreDocument('blocked', 45)
    );

    const result = effectiveState(reading, context);

    expect(result.state).toBe('blocked');
    expect(result.freshness).toBe('delayed');
  });

  it('changes an expired blocked reading to Unknown', () => {
    const reading = toReading(
      CROSSING_ID,
      firestoreDocument('blocked', 91)
    );

    const result = effectiveState(reading, context);

    expect(result.state).toBe('unknown');
    expect(result.freshness).toBe('unknown');
    expect(result.cause).toBe('sensor');
  });

  it('reports Unknown when the sensor is offline', () => {
    const reading = toReading(
      CROSSING_ID,
      firestoreDocument('sensorOffline', 5)
    );

    const result = effectiveState(reading, context);

    expect(result.state).toBe('unknown');
    expect(result.cause).toBe('sensor');
  });

  it('maps battery status correctly', () => {
    const data = {
      ...firestoreDocument('clear', 5),
      sensor: {
        name: 'Crossing node',
        batteryOk: false,
      },
    };

    const reading = toReading(CROSSING_ID, data);

    expect(reading.sensorName).toBe('Crossing node');
    expect(reading.sensorBatteryOk).toBe(false);
  });
});
