
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const {
  initializeTestEnvironment,
} = require('@firebase/rules-unit-testing');
const { seedCrossing } = require('../scripts/seed-emulator.cjs');

const {
  doc,
  getDoc,
  setDoc,
  onSnapshot,
} = require('firebase/firestore');

const PROJECT_ID = 'mavradar-4a74a';
const CROSSING_ID = '794980D';

// Wait for the real Firestore listener to receive a document.
async function firstSnapshot(ref) {
  let unsubscribe = () => {};
  let timer;

  try {
    return await new Promise((resolve, reject) => {
      timer = setTimeout(
        () => reject(new Error('Firestore listener timed out')),
        10000
      );

      unsubscribe = onSnapshot(ref, resolve, reject);
    });
  } finally {
    clearTimeout(timer);
    unsubscribe();
  }
}

test('A5 reads seeded Firestore data as an authenticated client', async () => {
  const env = await initializeTestEnvironment({
    projectId: PROJECT_ID,
    firestore: {
      host: '127.0.0.1',
      port: 8080,
      rules: fs.readFileSync(
        path.resolve(__dirname, '../../firestore.rules'),
        'utf8'
      ),
    },
  });

  try {
    // The same documents scripts/seed-emulator.cjs writes, so this test needs no earlier step.
    await env.withSecurityRulesDisabled((ctx) => seedCrossing(ctx.firestore(), CROSSING_ID, 'blocked'));

    // Simulate an authenticated app user.
    const client = env.authenticatedContext('a5-test-user');
    const db = client.firestore();

    // 1. Read the crossing status.
    const crossingRef = doc(db, 'crossings', CROSSING_ID);
    const crossingSnap = await getDoc(crossingRef);

    assert.equal(crossingSnap.exists(), true);

    const crossing = crossingSnap.data();

    assert.equal(crossing.state, 'blocked');
    assert.equal(crossing.sensor.name, 'Crossing node');
    assert.equal(crossing.sensor.batteryOk, true);
    assert.equal(
      typeof crossing.lastReadingAt.toMillis,
      'function'
    );

    console.log('PASS: Crossing status and sensor mapping');

    // 2. Read seven-day history.
    const weekRef = doc(
      db, 'crossings', CROSSING_ID, 'summary', '7d'
    );

    const weekSnap = await getDoc(weekRef);
    assert.equal(weekSnap.exists(), true);

    const week = weekSnap.data();

    assert.equal(week.days, 7);
    assert.equal(week.count, 9);
    assert.equal(week.typicalMin, 6);
    assert.equal(week.typicalStoppedMin, 14);
    assert.equal(week.hours.length, 24);
    assert.equal(week.perDay.length, 7);

    console.log('PASS: Seven-day history');

    // 3. Read thirty-day history.
    const monthRef = doc(
      db, 'crossings', CROSSING_ID, 'summary', '30d'
    );

    const monthSnap = await getDoc(monthRef);
    assert.equal(monthSnap.exists(), true);

    const month = monthSnap.data();

    assert.equal(month.days, 30);
    assert.equal(month.count, 0);
    assert.equal(month.perDay.length, 30);

    console.log('PASS: Thirty-day history');

    // 4. Read completed blockage event.
    const eventRef = doc(
      db,
      'crossings',
      CROSSING_ID,
      'events',
      'example-stopped'
    );

    const eventSnap = await getDoc(eventRef);
    assert.equal(eventSnap.exists(), true);

    const event = eventSnap.data();

    assert.equal(event.durationMin, 12.5);
    assert.equal(event.stopped, true);
    assert.equal(typeof event.start.toMillis, 'function');

    console.log('PASS: Completed blockage event');

    // 5. Test the real onSnapshot() listener.
    const liveSnap = await firstSnapshot(crossingRef);

    assert.equal(liveSnap.exists(), true);
    assert.equal(liveSnap.data().state, 'blocked');

    console.log('PASS: Real-time Firestore listener');

  } finally {
    // Clean up listeners and client SDK resources.
    // Do not clear the seeded emulator documents.
    await env.cleanup();
  }
});


test('A5 receives real-time crossing state changes', async () => {
  const env = await initializeTestEnvironment({
    projectId: PROJECT_ID,
    firestore: {
      host: '127.0.0.1',
      port: 8080,
      rules: fs.readFileSync(
        path.resolve(__dirname, '../../firestore.rules'),
        'utf8'
      ),
    },
  });

  const crossingId = 'a5-realtime-test';
  const db = env.authenticatedContext('a5-test-user').firestore();
  const crossingRef = doc(db, 'crossings', crossingId);

  let unsubscribe = () => {};

  try {
    // Admin context bypasses Firestore security rules.
    await env.withSecurityRulesDisabled(async (context) => {
      await setDoc(
        doc(context.firestore(), 'crossings', crossingId),
        {
          state: 'blocked',
          sensor: {
            name: 'Test sensor',
            batteryOk: true,
          },
        }
      );
    });

    // Subscribe using an authenticated client.
    const receivedStates = [];

    const completed = new Promise((resolve, reject) => {
      const timeout = setTimeout(() => {
        reject(new Error('Timed out waiting for Firestore update'));
      }, 10000);

      unsubscribe = onSnapshot(
        crossingRef,
        (snapshot) => {
          if (!snapshot.exists()) return;

          const state = snapshot.data().state;

          receivedStates.push(state);

          if (state === 'blocked') {
            // Change the document after observing the initial state.
            env.withSecurityRulesDisabled(async (context) => {
              await setDoc(
                doc(context.firestore(), 'crossings', crossingId),
                {
                  state: 'clear',
                  sensor: {
                    name: 'Test sensor',
                    batteryOk: true,
                  },
                }
              );
            }).catch(reject);
          }

          if (state === 'clear') {
            clearTimeout(timeout);
            resolve();
          }
        },
        reject
      );
    });

    await completed;

    assert.equal(receivedStates[0], 'blocked');
    assert.equal(receivedStates.at(-1), 'clear');

    console.log('PASS: Firestore delivered blocked → clear update');
  } finally {
    unsubscribe();

    // Delete only the temporary test document.
    await env.withSecurityRulesDisabled(async (context) => {
      const { deleteDoc } = require('firebase/firestore');

      await deleteDoc(
        doc(context.firestore(), 'crossings', crossingId)
      );
    });

    await env.cleanup();
  }
});
