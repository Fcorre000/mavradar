
const fs = require('node:fs');
const path = require('node:path');

const { initializeApp } = require('firebase-admin/app');
const { getFirestore, Timestamp } = require('firebase-admin/firestore');

if (!process.env.FIRESTORE_EMULATOR_HOST) {
  throw new Error('FIRESTORE_EMULATOR_HOST is required');
}

initializeApp({
  projectId: 'mavradar-4a74a',
});
const db = getFirestore();

const PROJECT_ID = 'mavradar-4a74a';
const EMULATOR = 'http://127.0.0.1:8080';
const ROOT = path.resolve(__dirname, '..');

// Supply the crossing ID from your app.
const crossingId = process.argv[2];

if (!crossingId) {
  console.error('Usage: node scripts/seed-a5-emulator.cjs CROSSING_ID');
  process.exit(1);
}

const readExample = (name) =>
  JSON.parse(
    fs.readFileSync(
      path.join(ROOT, 'contract/examples', name),
      'utf8'
    )
  );

const crossing = readExample('crossing/valid/blocked.json');
const week = readExample('history-summary/valid/week.json');
const month = readExample('history-summary/valid/month-sparse.json');
const event = readExample('blockage-event/valid/stopped.json');

// Move the example dates forward so the sensor looks recent.
// Preserve the time differences between the example records.
const offset =
  Date.now() - Date.parse(crossing.lastReadingAt);

const isTimestamp = (value) =>
  typeof value === 'string' &&
  /^\d{4}-\d{2}-\d{2}T.*(?:Z|[+-]\d{2}:\d{2})$/.test(value);


function convertTimestamps(value) {
  if (typeof value === 'string' && isTimestamp(value)) {
    return Timestamp.fromMillis(
      Date.parse(value) + offset
    );
  }

  if (Array.isArray(value)) {
    return value.map(convertTimestamps);
  }

  if (value !== null && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value).map(([key, item]) => [
        key,
        convertTimestamps(item),
      ])
    );
  }

  return value;
}
async function writeDocument(documentPath, data) {
  await db.doc(documentPath).set(convertTimestamps(data));

  console.log(`Seeded: ${documentPath}`);
}
async function main() {
  await writeDocument(
    `crossings/${crossingId}`,
    crossing
  );

  await writeDocument(
    `crossings/${crossingId}/summary/7d`,
    week
  );

  await writeDocument(
    `crossings/${crossingId}/summary/30d`,
    month
  );

  await writeDocument(
    `crossings/${crossingId}/events/example-stopped`,
    event
  );

  console.log('A5 emulator seed completed successfully.');
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
