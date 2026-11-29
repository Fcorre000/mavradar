
const { initializeApp } = require('firebase-admin/app');
const { getFirestore } = require('firebase-admin/firestore');

if (!process.env.FIRESTORE_EMULATOR_HOST) {
  throw new Error('FIRESTORE_EMULATOR_HOST must be set');
}

initializeApp({
  projectId: 'mavradar-4a74a',
});

const db = getFirestore();

async function main() {
  const crossingId = '794980D';

  const crossing = await db
    .doc(`crossings/${crossingId}`)
    .get();

  const week = await db
    .doc(`crossings/${crossingId}/summary/7d`)
    .get();

  const month = await db
    .doc(`crossings/${crossingId}/summary/30d`)
    .get();

  const events = await db
    .collection(`crossings/${crossingId}/events`)
    .get();

  console.log('Crossing exists:', crossing.exists);
  console.log('Crossing state:', crossing.data()?.state);
  console.log('Sensor:', crossing.data()?.sensor);
  console.log(
    'lastReadingAt is Timestamp:',
    typeof crossing.data()?.lastReadingAt?.toMillis === 'function'
  );

  console.log('7-day summary:', week.data());
  console.log('30-day summary:', month.data());
  console.log('Event count:', events.size);
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
