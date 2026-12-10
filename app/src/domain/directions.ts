/** The maps apps the detour button can open (Settings > Directions app). */
export type MapsApp = 'apple' | 'google' | 'waze';

export const MAPS_APP_NAME: Record<MapsApp, string> = { apple: 'Apple Maps', google: 'Google Maps', waze: 'Waze' };

/** What a phone offers: Apple Maps only exists on iOS. The first one is the default. */
export function mapsAppsFor(platform: string): MapsApp[] {
  return platform === 'ios' ? ['apple', 'google', 'waze'] : ['google', 'waze'];
}

/** The picked app, or the phone's default when nothing (or something this phone lacks) is picked. */
export function chosenMapsApp(picked: MapsApp | null, platform: string): MapsApp {
  const offered = mapsAppsFor(platform);
  return picked && offered.includes(picked) ? picked : offered[0];
}

/**
 * Driving directions to a point. Plain web links: each app takes its own over when it's installed,
 * and the browser opens the web map when it isn't, so no app needs declaring in the native config.
 */
export function directionsUrl(app: MapsApp, latitude: number, longitude: number): string {
  const at = `${latitude},${longitude}`;
  switch (app) {
    case 'apple':
      return `https://maps.apple.com/?daddr=${at}&dirflg=d`;
    case 'google':
      return `https://www.google.com/maps/dir/?api=1&destination=${at}&travelmode=driving`;
    case 'waze':
      return `https://waze.com/ul?ll=${at}&navigate=yes`;
  }
}
