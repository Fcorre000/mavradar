// Seeds the Firestore emulator with one crossing from contract/examples/, dated so its last reading
// is now: it shows Live, then ages to Delayed after 30 s and Unknown after 90 s, since nothing
// refreshes it. Run from app/ with the emulator up (firebase emulators:start --only firestore):
//
//   node scripts/seed-emulator.cjs [crossingId] [example]
//
// example is a file in contract/examples/crossing/valid/ (blocked, clear, stopped, no-nodes); default
// blocked. Seeding again replaces the crossing and restarts the aging.
const fs = require('node:fs');
const path = require('node:path');

const { initializeTestEnvironment } = require('@firebase/rules-unit-testing');
const { doc, setDoc, Timestamp } = require('firebase/firestore');

const EXAMPLES = path.resolve(__dirname, '../../contract/examples');
const read = (file) => JSON.parse(fs.readFileSync(path.join(EXAMPLES, file), 'utf8'));

const isDate = (v) => typeof v === 'string' && /^\d{4}-\d{2}-\d{2}T/.test(v) && !Number.isNaN(Date.parse(v));

/** Writes the crossing, its two summaries and one blockage into `db` (rules must be off). */
async function seedCrossing(db, crossingId = '794980D', example = 'blocked') {
  const crossing = read(`crossing/valid/${example}.json`);
  // Shift every date by the same amount, so the crossing's last reading is now and the gaps between
  // the example's dates stay as they are.
  const offset = Date.now() - Date.parse(crossing.lastReadingAt);
  const dated = (v) =>
    isDate(v) ? Timestamp.fromMillis(Date.parse(v) + offset)
    : Array.isArray(v) ? v.map(dated)
    : v && typeof v === 'object' ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, dated(x)]))
    : v;
  const docs = {
    [`crossings/${crossingId}`]: crossing,
    [`crossings/${crossingId}/summary/7d`]: read('history-summary/valid/week.json'),
    [`crossings/${crossingId}/summary/30d`]: read('history-summary/valid/month-sparse.json'),
    [`crossings/${crossingId}/events/example-stopped`]: read('blockage-event/valid/stopped.json'),
  };
  for (const [p, data] of Object.entries(docs)) await setDoc(doc(db, p), dated(data));
  return Object.keys(docs);
}

async function main() {
  const [crossingId, example] = process.argv.slice(2);
  const env = await initializeTestEnvironment({ projectId: 'mavradar-4a74a', firestore: { host: '127.0.0.1', port: 8080 } });
  await env.withSecurityRulesDisabled(async (ctx) => {
    for (const p of await seedCrossing(ctx.firestore(), crossingId, example)) console.log(`seeded ${p}`);
  });
  await env.cleanup();
}

module.exports = { seedCrossing };

if (require.main === module) {
  main().catch((error) => {
    console.error(error);
    process.exitCode = 1;
  });
}
