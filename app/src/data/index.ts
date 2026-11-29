import { DEMO_CROSSINGS } from '@/domain/crossings';

import { DemoEngine } from './demo-engine';
import { FirestoreSource } from './firestore-source';
import type { CrossingSource } from './source';

/** The simulated source the app runs on until the server writes live crossing status. */
export const demoEngine = new DemoEngine();

const useFirestore = process.env.EXPO_PUBLIC_MAVRADAR_SOURCE === 'live';
/** The active source. Swap for `new FirestoreSource([...ids])` once the server is live. */
export const source: CrossingSource = useFirestore 
 ? new FirestoreSource(DEMO_CROSSINGS.map((c) => c.id)) : demoEngine;
