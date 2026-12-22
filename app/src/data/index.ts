import { LAUNCH_CROSSING } from '@/domain/crossings';

import { DemoEngine } from './demo-engine';
import { FirestoreSource } from './firestore-source';
import type { CrossingSource } from './source';

/** The simulated source the app runs on until the server writes live crossing status. */
export const demoEngine = new DemoEngine();

const useFirestore = process.env.EXPO_PUBLIC_MAVRADAR_SOURCE === 'live';
/** The active source. Live listens only to crossings with a sensor: each one is two listeners per phone. */
export const source: CrossingSource = useFirestore ? new FirestoreSource([LAUNCH_CROSSING.id]) : demoEngine;
