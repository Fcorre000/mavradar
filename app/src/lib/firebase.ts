import AsyncStorage from '@react-native-async-storage/async-storage';
import { getApp, getApps, initializeApp } from 'firebase/app';
import { connectAuthEmulator, getAuth, getReactNativePersistence, initializeAuth } from 'firebase/auth';
import { connectFirestoreEmulator, getFirestore } from 'firebase/firestore';
import { Platform } from 'react-native';

// Values come from the Firebase console (a Web app registered in the mavradar project).
// They are not secrets, but they live in app/.env and EAS env vars rather than source so
// GitHub secret scanning doesn't flag the API key. See app/.env.example.
const firebaseConfig = {
  apiKey: process.env.EXPO_PUBLIC_FIREBASE_API_KEY,
  appId: process.env.EXPO_PUBLIC_FIREBASE_APP_ID,
  projectId: 'mavradar-4a74a',
  authDomain: 'mavradar-4a74a.firebaseapp.com',
};

const isFirstInit = getApps().length === 0;

export const app = isFirstInit ? initializeApp(firebaseConfig) : getApp();

// AsyncStorage persistence keeps the anonymous user across restarts, so a device keeps
// its uid and can keep updating its own devices/{token} doc. initializeAuth throws if
// called twice, which fast refresh would otherwise do. The web build of firebase/auth has no
// getReactNativePersistence and keeps the user in the browser by itself.
export const auth =
  isFirstInit && Platform.OS !== 'web' ? initializeAuth(app, { persistence: getReactNativePersistence(AsyncStorage) }) : getAuth(app);

export const db = getFirestore(app);

// Dev builds only: Firestore and sign-in both on the local emulators (ports in firebase.json), so
// testing never creates accounts or writes data in the real project.
if (__DEV__ && process.env.EXPO_PUBLIC_USE_FIRESTORE_EMULATOR === 'true' && isFirstInit) {
  const host = process.env.EXPO_PUBLIC_FIRESTORE_EMULATOR_HOST ?? '127.0.0.1';
  connectFirestoreEmulator(db, host, 8080);
  connectAuthEmulator(auth, `http://${host}:9099`, { disableWarnings: true });
}
