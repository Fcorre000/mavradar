import { onAuthStateChanged, signInAnonymously } from 'firebase/auth';
import { AppState as RNAppState, Appearance, Linking, Platform, Share } from 'react-native';

import type { StyleId } from '@/constants/styles';
import type { BrandScheme } from '@/constants/theme';
import { demoEngine, source } from '@/data';
import { initialAlertMemory, shouldDeliver, stepAlerts, type AlertAction, type AlertType } from '@/domain/alerts';
import { LAUNCH_CROSSING, crossingById, DETOUR } from '@/domain/crossings';
import { chosenMapsApp, directionsUrl, MAPS_APP_NAME } from '@/domain/directions';
import { effectiveState } from '@/domain/freshness';
import type { Connection, ReportedState, SourceSnapshot } from '@/domain/types';
import { deliverAlert, onAlertTapped, openLastTapped, registerAlertActions } from '@/lib/alert-delivery';
import { getAlertPermission, registerDevice, requestAlertPermission } from '@/lib/push';
import { loadStyleFonts } from '@/lib/style-fonts';
import { withThemeTransition } from '@/lib/theme-transition';

import { loadPrefs, localDay, savePrefs, type Prefs } from './prefs';
import { getState, setState, setUi, type AppState } from './store';
import type {DevicePreferences} from '@/lib/device-doc';
import {canFollowCrossing, FOLLOW_LIMIT_MESSAGE} from '@/domain/follow-limit';
import { auth } from '@/lib/firebase';

let started = false;

/** Loads saved choices, reads the permission state, and starts listening to crossing data. */
export function startApp(onOpenCrossing: (crossingId: string) => void) {
  if (started) return;
  started = true;
  loadPrefs().then((saved) => {
    const prefs = { ...saved, launches: saved.launches + 1 };
    setState({ prefs, prefsLoaded: true });
    savePrefs(prefs);
    applyAppearance(prefs.appearance);
    // Only after prefs load: the sync writes the saved follow list, never the empty default.
    refreshPermission();
    // Notifications can be switched in the phone's settings, where Settings sends people.
    RNAppState.addEventListener('change', (state) => {
      if (state === 'active') refreshPermission();
    });
  });
  if (source.kind === 'live') {
    // Firestore only answers a signed-in user. Subscribe as soon as there is one. If signing in
    // fails (a first launch with no network), try again each time the app comes to the foreground.
    let subscribed = false;
    onAuthStateChanged(auth, (user) => {
      if (user && !subscribed) {
        subscribed = true;
        source.subscribe(onSnapshot);
      }
    });
    const signIn = () => {
      if (!auth.currentUser) signInAnonymously(auth).catch(() => {});
    };
    auth.authStateReady().then(signIn);
    RNAppState.addEventListener('change', (state) => {
      if (state === 'active') signIn();
    });
  } else {
    source.subscribe(onSnapshot);
  }
  registerAlertActions().catch(() => {});
  onAlertTapped((crossingId, action) => answerAlert(crossingId, action, onOpenCrossing));
}

/** Reads the notification permission, and registers this phone when it has just been granted. */
function refreshPermission() {
  getAlertPermission()
    .then((permission) => {
      const before = getState().permission;
      setState({ permission });
      if (permission === 'granted' && before !== 'granted') syncDevice();
    })
    .catch(() => {});
}

/** A tap on an alert: its Directions or Mute today button, or the alert itself (open the crossing). */
function answerAlert(crossingId: string, action: AlertAction, onOpenCrossing: (crossingId: string) => void) {
  if (action === 'directions') openDirections();
  else if (action === 'mute') muteToday();
  else openCrossingFromNotification(crossingId, onOpenCrossing);
}

/** No train alerts until tomorrow (service notices still come). Undo from the snackbar. */
export function muteToday() {
  setPrefs({ mutedDay: localDay(Date.now()) });
  showSnack('Train alerts muted until tomorrow.', () => setPrefs({ mutedDay: null }));
}

function openCrossingFromNotification(
  crossingId: string,
  navigate: (crossingId: string) => void,
) {
  setUi({ statusCrossingId: crossingId });
  navigate(crossingId);
}

export async function handleColdStartNotification(
  onOpenCrossing: (crossingId: string) => void,
) {
  await openLastTapped((crossingId, action) => answerAlert(crossingId, action, onOpenCrossing));
}

function onSnapshot(snapshot: SourceSnapshot) {
  const s = getState();
  const memory = { ...s.alertMemory };
  const muted = s.prefs.mutedDay === localDay(snapshot.now);
  for (const id of s.prefs.following) {
    const crossing = crossingById(id);
    const e = effectiveState(snapshot.readings[id], snapshot);
    const step = stepAlerts(memory[id] ?? initialAlertMemory, e, snapshot.now, s.prefs.minBlockMin);
    memory[id] = step.memory;
    for (const kind of step.alerts) {
      const prefs = { following: true, permission: s.permission, types: s.prefs.alertTypes, mutedToday: muted };
      if (source.kind === 'demo' && shouldDeliver(kind, prefs)){
        deliverAlert(kind, crossing, e, snapshot.now, source.kind, step.clearedAfterMin).catch(() => {});
      }
    }
  }
  setState({ snapshot, alertMemory: memory, controls: source.kind === 'demo' ? demoEngine.controls() : s.controls });
}

// ---------------------------------------------------------------- preferences

export function setPrefs(patch: Partial<Prefs>) {
  const { themes, style, ...rest } = patch;
  savePrefs({ ...getState().prefs, ...patch });
  setState((s) => ({ prefs: { ...s.prefs, ...rest } }));
  // A new color theme or style switches under the cross-fade, so everything changes together.
  if (themes || style) withThemeTransition(() => setState((s) => ({ prefs: { ...s.prefs, ...(themes && { themes }), ...(style && { style }) } })));
  const { appearance } = patch;
  if (appearance) withThemeTransition(() => applyAppearance(appearance));
  const shouldSync = 
  patch.following !== undefined ||
  patch.alertTypes !== undefined ||
  patch.minBlockMin !== undefined ||
  patch.quiet !== undefined ||
  patch.commute !== undefined ||
  patch.mutedDay !== undefined;
  if (shouldSync && getState().permission === 'granted') {
    syncDevice();
}
}

/** The color theme for the current style. Undefined goes back to the style's own colors. */
export function setTheme(theme: BrandScheme | undefined) {
  const { style, themes } = getState().prefs;
  const next = { ...themes };
  if (theme) next[style] = theme;
  else delete next[style];
  setPrefs({ themes: next });
}

/** Switches style once its fonts are in, so text never shows in a fallback face. */
export async function setStyle(style: StyleId) {
  try {
    await loadStyleFonts(style);
  } catch {
    showSnack("Couldn't load that style. Check your connection and try again.");
    return;
  }
  setPrefs({ style });
}

function applyAppearance(appearance: Prefs['appearance']) {
  // Drives the whole app, native tab bar included. Not available on web.
  if (Platform.OS !== 'web') Appearance.setColorScheme(appearance === 'system' ? 'unspecified' : appearance);
}

function syncDevice() {
  const prefs = getState().prefs;
  const midnight = new Date();
  midnight.setHours(24, 0, 0, 0); // the end of today, on a 23 or 25 hour day too

  const preferences: DevicePreferences = {
    alertTypes: prefs.alertTypes,
    minBlockMin: prefs.minBlockMin,
    quietHours: prefs.quiet === 1 ? { start: '22:00', end: '06:00' } : null,

    commuteWindows: prefs.commute === 1 ? [{ days: [1, 2, 3, 4, 5], start: '07:00', end: '09:00' }, { days: [1, 2, 3, 4, 5], start: '16:00', end: '19:00' }] : null,
    timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    mutedUntil: prefs.mutedDay === localDay(Date.now()) ? midnight : null,
  };
  // Fails softly where push isn't available (Expo Go, simulators, no network).
  registerDevice(prefs.following, preferences).catch(() => {});
}

// ---------------------------------------------------------------- snackbar

export function showSnack(text: string, undo?: () => void) {
  setUi({ snack: { id: Date.now(), text, undo } });
}

export function dismissSnack() {
  setUi({ snack: null });
}

// ---------------------------------------------------------------- follow and alerts

export function isFollowing(s: AppState, id: string) {
  return s.prefs.following.includes(id);
}

function addFollow(id: string) {
  const following = getState().prefs.following;
  if (!canFollowCrossing(following, id)) {
    showSnack(FOLLOW_LIMIT_MESSAGE);
    return false;
  }
  if (!following.includes(id)) setPrefs({ following: [...following, id] });
  return true;
}

function removeFollow(id: string) {
  const s = getState();
  const alertMemory = { ...s.alertMemory };
  delete alertMemory[id];
  setState({ alertMemory });
  setPrefs({ following: s.prefs.following.filter((f) => f !== id) });
}

/** Follow or unfollow. The first follow shows the priming sheet before any system prompt. */
export function toggleFollow(id: string) {
  const s = getState();
  const name = crossingById(id).name;
  if (isFollowing(s, id)) {
    removeFollow(id);
    showSnack(`Unfollowed ${name}.`, () => addFollow(id));
    return;
  }
  if (!canFollowCrossing(s.prefs.following, id)) {
    showSnack(FOLLOW_LIMIT_MESSAGE);
    return;
  }

  if (s.permission === 'undetermined') {
    setUi({ priming: { crossingId: id, reason: 'follow' } });
    return;
  }
  addFollow(id);
  showSnack(
    s.permission === 'granted' ? `Following ${name}. Alerts on.` : `Following ${name}. Notifications are off for MavRadar.`,
    () => removeFollow(id),
  );
}

/** Settings alert switch. With notifications off, it shows the inline card instead. */
export function setAlertType(type: AlertType, on: boolean) {
  const s = getState();
  if (on && s.permission === 'undetermined') {
    setUi({ priming: { crossingId: LAUNCH_CROSSING.id, reason: 'alert', alertType: type } });
    return;
  }
  if (on && s.permission === 'denied') {
    setUi({ settingsCardFor: type });
    return;
  }
  setPrefs({ alertTypes: { ...s.prefs.alertTypes, [type]: on } });
}

/** "Turn on alerts" in the priming sheet: now the system prompt appears. */
export async function confirmPriming() {
  const request = getState().ui.priming;
  setUi({ priming: null });
  if (!request) return;
  const permission = await requestAlertPermission();
  setState({ permission });
  const name = crossingById(request.crossingId).name;
  if (request.reason === 'follow' && !addFollow(request.crossingId)) return;
  if (request.reason === 'alert' && request.alertType && permission === 'granted') {
    setPrefs({ alertTypes: { ...getState().prefs.alertTypes, [request.alertType]: true } });
  }
  if (permission === 'granted') {
    syncDevice();
    if (request.reason === 'follow') showSnack(`Following ${name}. Alerts on.`, () => removeFollow(request.crossingId));
  } else {
    showSnack('Alerts are off. You can still check status here.');
  }
}

export function dismissPriming() {
  setUi({ priming: null });
}

// ---------------------------------------------------------------- navigation helpers

/** Opens driving directions to the detour in the maps app picked in Settings. */
export function openDirections() {
  const app = chosenMapsApp(getState().prefs.mapsApp, Platform.OS);
  Linking.openURL(directionsUrl(app, DETOUR.latitude, DETOUR.longitude)).catch(() => showSnack(`Couldn't open ${MAPS_APP_NAME[app]}.`));
}

/** Opens the phone's share sheet with the crossing's status text. */
export function shareStatus(message: string) {
  Share.share({ message }).catch(() => showSnack("Couldn't open sharing."));
}

export function dismissTip() {
  setPrefs({ tipDismissed: true });
  setState((s) => ({ demo: { ...s.demo, showTip: false } }));
}

export function selectCrossing(id: string) {
  setUi({ selectedCrossingId: id });
}

// ---------------------------------------------------------------- demo controls

export const demo = {
  setLaunchState: (state: ReportedState) => demoEngine.setLaunchState(state),
  playTrain: () => demoEngine.playTrain(),
  setFrozen: (frozen: boolean) => demoEngine.setFrozen(frozen),
  setSpeed: (speed: number) => demoEngine.setSpeed(speed),
  setConnection: (connection: Connection) => demoEngine.setConnection(connection),
  setDataset(dataset: 'one' | 'many') {
    setState((s) => ({ demo: { ...s.demo, dataset } }));
    if (dataset === 'one') setUi({ statusCrossingId: LAUNCH_CROSSING.id, selectedCrossingId: LAUNCH_CROSSING.id, historyCrossingId: LAUNCH_CROSSING.id });
  },
  setHistoryEmpty: (historyEmpty: boolean) => setState((s) => ({ demo: { ...s.demo, historyEmpty } })),
  retry: () => showSnack(demoEngine.controls().connection === 'server' ? "Still can't reach MavRadar. We'll keep trying." : 'Reconnected.'),
  setShowTip: (showTip: boolean) => setState((s) => ({ demo: { ...s.demo, showTip } })),
};
