/// <reference types="jest" />
/// <reference types="node" />
import fs from 'fs';
import path from 'path';

import Ajv2020, { type ValidateFunction } from 'ajv/dist/2020';
import addFormats from 'ajv-formats';

import { Freshness } from '@/constants/theme';
import { toReading } from '@/data/firestore-mapping';
import { devicePayload, type DevicePreferences, } from '@/lib/device-doc';

import { TYPICAL_MIN_SAMPLES } from '../stats';
import { REPORTED_STATES } from '../types';

// The shared contract at the repo root. Read with fs, not require, so Jest and Metro config
// don't matter, and listed from disk so a new example file is picked up without editing this test.
const CONTRACT = path.resolve(__dirname, '../../../../contract');
const readJson = (file: string) => JSON.parse(fs.readFileSync(file, 'utf8'));

const ajv = new Ajv2020({ allErrors: true, allowUnionTypes: true });
addFormats(ajv);
ajv.addKeyword('x-firestore');
ajv.addKeyword('x-typicalMinSamples');

const schemas: Record<string, any> = {};
const schema = (name: string) =>
  (schemas[name] ??= readJson(path.join(CONTRACT, 'schemas', 'firestore', `${name}.schema.json`)));

// Compiled once per schema: ajv throws if the same $id is added twice.
const validators: Record<string, ValidateFunction> = {};
const validate = (name: string) => (validators[name] ??= ajv.compile(schema(name)));

/** [file relative to the examples folder, parsed example, expected verdict] for each example. */
function examples(name: string, only?: 'valid' | 'invalid'): [string, any, boolean][] {
  const folders = only ? [only] : (['valid', 'invalid'] as const);
  return folders.flatMap((folder) => {
    const dir = path.join(CONTRACT, 'examples', name, folder);
    return fs
      .readdirSync(dir)
      .filter((f) => f.endsWith('.json'))
      .sort()
      .map((f): [string, any, boolean] => [`${folder}/${f}`, readJson(path.join(dir, f)), folder === 'valid']);
  });
}

const timing: { appDelayedSec: number; appUnknownSec: number } = readJson(path.join(CONTRACT, 'timing.json'));

describe.each(['crossing', 'blockage-event', 'history-summary', 'device'])('%s examples', (name) => {
  it.each(examples(name))('%s matches its folder', (_file, ex, valid) => expect(validate(name)(ex)).toBe(valid));
});

it.each(examples('crossing', 'valid'))('%s maps to a CrossingReading', (_file, ex) => {
  const ts = (iso: string | null) => (iso ? { toMillis: () => Date.parse(iso) } : null);
  expect(
    toReading('794980D', {
      ...ex,
      since: ts(ex.since),
      stoppedAt: ts(ex.stoppedAt),
      detectedAt: ts(ex.detectedAt),
      clearSince: ts(ex.clearSince),
      lastReadingAt: ts(ex.lastReadingAt),
    }),
  ).toEqual({
    crossingId: '794980D',
    state: ex.state,
    since: ex.since && Date.parse(ex.since),
    stoppedAt: ex.stoppedAt && Date.parse(ex.stoppedAt),
    detectedAt: ex.detectedAt && Date.parse(ex.detectedAt),
    clearSince: ex.clearSince && Date.parse(ex.clearSince),
    lastReadingAt: Date.parse(ex.lastReadingAt),
    sensorName: ex.sensor.name,
    sensorBatteryOk: ex.sensor.batteryOk,
  });
});

it('ReportedState matches the contract', () =>
  expect([...REPORTED_STATES]).toEqual(schema('crossing').$defs.reportedState.enum));

const testPreferences: DevicePreferences = {
  alertTypes: {
    approaching: false,
    blocked: true,
    stopped: true,
    cleared: true,
  },
  minBlockMin: 1,
  quietHours: null,
  commuteWindows: null,
  timeZone: 'America/Chicago',
  mutedUntil: null,
};
it('what registerDevice writes is a valid device document', () => {
  const androidPayload = devicePayload(
    'anon-uid',
    'android',
    '2026-10-08T21:14:03.250Z',
    ['794980D'],
    testPreferences
  );

  const iosPayload = devicePayload(
    'anon-uid',
    'ios',
    '2026-10-08T21:14:03.250Z',
    [],
    testPreferences
  );

  expect(validate('device')(androidPayload)).toBe(true);
  expect(validate('device')(iosPayload)).toBe(true);
});

it('a muted phone writes a valid device document', () => {
  const mutedUntil = new Date('2026-10-09T05:00:00Z');
  const payload = devicePayload('anon-uid', 'android', '2026-10-08T21:14:03.250Z', ['794980D'], { ...testPreferences, mutedUntil });

  expect(payload.mutedUntil).toBe(mutedUntil);
  // Firestore stores the Date as a Timestamp; the schema reads both as a date-time string.
  expect(validate('device')(JSON.parse(JSON.stringify(payload)))).toBe(true);
});

it('registerDevice includes subscriptions and limits them to 20', () => {
  const empty = devicePayload(
    'anon-uid',
    'ios',
    '2026-10-08T21:14:03.250Z',
    [],
    testPreferences
  );

  expect(empty.subscriptions).toEqual([]);

  const many = Array.from(
    { length: 25 },
    (_, i) => `${String(i).padStart(6, '0')}A`
  );

  const payload = devicePayload(
    'anon-uid',
    'android',
    '2026-10-08T21:14:03.250Z',
    many,
    testPreferences
  );

  expect(payload.subscriptions).toHaveLength(20);
  expect(payload.subscriptions).toEqual(many.slice(0, 20));
});

it('freshness thresholds match the contract', () => {
  expect(Freshness.liveMaxSeconds).toBe(timing.appDelayedSec);
  expect(Freshness.delayedMaxSeconds).toBe(timing.appUnknownSec);
});

it('typical-time sample floor matches the contract', () =>
  expect(TYPICAL_MIN_SAMPLES).toBe(schema('history-summary')['x-typicalMinSamples']));

it('device payload contains exactly the contract fields', () => {
  const payload = devicePayload(
    'anon-uid',
    'android',
    '2026-10-08T21:14:03.250Z',
    ['794980D'],
    testPreferences
  );

  expect(Object.keys(payload).sort()).toEqual([
    'uid',
    'platform',
    'updatedAt',
    'subscriptions',
    'alertTypes',
    'minBlockMin',
    'quietHours',
    'commuteWindows',
    'timeZone',
    'mutedUntil',
  ].sort());

  expect(payload.alertTypes).toEqual(testPreferences.alertTypes);
  expect(payload.minBlockMin).toBe(1);
  expect(payload.quietHours).toBeNull();
  expect(payload.commuteWindows).toBeNull();
  expect(payload.timeZone).toBe('America/Chicago');
});